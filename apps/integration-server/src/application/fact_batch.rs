//! Bounded Node-fact transactions with dispositions after authoritative publication.

use crate::*;
use integration::{GrpcNodeEventCompletion, GrpcNodeEventDelivery};
use ports::{DiagnosticHandle, NodeFactMetadata};
use sha2::{Digest as _, Sha256};
use std::io::{BufWriter, Write as _};

/// Shared or unclassified failures remain fatal to the application driver.
type DriverError = Box<dyn std::error::Error + Send + Sync>;

/// Preserves the canonical JSON array used for command IDs without holding every fact and
/// a second batch-sized byte buffer simultaneously. Object key ordering is part of the digest.
fn fact_batch_digest(
    inputs: &[(GrpcNodeEvent, Option<NodeFactMetadata>)],
) -> Result<String, DriverError> {
    let mut digest = Sha256::new();
    {
        let mut writer = BufWriter::new(&mut digest);
        serde::Serializer::collect_seq(&mut serde_json::Serializer::new(&mut writer),
            inputs.iter().map(|(event, metadata)| serde_json::json!({
                "event":event, "received_at_ms":metadata.as_ref().map(|meta|meta.received_at.as_millis())
            })))?;
        writer.flush()?;
    }
    Ok(format!("sha256:{:x}", digest.finalize()))
}

/// Distinguishes conclusive input rejection from failures after authoritative reduction.
enum FactFailure {
    /// Discard only this input's private memory/event candidate.
    Rejected(String),
    /// Abort the entire uncommitted batch without accepting any input.
    Fatal(DriverError),
}

/// Classifies only explicitly typed input rejections as session-local failures.
///
/// Runtime/Control/SQLite invariant failures stay fatal by default. This prevents a newly
/// introduced internal error from being silently converted into a rejected Node session.
fn classify_fact_error(error: orchestration::IntegrationRuntimeError) -> FactFailure {
    let rejected = matches!(
        &error,
        orchestration::IntegrationRuntimeError::FactRejected(_)
            | orchestration::IntegrationRuntimeError::Route(_)
            | orchestration::IntegrationRuntimeError::Domain(_)
            | orchestration::IntegrationRuntimeError::State(_)
            | orchestration::IntegrationRuntimeError::StateRecord(_)
            | orchestration::IntegrationRuntimeError::Control(
                control::ControlError::RegistrationRejected(_)
                    | control::ControlError::UnknownLease { .. }
                    | control::ControlError::LeaseExpired { .. }
                    | control::ControlError::InvalidLease(_)
                    | control::ControlError::SharedState(_)
            )
    );
    if rejected {
        FactFailure::Rejected(error.to_string())
    } else {
        FactFailure::Fatal(Box::new(error))
    }
}

/// References the existing single-writer authorities; it owns no second execution or resource map.
pub(crate) struct NodeFactDriver<'a, C: Clock> {
    /// Live projection published only after the complete batch commits.
    pub(crate) controller: &'a Arc<Mutex<ControllerState>>,
    /// Atomic event/checkpoint store.
    pub(crate) events: &'a state::SqliteEventLog,
    /// Ordering gate shared by timer, HTTP and localization writes.
    pub(crate) write_gate: &'a Arc<crate::application::ApplicationWriter>,
    /// Exact current-session validation, separate from Control eligibility.
    pub(crate) router: &'a integration::GrpcNodeRouter,
    /// Fresh decision/delivery clock; original receive time stays in each input.
    pub(crate) clock: &'a C,
    /// Optional observation which never influences authority or completion.
    pub(crate) diagnostics: &'a DiagnosticHandle,
}

/// Registration/topology changes and route loss must finish their own durable transaction.
pub(crate) fn fact_is_barrier(event: &GrpcNodeEvent) -> bool {
    !matches!(event, GrpcNodeEvent::NodeMessage { message, .. }
        if !matches!(message.message,
            Some(integration::grpc::v0_4::node_message::Message::RegistrationUpdate(_))))
}

