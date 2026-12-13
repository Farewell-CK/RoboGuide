//! Bridge construction, checkpointing, and protocol event ingestion.

use super::*;

impl<E: EventSink + Clone> IntegrationRuntimeBridge<E> {
    /// Borrows the composition-owned evidence port for checkpoint durability profile inspection.
    pub fn event_sink(&self) -> &E {
        &self.events
    }
    /// Installs a best-effort diagnostic sink without changing any authority or checkpoint.
    pub fn set_diagnostics(&mut self, diagnostics: ports::DiagnosticHandle) {
        self.diagnostics = diagnostics;
    }

    /// Returns the observation-only sink used by application transaction stages.
    pub fn diagnostics(&self) -> &ports::DiagnosticHandle {
        &self.diagnostics
    }

    /// Reads current transport-only session/age metadata; it never establishes Control liveness.
    pub fn diagnostic_session(
        &self,
        node_id: &str,
    ) -> Result<Option<(String, std::time::Duration)>, IntegrationRuntimeError> {
        self.router
            .diagnostic_session(node_id)
            .map_err(|error| IntegrationRuntimeError::Protocol(error.to_string()))
    }
    /// Creates the composition bridge around existing core authorities.
    pub fn new(
        control: ControlPlane,
        state: InMemorySharedNodeState,
        events: E,
        router: GrpcNodeRouter,
    ) -> Self {
        Self::new_with_lease_policy(control, state, events, router, NodeLeasePolicy::default())
    }

    /// Creates the composition bridge with an application-owned Node lease policy.
    pub fn new_with_lease_policy(
        control: ControlPlane,
        state: InMemorySharedNodeState,
        events: E,
        router: GrpcNodeRouter,
        node_lease_policy: NodeLeasePolicy,
    ) -> Self {
        Self {
            diagnostics: ports::DiagnosticHandle::default(),
            control: CachedControl::new(control),
            state,
            state_records: StateRecordProjection::new(),
            telemetry_persistence: Default::default(),
            deferred_state: BTreeMap::new(),
            task_satisfaction: InMemoryTaskSatisfactionState::new(),
            events,
            router,
            node_lease_policy,
            peer_ready_timeout_ms: None,
            runtime: CachedRuntime::new(RuntimeExecutionManager::new()),
            runtime_events: VecDeque::new(),
            restored_recovery_pending: false,
        }
    }

