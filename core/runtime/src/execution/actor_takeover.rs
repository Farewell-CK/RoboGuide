//! A physical attempt retains its stop budget and the operator's one-shot standby selection together.

use super::*;
use domain::{ActorTakeoverTarget, TimestampMs};
use serde::{Deserialize, Serialize};

/// The original execution ID keys the enclosing recovery stop and the frozen target.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ActorTakeoverIntent {
    /// Exact Role, Actor, physical routes, registry revision and external evidence.
    pub target: ActorTakeoverTarget,
    /// Controller time when the operator chose the standby.
    pub requested_at_ms: u64,
    /// Original requested interval, retained to detect conflicting retries.
    pub timeout_ms: u64,
    /// Exclusive admission deadline, also bounded by the original stop.
    pub deadline_ms: u64,
    /// Control records a successful transfer only after the original commitment is consumed.
    pub phase: ActorTakeoverPhase,
}

/// Durable disposition of the standby selection. The parent stop separately owns cancellation and expiry.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ActorTakeoverPhase {
    /// The exact standby may be considered after a timely physical stop.
    Pending,
    /// Control consumed the selection and changed the original ActorBinding.
    Consumed,
    /// The original routing or admission no longer permits this target.
    Invalidated,
}

/// Ordinary stops retain their original JSON. A scoped row lacks the legacy required execution_id
/// at its root, so a previous writer cannot silently resume it as ordinary same-owner recovery.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(untagged, deny_unknown_fields)]
pub(super) enum StoredRecoveryStop {
    /// Complete original stop and its operator-selected standby.
    Scoped {
        /// Runtime owns the original cancellation and proof clocks.
        stop: RecoveryStopIntent,
        /// The application consumes this selection in the Rebind transaction.
        actor_takeover: Box<ActorTakeoverIntent>,
    },
    /// Legacy and ordinary Role recoveries serialize directly as the original stop.
    Role(RecoveryStopIntent),
}

impl StoredRecoveryStop {
    /// Reads the same original Runtime authority from either checkpoint shape.
    pub(super) fn stop(&self) -> &RecoveryStopIntent {
        match self {
            Self::Role(stop) | Self::Scoped { stop, .. } => stop,
        }
    }

    /// Exposes the standby only when explicitly frozen for this stop.
    pub(super) fn takeover(&self) -> Option<&ActorTakeoverIntent> {
        match self {
            Self::Scoped { actor_takeover, .. } => Some(actor_takeover),
            Self::Role(_) => None,
        }
    }
}

impl std::ops::Deref for StoredRecoveryStop {
    type Target = RecoveryStopIntent;
    /// Exposes stop fields independently of the optional routing restriction.
    fn deref(&self) -> &Self::Target {
        self.stop()
    }
}

impl std::ops::DerefMut for StoredRecoveryStop {
    /// Updates only the original Runtime stop, preserving its immutable routing restriction.
    fn deref_mut(&mut self) -> &mut Self::Target {
        match self {
            Self::Role(stop) | Self::Scoped { stop, .. } => stop,
        }
    }
}

impl RuntimeExecutionCheckpoint {
    /// Identifies opt-in scoped stop rows that older checkpoint generations cannot carry.
    pub fn has_actor_takeovers(&self) -> bool {
        self.recovery_stops
            .values()
            .any(|stop| stop.takeover().is_some())
    }
}