/// Collects in order under one bounded optional window, returning a barrier for the next transaction.
pub(crate) async fn collect_fact_batch(
    first: GrpcNodeEventDelivery,
    receiver: &mut tokio::sync::mpsc::UnboundedReceiver<GrpcNodeEventDelivery>,
    limit: usize,
    wait: Duration,
) -> (Vec<GrpcNodeEventDelivery>, Option<GrpcNodeEventDelivery>) {
    let singleton = fact_is_barrier(first.event());
    let mut deliveries = vec![first];
    let deadline = tokio::time::Instant::now() + wait;
    if !singleton {
        while deliveries.len() < limit {
            let next = match receiver.try_recv() {
                Ok(delivery) => Some(delivery),
                Err(_) if wait.is_zero() => None,
                Err(_) => tokio::time::timeout_at(deadline, receiver.recv())
                    .await
                    .unwrap_or_default(),
            };
            let Some(delivery) = next else { break };
            if fact_is_barrier(delivery.event()) {
                return (deliveries, Some(delivery));
            }
            deliveries.push(delivery);
        }
    }
    (deliveries, None)
}

impl<C: Clock> NodeFactDriver<'_, C> {
    /// Commits one bounded ordered batch, then completes every fact in its original order.
    pub(crate) fn run(&self, deliveries: Vec<GrpcNodeEventDelivery>) -> Result<(), DriverError> {
        let (inputs, completions): (Vec<_>, Vec<GrpcNodeEventCompletion>) = deliveries
            .into_iter()
            .map(|delivery| {
                let (event, metadata, completion) = delivery.into_observed_parts();
                ((event, metadata), completion)
            })
            .unzip();
        let result = super::run_synchronous_transaction(|| self.apply(inputs));
        match result {
            Ok(dispositions) => {
                for (completion, disposition) in completions.into_iter().zip(dispositions) {
                    match disposition {
                        Ok(()) => completion.accept(),
                        Err(reason) => completion.reject(reason),
                    }
                }
                Ok(())
            }
            Err(error) => {
                for completion in completions {
                    completion.unavailable(error.to_string());
                }
                Err(error)
            }
        }
    }

    /// Preserves each input's full transition while sharing the final serialization and Commit.
    fn apply(
        &self,
        inputs: Vec<(GrpcNodeEvent, Option<NodeFactMetadata>)>,
    ) -> Result<Vec<Result<(), String>>, DriverError> {
        if inputs.is_empty() || inputs.len() > 32 {
            return Err("Node fact batch must contain 1..32 inputs".into());
        }
        if inputs.len() > 1 && inputs.iter().any(|(event, _)| fact_is_barrier(event)) {
            return Err("registration and route barriers require independent transactions".into());
        }
        self.diagnostics.value(
            DiagnosticKind::Other,
            DiagnosticStage::BatchFacts,
            inputs.len() as u64,
            None,
        );
        let wait = StageObservation::start(
            self.diagnostics,
            DiagnosticKind::Other,
            DiagnosticStage::WriteGate,
            None,
        );
        let _guard = self
            .write_gate
            .lock()
            .map_err(|_| "event-log write gate is poisoned")?;
        drop(wait);
        let input_digest = fact_batch_digest(&inputs)?;
        if let Err(error) = self.events.begin_batch() {
            self.events
                .disable_writes(&format!("Node transaction unavailable: {error}"), true)?;
            return Err(error.into());
        }
        let result = self.apply_open_batch(inputs, input_digest);
        if result.is_err() {
            let _ = self.events.rollback_batch();
            if let Err(error) = &result {
                self.events
                    .disable_writes(&format!("shared Node fact failure: {error}"), true)?;
            }
        }
        result
    }

    /// Nested input savepoints cannot publish evidence, route commands or complete an early Ack.
    fn apply_open_batch(
        &self,
        inputs: Vec<(GrpcNodeEvent, Option<NodeFactMetadata>)>,
        input_digest: String,
    ) -> Result<Vec<Result<(), String>>, DriverError> {
        // Until the first success, the original live state is the rollback point.
        let mut working: Option<ControllerState> = None;
        let only_periodic = inputs.iter().all(|(event, _)| {
            matches!(event, GrpcNodeEvent::NodeMessage { message, .. }
                if matches!(message.message, Some(
                    integration::grpc::v0_4::node_message::Message::Heartbeat(_)
                    | integration::grpc::v0_4::node_message::Message::StateObservationBatch(_))))
        });
        let heartbeats_only = inputs.iter().all(|(event, _)| {
            matches!(event,
            GrpcNodeEvent::NodeMessage { message, .. } if matches!(message.message,
                Some(integration::grpc::v0_4::node_message::Message::Heartbeat(_))))
        });
        let mut dispositions = Vec::with_capacity(inputs.len());
        let mut rejected_sessions = BTreeSet::new();
        let correlation = domain::CorrelationId::new("integration-server")?;
        for (event, metadata) in inputs {
            let kind = metadata
                .as_ref()
                .map_or(DiagnosticKind::Other, |meta| meta.kind);
            let identity = metadata.as_ref().and_then(|meta| meta.identity.as_ref());
            let session = match &event {
                GrpcNodeEvent::NodeMessage {
                    node_id,
                    session_id,
                    ..
                } => Some((node_id.clone(), session_id.clone())),
                _ => None,
            };
            if let Some((node, session_id)) = &session
                && (rejected_sessions.contains(&(node.clone(), session_id.clone()))
                    || !self.router.session_is_current(node, session_id)?)
            {
                rejected_sessions.insert((node.clone(), session_id.clone()));
                dispositions.push(Err(
                    "Node session is no longer current or was rejected".into()
                ));
                continue;
            }
            let bridge_only = heartbeats_only && working.is_some();
            let mut isolated = if bridge_only {
                None
            } else {
                let _cloning = StageObservation::start(
                    self.diagnostics,
                    kind,
                    DiagnosticStage::Clone,
                    identity,
                );
                Some(match &working {
                    Some(prefix) => prefix.clone(),
                    None => {
                        let lock = StageObservation::start(
                            self.diagnostics,
                            kind,
                            DiagnosticStage::ControllerLock,
                            identity,
                        );
                        let live = self
                            .controller
                            .lock()
                            .map_err(|_| "controller lock is poisoned")?;
                        drop(lock);
                        live.clone()
                    }
                })
            };
            let candidate = isolated
                .as_mut()
                .or(working.as_mut())
                .expect("private candidate or accepted prefix");
            let now = self.clock.now();
            let received = metadata.as_ref().map_or(now, |meta| meta.received_at);
            let registration = matches!(event, GrpcNodeEvent::Registered { .. });
            let reduction =
                StageObservation::start(self.diagnostics, kind, DiagnosticStage::Reduce, identity);
            let stop_receipt = match &event {
                GrpcNodeEvent::NodeMessage { message, .. } => match &message.message {
                    Some(integration::grpc::v0_4::node_message::Message::CommandReceipt(
                        receipt,
                    )) => Some(receipt.clone()),
                    _ => None,
                },
                _ => None,
            };
            let transition = self.events.with_input_savepoint(|| {
                // A heartbeat can be rejected only during bridge ingestion. All subsequent
                // application reductions either succeed or abort the entire private batch.
                if bridge_only {
                    let mut bridge = {
                        let _cloning = StageObservation::start(
                            self.diagnostics,
                            kind,
                            DiagnosticStage::Clone,
                            identity,
                        );
                        candidate.bridge.clone()
                    };
                    bridge
                        .consume_received(event, received, now, &correlation)
                        .map_err(classify_fact_error)?;
                    candidate.bridge = bridge;
                    return self.finish_fact(candidate, false, now, &correlation);
                }
                if let GrpcNodeEvent::NodeMessage {
                    node_id,
                    session_id,
                    message,
                } = &event
                    && let Some(
                        integration::grpc::v0_4::node_message::Message::MemoryUseQueryReceipt(
                            receipt,
                        ),
                    ) = &message.message
                {
                    super::memory_use_query::receipt(
                        candidate, node_id, session_id, receipt, received, now,
                    )
                    .map_err(FactFailure::Rejected)?;
                }
                if let GrpcNodeEvent::NodeMessage {
                    node_id,
                    session_id,
                    message,
                } = &event
                    && let Some(integration::grpc::v0_4::node_message::Message::MemoryUseReceipt(
                        receipt,
                    )) = &message.message
                {
                    super::memory_use::receipt(
                        candidate, node_id, session_id, receipt, received, now,
                    )
                    .map_err(FactFailure::Rejected)?;
                }
                if let GrpcNodeEvent::NodeMessage {
                    node_id,
                    session_id,
                    message,
                } = &event
                    && let Some(
                        integration::grpc::v0_4::node_message::Message::MemoryControlReceipt(
                            receipt,
                        ),
                    ) = &message.message
                {
                    super::memory_preparation::receipt(
                        candidate, node_id, session_id, receipt, received, now,
                    )
                    .map_err(FactFailure::Rejected)?;
                }

                if let GrpcNodeEvent::NodeMessage {
                    node_id,
                    session_id,
                    message,
                } = &event
                    && let Some(
                        integration::grpc::v0_4::node_message::Message::MemoryImportQueryReceipt(
                            receipt,
                        ),
                    ) = &message.message
                {
                    if receipt.session_id != *session_id {
                        return Err(FactFailure::Rejected(
                            "Memory query receipt session differs".into(),
                        ));
                    }
                    super::memory_query::receipt(
                        candidate,
                        node_id,
                        receipt,
                        received,
                        &mut self.events.clone(),
                    )
                    .map_err(FactFailure::Rejected)?;
                }
                if let GrpcNodeEvent::NodeMessage {
                    node_id,
                    session_id,
                    message,
                } = &event
                    && let Some(
                        integration::grpc::v0_4::node_message::Message::MemoryImportReceipt(
                            receipt,
                        ),
                    ) = &message.message
                {
                    if receipt.session_id != *session_id {
                        return Err(FactFailure::Rejected(
                            "Memory receipt session differs".into(),
                        ));
                    }
                    super::memory_import::receipt(candidate, node_id, receipt, received)
                        .map_err(FactFailure::Rejected)?;
                }
                candidate
                    .bridge
                    .consume_received(event, received, now, &correlation)
                    .map_err(classify_fact_error)?;
                if let Some((node_id, session_id)) = &session {
                    let node_id = domain::NodeId::new(node_id).map_err(|error| {
                        FactFailure::Fatal(Box::new(
                            orchestration::IntegrationRuntimeError::Domain(error),
                        ))
                    })?;
                    if let Some(receipt) = &stop_receipt {
                        safety_stop::receipt(
                            candidate, &node_id, session_id, receipt, received, now,
                        )
                        .map_err(FactFailure::Rejected)?;
                    }
                }
                self.finish_fact(candidate, registration, now, &correlation)
            })?;
            drop(reduction);
            if let Some(error) = self.events.take_error()? {
                return Err(format!("durable fact event sink failed: {error}").into());
            }
            match transition {
                Ok(()) => {
                    if let Some(accepted) = isolated {
                        working = Some(accepted);
                    }
                    dispositions.push(Ok(()));
                }
                Err(FactFailure::Rejected(reason)) => {
                    if let Some(session) = session {
                        rejected_sessions.insert(session);
                    }
                    dispositions.push(Err(reason));
                }
                Err(FactFailure::Fatal(error)) => return Err(error),
            }
        }
        let Some(mut working) = working else {
            self.events.rollback_batch()?;
            // Keep rejected-session behavior independent of batch composition.  A batch that
            // contains no accepted input still has to fence every route whose fact was rejected;
            // otherwise the same invalid session remains eligible for the next transport fact,
            // while the identical input in a mixed batch would have fenced it after Commit.
            for (node, session) in rejected_sessions {
                self.router.fence_current_session(&node, &session)?;
            }
            return Ok(dispositions);
        };
        let serialization = StageObservation::start(
            self.diagnostics,
            DiagnosticKind::Other,
            DiagnosticStage::Serialize,
            None,
        );
        let import_prepared_at = self.clock.now();
        super::memory_preparation::prepare(&mut working, import_prepared_at)?;
        super::memory_use::prepare(&mut working, import_prepared_at)?;
        super::memory_import::prepare(&mut working, import_prepared_at);
        let checkpoint = super::persistence::server_checkpoint_into(
            &working,
            self.events.take_checkpoint_buffer(),
        )?;
        drop(serialization);
        self.diagnostics.value(
            DiagnosticKind::Other,
            DiagnosticStage::CheckpointBytes,
            checkpoint.len() as u64,
            None,
        );
        if !only_periodic
            || !self
                .events
                .rollback_unchanged_internal_batch(SERVER_CHECKPOINT_SCHEMA, &checkpoint)?
        {
            let save = StageObservation::start(
                self.diagnostics,
                DiagnosticKind::Other,
                DiagnosticStage::Save,
                None,
            );
            let event_sequence = self.events.current_batch_event_sequence()?;
            let command = control_command_journal_entry_for_state(
                format!("node-fact-batch:{event_sequence}:{input_digest}"),
                Some("integration.node-fact-batch".to_string()),
                input_digest,
                &working,
                event_sequence,
            )?;
            self.events.save_checkpoint_with_class_binding_digest(
                SERVER_CHECKPOINT_SCHEMA,
                checkpoint,
                command,
                state::CommandJournalClass::NodeFacts,
            )?;
            drop(save);
            let commit = StageObservation::start(
                self.diagnostics,
                DiagnosticKind::Other,
                DiagnosticStage::Commit,
                None,
            );
            self.events.commit_batch()?;
            drop(commit);
        } else {
            self.events.recycle_checkpoint_buffer(checkpoint);
        }
        for (node, session) in rejected_sessions {
            self.router.fence_current_session(&node, &session)?;
        }
        let mut live = self
            .controller
            .lock()
            .map_err(|_| "controller lock is poisoned after Commit")?;
        let has_memory_imports = !working.memory_imports.is_empty();
        *live = working;
        if !live.memory_preparation.records.is_empty() {
            super::memory_preparation::flush(&live, import_prepared_at, self.clock.now());
        }
        if !live.memory_use.records.is_empty() {
            super::memory_use::flush(&live, import_prepared_at, self.clock.now());
        }
        if has_memory_imports {
            super::memory_import::flush(&live, import_prepared_at, self.clock.now());
        }
        let _outbox = StageObservation::start(
            self.diagnostics,
            DiagnosticKind::Other,
            DiagnosticStage::Outbox,
            None,
        );
        if let Err(error) = flush_unisolated_dispatch(&mut live, self.clock) {
            eprintln!("durable command outbox delivery deferred: {error}");
        }
        Ok(dispositions)
    }

    /// After ingestion and receipts, every failure aborts the entire uncommitted transaction.
    fn finish_fact(
        &self,
        candidate: &mut ControllerState,
        registration: bool,
        now: domain::TimestampMs,
        correlation: &domain::CorrelationId,
    ) -> Result<(), FactFailure> {
        safety_stop::tick(candidate, now).map_err(|error| {
            FactFailure::Fatal(Box::new(orchestration::IntegrationRuntimeError::Protocol(
                error,
            )))
        })?;
        self.derive(candidate, registration, now, correlation)
            .map_err(FactFailure::Fatal)
    }

    /// Runs the unchanged authority sequence; registration still cannot activate Ready work.
    fn derive(
        &self,
        candidate: &mut ControllerState,
        registration: bool,
        now: domain::TimestampMs,
        correlation: &domain::CorrelationId,
    ) -> Result<(), DriverError> {
        let mut events = self.events.clone();
        candidate.bridge.refresh_beliefs(now, correlation)?;
        apply_runtime_events(candidate, now, correlation, &mut events)?;
        if !registration {
            begin_current_ambiguity_recoveries(candidate, now, correlation, &mut events)?;
            resume_pending_recoveries(candidate, now, correlation, &mut events)?;
        }
        apply_pending_cancellations(candidate, now, correlation, &mut events)?;
        apply_runtime_outcomes(candidate, now, correlation, &mut events)?;
        semantic_verifier::apply_pending(candidate, now, correlation, &mut events)?;
        if !registration {
            drive_ready_tasks(candidate, now, correlation, &mut events)?;
            drive_rebound_attempts(candidate, now, correlation)?;
            semantic_verifier::monitor_active(candidate, now)?;
        }
        Ok(())
    }
}

#[cfg(test)]
mod classification_tests {
    use super::*;

    /// The same diagnostic text cannot downgrade an internal Control invariant to input rejection.
    #[test]
    fn registration_rejection_does_not_hide_internal_proposals() {
        let detail = "resource identity conflict".to_owned();
        assert!(matches!(
            classify_fact_error(control::ControlError::RegistrationRejected(detail.clone()).into()),
            FactFailure::Rejected(_)
        ));
        assert!(matches!(
            classify_fact_error(control::ControlError::InvalidProposal(detail).into()),
            FactFailure::Fatal(_)
        ));
    }
}