    /// Selects the inner writer schema from the same cached snapshot as the encoded Runtime.
    pub fn checkpoint_schema(&self) -> Result<&'static str, IntegrationRuntimeError> {
        Ok(self.runtime.cached_entry()?.schema)
    }

    /// Serializes a versioned checkpoint of Control, Shared State, and Runtime projections.
    pub fn checkpoint_json(&self) -> Result<String, IntegrationRuntimeError> {
        self.checkpoint_json_for_schema(self.checkpoint_schema()?)
    }

    /// Borrows the exact cached `ControlCheckpoint` JSON slice without cloning or re-serializing.
    pub fn control_checkpoint_raw_json(&self) -> Result<&str, IntegrationRuntimeError> {
        Ok(self.control.checkpoint_raw()?.get())
    }

    /// Verifies the wrapper's expected schema on the exact typed value sent to the serializer.
    pub fn checkpoint_json_for_schema(
        &self,
        expected: &str,
    ) -> Result<String, IntegrationRuntimeError> {
        let checkpoint = ControllerCheckpointView {
            schema: self.checkpoint_schema()?,
            control: self.control.checkpoint_raw()?,
            nodes: self.state.checkpoint_snapshots(),
            state_records: self.checkpoint_state_records(),
            task_satisfaction: self.task_satisfaction.snapshots(),
            runtime: self.runtime.checkpoint_raw()?,
        };
        if checkpoint.schema != expected {
            return Err(IntegrationRuntimeError::Checkpoint(
                "Integration checkpoint schema changed unexpectedly".into(),
            ));
        }
        serde_json::to_string(&checkpoint)
            .map_err(|error| IntegrationRuntimeError::Checkpoint(error.to_string()))
    }

    /// Appends the exact JSON-escaped string token `""{...}""` for `checkpoint_json_for_schema`
    /// directly into `out`, avoiding intermediate multi-MB buffers and redundant JSON validation scans.
    pub fn write_checkpoint_json_escaped(
        &self,
        expected: &str,
        out: &mut String,
    ) -> Result<(), IntegrationRuntimeError> {
        let schema = self.checkpoint_schema()?;
        if schema != expected {
            return Err(IntegrationRuntimeError::Checkpoint(
                "Integration checkpoint schema changed unexpectedly".into(),
            ));
        }
        let schema_quoted = serde_json::to_string(schema)
            .map_err(|error| IntegrationRuntimeError::Checkpoint(error.to_string()))?;
        let prefix = escape_json_inner(&format!(r#"{{"schema":{schema_quoted},"control":"#))?;
        let control_escaped = self.control.checkpoint_escaped_inner()?;
        let dynamic = serde_json::to_string(&ControllerCheckpointDynamicFields {
            nodes: self.state.checkpoint_snapshots(),
            state_records: self.checkpoint_state_records(),
            task_satisfaction: self.task_satisfaction.snapshots(),
        })
        .map_err(|error| IntegrationRuntimeError::Checkpoint(error.to_string()))?;
        let dynamic_inner = dynamic
            .strip_prefix('{')
            .and_then(|value| value.strip_suffix('}'))
            .ok_or_else(|| {
                IntegrationRuntimeError::Checkpoint(
                    "integration checkpoint dynamic fields encoding malformed".into(),
                )
            })?;
        let middle = escape_json_inner(&format!(r#",{dynamic_inner},"runtime":"#))?;
        let runtime_escaped = self.runtime.checkpoint_escaped_inner()?;
        out.reserve(
            3 + prefix.len() + control_escaped.len() + middle.len() + runtime_escaped.len(),
        );
        out.push('"');
        out.push_str(&prefix);
        out.push_str(control_escaped);
        out.push_str(&middle);
        out.push_str(runtime_escaped);
        out.push('}');
        out.push('"');
        Ok(())
    }

    /// Builds the pre-escaped JSON string token for `checkpoint_json_for_schema` without re-escaping cached Control/Runtime.
    #[cfg(test)]
    pub fn checkpoint_json_escaped_raw(
        &self,
        expected: &str,
    ) -> Result<Box<serde_json::value::RawValue>, IntegrationRuntimeError> {
        let mut out = String::new();
        self.write_checkpoint_json_escaped(expected, &mut out)?;
        serde_json::value::RawValue::from_string(out)
            .map_err(|error| IntegrationRuntimeError::Checkpoint(error.to_string()))
    }

    /// Restores one versioned checkpoint with fresh routes and conservative process-local facts.
    ///
    /// Leases are cleared by Control restore, node liveness is reset by State restore, and every
    /// nonterminal execution becomes Unknown. This method never routes or replays a command.
    pub fn restore_from_checkpoint(
        checkpoint_json: &str,
        events: E,
        router: GrpcNodeRouter,
        restored_at: TimestampMs,
    ) -> Result<Self, IntegrationRuntimeError> {
        Self::restore_from_checkpoint_with_lease_policy(
            checkpoint_json,
            events,
            router,
            restored_at,
            NodeLeasePolicy::default(),
        )
    }

    /// Restores a checkpoint with the application-owned Node lease policy.
    pub fn restore_from_checkpoint_with_lease_policy(
        checkpoint_json: &str,
        events: E,
        router: GrpcNodeRouter,
        restored_at: TimestampMs,
        node_lease_policy: NodeLeasePolicy,
    ) -> Result<Self, IntegrationRuntimeError> {
        let checkpoint: ControllerCheckpoint = serde_json::from_str(checkpoint_json)
            .map_err(|error| IntegrationRuntimeError::Checkpoint(error.to_string()))?;
        // v24 has all v23 authority checks plus exactly one additional Runtime requirement.
        let timed = checkpoint.schema == TIMED_PEER_CHECKPOINT_SCHEMA;
        if timed != checkpoint.runtime.has_peer_ready_deadlines() {
            return Err(IntegrationRuntimeError::Checkpoint(
                "peer readiness deadlines disagree with checkpoint schema".into(),
            ));
        }
        let schema = if timed {
            CONTROLLER_CHECKPOINT_SCHEMA
        } else {
            checkpoint.schema.as_str()
        };
        if schema != CONTROLLER_CHECKPOINT_SCHEMA && checkpoint.runtime.has_actor_takeovers() {
            return Err(IntegrationRuntimeError::Checkpoint(
                "historical checkpoint cannot carry an Actor takeover".into(),
            ));
        }
        if !matches!(
            schema,
            CONTROLLER_CHECKPOINT_SCHEMA
                | PRE_RUNTIME_REVISION_CONTROLLER_CHECKPOINT_SCHEMA
                | PRE_MEMORY_PREPARATION_CONTROLLER_CHECKPOINT_SCHEMA
                | PRE_MEMORY_AUTHORITY_CONTROLLER_CHECKPOINT_SCHEMA
                | PRE_SATISFACTION_CONTROLLER_CHECKPOINT_SCHEMA
                | PRE_TIMING_CONTROLLER_CHECKPOINT_SCHEMA
                | PRE_GROUP_RECOVERY_CONTROLLER_CHECKPOINT_SCHEMA
                | PRE_RECOVERY_CONTROLLER_CHECKPOINT_SCHEMA
                | PREVIOUS_CONTROLLER_CHECKPOINT_SCHEMA
                | LEGACY_CONTROLLER_CHECKPOINT_SCHEMA
        ) {
            return Err(IntegrationRuntimeError::Checkpoint(format!(
                "unsupported controller checkpoint schema {}",
                checkpoint.schema
            )));
        }
        if !matches!(
            schema,
            CONTROLLER_CHECKPOINT_SCHEMA
                | PRE_RUNTIME_REVISION_CONTROLLER_CHECKPOINT_SCHEMA
                | PRE_MEMORY_PREPARATION_CONTROLLER_CHECKPOINT_SCHEMA
                | PRE_MEMORY_AUTHORITY_CONTROLLER_CHECKPOINT_SCHEMA
                | PRE_SATISFACTION_CONTROLLER_CHECKPOINT_SCHEMA
                | PRE_TIMING_CONTROLLER_CHECKPOINT_SCHEMA
        ) && checkpoint.runtime.has_group_recovery_history()
        {
            return Err(IntegrationRuntimeError::Checkpoint(
                "pre-Group checkpoint contains Group recovery permission".into(),
            ));
        }
        if !matches!(
            schema,
            CONTROLLER_CHECKPOINT_SCHEMA
                | PRE_RUNTIME_REVISION_CONTROLLER_CHECKPOINT_SCHEMA
                | PRE_MEMORY_PREPARATION_CONTROLLER_CHECKPOINT_SCHEMA
                | PRE_MEMORY_AUTHORITY_CONTROLLER_CHECKPOINT_SCHEMA
                | PRE_SATISFACTION_CONTROLLER_CHECKPOINT_SCHEMA
                | PRE_TIMING_CONTROLLER_CHECKPOINT_SCHEMA
        ) && checkpoint.runtime.has_terminal_receive_times()
        {
            return Err(IntegrationRuntimeError::Checkpoint(
                "pre-timing checkpoint contains terminal receive-time authority".into(),
            ));
        }
        let control = ControlPlane::restore(checkpoint.control)?;
        if schema != CONTROLLER_CHECKPOINT_SCHEMA
            && (control.mission_goal_contracts().next().is_some()
                || control
                    .groups()
                    .any(|group| group.superseded_by().is_some()))
        {
            return Err(IntegrationRuntimeError::Checkpoint(
                "legacy inner wrapper contains original goal or plan revision authority".into(),
            ));
        }
        if !matches!(
            schema,
            CONTROLLER_CHECKPOINT_SCHEMA | PRE_RUNTIME_REVISION_CONTROLLER_CHECKPOINT_SCHEMA
        ) && (checkpoint.runtime.has_memory_prerequisites()
            || control
                .groups()
                .any(|group| group.has_memory_requirements()))
        {
            return Err(IntegrationRuntimeError::Checkpoint(
                "legacy inner wrapper contains Memory prerequisite authority".into(),
            ));
        }

        if !matches!(
            schema,
            CONTROLLER_CHECKPOINT_SCHEMA
                | PRE_RUNTIME_REVISION_CONTROLLER_CHECKPOINT_SCHEMA
                | PRE_MEMORY_PREPARATION_CONTROLLER_CHECKPOINT_SCHEMA
        ) && (control
            .groups()
            .any(|group| group.membership_version().is_some())
            || control.memory_authorization_registry().is_some()
            || control.artifact_authorization_registry().is_some())
        {
            return Err(IntegrationRuntimeError::Checkpoint(
                "legacy checkpoint contains Memory membership authority".into(),
            ));
        }
        let state = InMemorySharedNodeState::restore(checkpoint.nodes, restored_at)
            .map_err(IntegrationRuntimeError::Checkpoint)?;
        let state_records = StateRecordProjection::restore(checkpoint.state_records)
            .map_err(|error| IntegrationRuntimeError::Checkpoint(error.to_string()))?;
        let task_satisfaction =
            InMemoryTaskSatisfactionState::restore(checkpoint.task_satisfaction)
                .map_err(|error| IntegrationRuntimeError::Checkpoint(error.to_string()))?;
        let runtime = RuntimeExecutionManager::restore(checkpoint.runtime)
            .map_err(|error| IntegrationRuntimeError::Checkpoint(error.to_string()))?;
        Ok(Self {
            diagnostics: ports::DiagnosticHandle::default(),
            control: CachedControl::new(control),
            state,
            state_records,
            telemetry_persistence: Default::default(),
            deferred_state: BTreeMap::new(),
            task_satisfaction,
            events,
            router,
            node_lease_policy,
            peer_ready_timeout_ms: None,
            runtime: CachedRuntime::new(runtime),
            runtime_events: VecDeque::new(),
            restored_recovery_pending: true,
        })
    }

    /// Consumes one validated Integration Server event into Control, State, and Runtime evidence.
    pub fn consume(
        &mut self,
        event: GrpcNodeEvent,
        received_at: TimestampMs,
        correlation_id: &CorrelationId,
    ) -> Result<(), IntegrationRuntimeError> {
        self.consume_received(event, received_at, received_at, correlation_id)
    }

    /// Preserves actual ingress ages while current decisions and deadline refresh use the same Clock's fresh time.
    pub fn consume_received(
        &mut self,
        event: GrpcNodeEvent,
        received_at: TimestampMs,
        decision_at: TimestampMs,
        correlation_id: &CorrelationId,
    ) -> Result<(), IntegrationRuntimeError> {
        if received_at > decision_at {
            return Err(IntegrationRuntimeError::Protocol(
                "ingress receive time exceeds decision time".into(),
            ));
        }
        self.refresh_node_evidence(decision_at, correlation_id)?;
        if self
            .runtime
            .needs_peer_channel_deadline_refresh(decision_at)
        {
            self.runtime.refresh_peer_channel_deadlines(decision_at);
        }
        match event {
            GrpcNodeEvent::Registered {
                certificate_expires_at_ms,
                certificate_digest,
                session_id,
                lease_id,
                registration,
            } => {
                if self
                    .router
                    .routed_session_matches(&registration.node_id, &session_id)
                    .map_err(|error| IntegrationRuntimeError::Protocol(error.to_string()))?
                    == Some(false)
                {
                    return Err(IntegrationRuntimeError::FactRejected(
                        "registration session was superseded".into(),
                    ));
                }
                let registration = registration_from_wire(registration)?;
                let node_id = registration.node_id().clone();
                let lease = NodeLease::new(
                    LeaseId::new(lease_id)?,
                    node_id.clone(),
                    decision_at,
                    self.node_lease_policy.lease_duration_ms(),
                )?;
                self.control.register_node_with_lease_received(
                    &mut self.state,
                    registration,
                    NodeStatus::new(NodeHealth::Offline, received_at),
                    lease,
                    received_at,
                    decision_at,
                    correlation_id,
                    &mut self.events,
                )?;
                self.control.register_authenticated_node_session(
                    &node_id,
                    &session_id,
                    self.node_lease_policy.lease_duration_ms(),
                    certificate_digest,
                    certificate_expires_at_ms,
                )?;
                self.runtime.fence_peer_channels_for_node(&node_id);
                self.runtime.fence_progress_for_node(&node_id);
            }
            GrpcNodeEvent::NodeMessage {
                node_id,
                session_id,
                message,
            } => {
                // Direct composition callers may replay a protocol fact without a live gRPC
                // route.  When a route exists, however, the session fence is authoritative and
                // stale or expired sessions must be ignored.
                let current = if self
                    .router
                    .has_session(&node_id)
                    .map_err(|error| IntegrationRuntimeError::Protocol(error.to_string()))?
                {
                    self.router
                        .session_is_current(&node_id, &session_id)
                        .map_err(|error| IntegrationRuntimeError::Protocol(error.to_string()))?
                } else {
                    true
                };
                let current = current
                    && (self.control.node_identity_registry().is_none()
                        || self.control.source_session_is_current(
                            &NodeId::new(&node_id)?,
                            &session_id,
                            decision_at,
                        ));
                if !current {
                    if self.control.node_identity_registry().is_some() {
                        return Err(IntegrationRuntimeError::FactRejected(
                            "Node identity/session is no longer authorized".into(),
                        ));
                    }
                    return Ok(());
                }
                match message.message {
                    Some(NodePayload::Heartbeat(heartbeat)) => {
                        let node_id = NodeId::new(node_id)?;
                        let lease_id = LeaseId::new(heartbeat.lease_id)?;
                        let status = status_from_wire(heartbeat.status.as_ref(), received_at)?;
                        self.control.accept_received_heartbeat(
                            &mut self.state,
                            NodeHeartbeat::new(node_id, lease_id, status),
                            heartbeat.sequence,
                            received_at,
                            decision_at,
                            self.node_lease_policy.lease_duration_ms(),
                            correlation_id,
                            &mut self.events,
                        )?;
                    }
                    Some(NodePayload::ExecutionEvent(event)) => self.consume_execution(
                        ReceivedExecutionFact {
                            node_id: &node_id,
                            execution_id: &event.execution_id,
                            sequence: event.sequence,
                            phase: event.phase,
                            reason: &event.reason,
                        },
                        received_at,
                        correlation_id,
                    )?,
                    Some(NodePayload::ExecutionSnapshot(snapshot)) => self.consume_execution(
                        ReceivedExecutionFact {
                            node_id: &node_id,
                            execution_id: &snapshot.execution_id,
                            sequence: snapshot.last_sequence,
                            phase: snapshot.phase,
                            reason: &snapshot.reason,
                        },
                        received_at,
                        correlation_id,
                    )?,
                    Some(NodePayload::RegistrationUpdate(update)) => {
                        let registration =
                            registration_from_wire(update.registration.ok_or_else(|| {
                                IntegrationRuntimeError::FactRejected(
                                    "registration update is empty".to_string(),
                                )
                            })?)?;
                        self.control.update_node_registration(
                            &mut self.state,
                            registration,
                            received_at,
                            correlation_id,
                            &mut self.events,
                        )?;
                        // A complete registration snapshot may change the LocalSystem that owns
                        // a committed capability. Require fresh endpoint proof under the new
                        // snapshot instead of retaining readiness admitted under the old one.
                        let node_id = NodeId::new(&node_id)?;
                        self.runtime.fence_peer_channels_for_node(&node_id);
                        self.runtime.fence_progress_for_node(&node_id);
                    }
                    Some(NodePayload::StateObservationBatch(batch)) => {
                        self.consume_state_observations(
                            &node_id,
                            &session_id,
                            batch.sequence,
                            batch.observations,
                            received_at,
                            correlation_id,
                        )?;
                    }
                    Some(NodePayload::PeerChannelReadiness(readiness)) => {
                        self.consume_peer_channel_readiness(
                            &node_id,
                            &session_id,
                            readiness,
                            received_at,
                            decision_at,
                            correlation_id,
                        )?;
                    }
                    Some(NodePayload::CommandReceipt(receipt)) => {
                        self.consume_command_receipt(
                            &node_id,
                            &session_id,
                            receipt,
                            received_at,
                            correlation_id,
                        )?;
                    }
                    _ => {}
                }
            }
            GrpcNodeEvent::Unavailable {
                node_id,
                session_id: _,
            } => {
                // A delayed disconnect from an old route must never make a newer session
                // appear unreachable.
                if self
                    .router
                    .has_session(&node_id)
                    .map_err(|error| IntegrationRuntimeError::Protocol(error.to_string()))?
                {
                    return Ok(());
                }
                let node_id_value = NodeId::new(&node_id)?;
                self.control.fence_node_session(&node_id_value);
                self.state.record_node_liveness(
                    &node_id_value,
                    domain::NodeLivenessObservation::new(
                        domain::NodeLiveness::Unreachable,
                        received_at,
                    ),
                )?;
                self.runtime.fence_peer_channels_for_node(&node_id_value);
                self.observe_node_unavailable(
                    &node_id_value,
                    "Node Protocol route became unavailable",
                    received_at,
                    correlation_id,
                );
            }
        }
        Ok(())
    }
}

#[cfg(test)]
mod escaped_checkpoint_tests {
    use super::*;

    #[test]
    fn escaped_raw_checkpoint_matches_serde_json_string_byte_for_byte() {
        let bridge = IntegrationRuntimeBridge::new(
            ControlPlane::new(),
            InMemorySharedNodeState::new(),
            testkit::InMemoryEventLog::new(),
            GrpcNodeRouter::default(),
        );
        let plain = bridge
            .checkpoint_json_for_schema(CONTROLLER_CHECKPOINT_SCHEMA)
            .unwrap();
        let expected_quoted = serde_json::to_string(&plain).unwrap();
        let escaped_raw = bridge
            .checkpoint_json_escaped_raw(CONTROLLER_CHECKPOINT_SCHEMA)
            .unwrap();
        assert_eq!(escaped_raw.get(), expected_quoted);
    }

    #[test]
    fn cached_control_survives_liveness_and_invalidates_on_durable_mutation() {
        let mut bridge = IntegrationRuntimeBridge::new(
            ControlPlane::new(),
            InMemorySharedNodeState::new(),
            testkit::InMemoryEventLog::new(),
            GrpcNodeRouter::default(),
        );
        let initial_control = serde_json::to_string(&bridge.control().checkpoint()).unwrap();
        assert_eq!(
            bridge.control_checkpoint_raw_json().unwrap(),
            initial_control
        );

        // Lease-expiry check (no-op and lease/liveness paths) must preserve exact cached ControlCheckpoint.
        let correlation = CorrelationId::new("corr-cached-control").unwrap();
        let expired = bridge.tick(TimestampMs::new(1_000), &correlation).unwrap();
        assert!(expired.is_empty());
        assert_eq!(
            bridge.control_checkpoint_raw_json().unwrap(),
            initial_control
        );

        // Durable ControlPlane mutation via control_mut() must immediately invalidate the cache.
        let mission_id = domain::MissionId::new("mission-cache-invalidation").unwrap();
        bridge
            .control_mut()
            .register_mission_tenant(mission_id, "tenant-a")
            .unwrap();
        let updated_control = serde_json::to_string(&bridge.control().checkpoint()).unwrap();
        assert_ne!(updated_control, initial_control);
        assert_eq!(
            bridge.control_checkpoint_raw_json().unwrap(),
            updated_control
        );

        let plain = bridge
            .checkpoint_json_for_schema(CONTROLLER_CHECKPOINT_SCHEMA)
            .unwrap();
        let expected_quoted = serde_json::to_string(&plain).unwrap();
        let escaped_raw = bridge
            .checkpoint_json_escaped_raw(CONTROLLER_CHECKPOINT_SCHEMA)
            .unwrap();
        assert_eq!(escaped_raw.get(), expected_quoted);
    }
}