impl ActorTakeoverIntent {
    /// Keeps the exact stop, slot and original deadlines joined on admission and restore.
    pub(super) fn validate(
        &self,
        stop: &RecoveryStopIntent,
        command: &ExecutionCommand,
    ) -> Result<(), ExecutionRuntimeError> {
        let target = &self.target;
        if target.group_id != *command.group_id()
            || target.task_ref != *command.task_ref()
            || target.role_id != *command.role_id()
            || target.previous_node_id != *command.node_id()
            || target.previous_entity_id == target.replacement_entity_id
            || target.previous_node_id == target.replacement_node_id
            || !domain::ContentDigest::new(&target.evidence_digest)
                .is_ok_and(|digest| digest.as_str() == target.evidence_digest)
            || !(1..=3_600_000).contains(&self.timeout_ms)
            || self.requested_at_ms < stop.requested_at_ms
            || self.requested_at_ms >= self.deadline_ms
            || self
                .requested_at_ms
                .checked_add(self.timeout_ms)
                .map(|t| t.min(stop.deadline_ms))
                != Some(self.deadline_ms)
            || self.phase == ActorTakeoverPhase::Consumed
                && (!stop.release_authorized
                    || !stop.confirmed_at_ms.is_some_and(|t| t < self.deadline_ms))
        {
            return Err(ExecutionRuntimeError::InvalidCheckpoint(
                "takeover conflicts with original stop, scope or budget".into(),
            ));
        }
        Ok(())
    }
}

impl RuntimeExecutionManager {
    /// Reads the persisted target of exactly one physical attempt.
    pub fn actor_takeover(&self, id: &str) -> Option<&ActorTakeoverIntent> {
        self.recovery_stops.get(id)?.takeover()
    }

    /// Associates one immutable standby with an existing current stop without renewing its authority.
    pub fn attach_actor_takeover(
        &mut self,
        id: &str,
        target: ActorTakeoverTarget,
        now: TimestampMs,
        timeout_ms: u64,
    ) -> Result<(), ExecutionRuntimeError> {
        let command = self.execution_command(id).ok_or_else(|| {
            ExecutionRuntimeError::ExecutionConflict("missing original attempt".into())
        })?;
        if self.current_attempt_id(command.group_id(), command.task_ref(), command.role_id())
            != Some(id)
            || !matches!(
                self.recovery_stop_disposition(id, now),
                RecoveryStopDisposition::AwaitingStop
                    | RecoveryStopDisposition::StopConfirmed
                    | RecoveryStopDisposition::ReplacementPending
            )
            || self.actor_takeover(id).is_some()
        {
            return Err(ExecutionRuntimeError::ExecutionConflict(
                "takeover requires a current unused recovery stop".into(),
            ));
        }
        let stop = self
            .recovery_stop(id)
            .expect("disposition requires a stop")
            .clone();
        let intent = ActorTakeoverIntent {
            target,
            requested_at_ms: now.as_millis(),
            timeout_ms,
            deadline_ms: now
                .as_millis()
                .checked_add(timeout_ms)
                .ok_or_else(|| {
                    ExecutionRuntimeError::ExecutionConflict("takeover budget overflow".into())
                })?
                .min(stop.deadline_ms),
            phase: ActorTakeoverPhase::Pending,
        };
        intent.validate(&stop, command)?;
        self.recovery_stops.insert(
            id.to_owned(),
            StoredRecoveryStop::Scoped {
                stop,
                actor_takeover: Box::new(intent),
            },
        );
        Ok(())
    }

    /// Closes one pending selection, preserving the original witness for diagnostics and replay refusal.
    pub fn finish_actor_takeover(
        &mut self,
        id: &str,
        phase: ActorTakeoverPhase,
    ) -> Result<(), ExecutionRuntimeError> {
        match self.recovery_stops.get_mut(id) {
            Some(StoredRecoveryStop::Scoped {
                stop,
                actor_takeover,
            }) if actor_takeover.phase == ActorTakeoverPhase::Pending
                && (phase == ActorTakeoverPhase::Invalidated
                    || phase == ActorTakeoverPhase::Consumed
                        && stop.release_authorized
                        && stop.confirmed_at_ms.is_some()) =>
            {
                actor_takeover.phase = phase;
                Ok(())
            }
            _ => Err(ExecutionRuntimeError::ExecutionConflict(
                "takeover is not consumable".into(),
            )),
        }
    }
}
