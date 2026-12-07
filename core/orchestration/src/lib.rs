#![deny(clippy::missing_docs_in_private_items)]
#![deny(missing_docs)]
#![forbid(unsafe_code)]

//! Mission execution authority over the complete MissionPlan and its long-lived Group.

use control::{
    BoundedJointScheduler, ControlError, ControlPlane, GroupLifecycle, SchedulingReservationPhase,
    TaskSchedulingOutcome,
};
use domain::{
    CorrelationId, ExecutionGroupId, MissionId, MissionPlan, ResourceBindingScope, ResourceId,
    TaskExecutionLifecycle, TaskId, TaskRef, TimestampMs,
};
use ports::{EventSink, SharedNodeStateReader};
use std::collections::{BTreeMap, BTreeSet};
use std::fmt::{Display, Formatter};

mod integration_bridge;
mod mechanism_profile;
mod mission {
    //! Mission acceptance, scheduling, and lifecycle responsibilities.

    pub(super) mod checkpoint;
    pub(super) mod dispatch_policy;
    pub(super) mod goal;
    pub(super) mod isolation;
    pub(super) mod lifecycle;
    pub(super) mod preemption;
    pub(super) mod revision;
    pub(super) mod scheduling;
    pub(super) mod serialization;
    pub(super) mod timing;
    pub(super) mod timing_preview;
}
mod mission_contract;
mod scheduling_status;
pub use mission::dispatch_policy::{
    DISPATCH_TURN_LIMIT, MissionAdmissionLimits, MissionDispatchState,
};
pub use mission::timing_preview::{
    PlanTimingConflict, PlanTimingOffset, plan_timing_conflicts, project_plan_timing,
    validate_plan_dependency_windows,
};

pub use integration_bridge::{
    CONTROLLER_CHECKPOINT_SCHEMA, GroupSharedViewEntry, GroupSharedViewSnapshot,
    GroupSpatialVerification, GroupViewFreshness, IntegrationRuntimeBridge,
    IntegrationRuntimeError, MemoryDispatchPermit, ObservedTaskExecutionOutcome,
    ObservedTaskExecutionResult, RecoveryDeploymentSupport, RecoverySupportDisposition,
    RemoteExecutionStatus, TelemetryPersistencePolicy,
};
pub use mechanism_profile::SupportedMechanismProfile;
pub use mission::isolation::{
    MISSION_CRASH_LOOP_THRESHOLD, MISSION_CRASH_LOOP_WINDOW_MS, MISSION_HOLD_REVIEW_WINDOW_MS,
    MissionFailureClass, MissionFailureState, MissionIsolation, MissionIsolationSource,
};
pub use mission::preemption::FutureSchedulingPreemption;
pub use mission::revision::{
    AcceptedPlanRevision, MAX_MISSION_PLAN_REVISIONS, mission_plan_digest,
};
pub use mission::serialization::mission_plan_json as mission_plan_document;
pub use mission_contract::decode_mission_plan;
pub use scheduling_status::{SchedulingDeferral, SchedulingDisposition};

/// Mission execution lifecycle owned by orchestration rather than Runtime.
#[derive(Debug, Clone, Copy, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub enum MissionExecutionLifecycle {
    /// The complete plan is accepted and its Group has been created.
    Accepted,
    /// At least one Task is Ready, Active, Blocked, awaiting satisfaction, or completed.
    Running,
    /// An explicit cancellation was durably requested; active attempts are draining.
    Cancelling,
    /// Every Task in the accepted plan was explicitly satisfied and the Group was released.
    Completed,
    /// Mission policy declared a final failure and released the Group.
    Failed,
    /// An explicit cancellation terminated the Mission and released the Group.
    Cancelled,
}

/// One accepted MissionPlan and its single default Phase 1 Execution Group.
#[derive(Debug, Clone, PartialEq, serde::Serialize, serde::Deserialize)]
pub struct MissionExecution {
    /// Immutable independent original-goal gate; Task completion alone cannot satisfy it.
    #[serde(default)]
    goal_gate: Option<String>,
    /// Exact original independent receipt used for terminal Mission completion.
    #[serde(default)]
    goal_receipt: Option<String>,
    /// Original goal decision time; restore never refreshes historical freshness.
    #[serde(default)]
    goal_completed_at: Option<TimestampMs>,
    /// Immutable prior accepted configurations; the current plan remains the active authority.
    #[serde(default)]
    revisions: Vec<AcceptedPlanRevision>,
    /// Durable logical priority and waiting/service history.
    #[serde(default)]
    dispatch_policy: MissionDispatchState,
    /// Complete immutable plan used for DAG and completion decisions.
    plan: MissionPlan,
    /// Mission-level runtime coordination context.
    group_id: ExecutionGroupId,
    /// Current orchestration-owned lifecycle.
    lifecycle: MissionExecutionLifecycle,
    /// RoboGuide-local acceptance time anchoring relative scheduling constraints.
    accepted_at: TimestampMs,
    /// Last durable scheduling deferral reason per Task, used to suppress duplicate evidence.
    #[serde(default)]
    scheduling_deferrals: BTreeMap<TaskId, SchedulingDeferral>,
    /// Persistent execution hold, orthogonal to Mission semantics and physical lifecycle.
    #[serde(default)]
    isolation: Option<MissionIsolation>,
    /// Latest typed local failure, retained after an explicit hold resume for crash-loop fencing.
    #[serde(default)]
    failure_state: Option<MissionFailureState>,
    /// Highest nonrenewable isolation generation, retained after explicit resume.
    #[serde(default)]
    isolation_generation: u64,
}

impl MissionExecution {
    /// Returns logical scheduling policy without granting executor or resource authority.
    pub const fn dispatch_policy(&self) -> &MissionDispatchState {
        &self.dispatch_policy
    }
    /// Returns a persisted new-Execute hold without implying physical stop or Mission failure.
    pub const fn isolation(&self) -> Option<&MissionIsolation> {
        self.isolation.as_ref()
    }

    /// Returns whether the Mission is quarantined by the crash-loop breaker.
    pub fn is_crash_loop_quarantined(&self) -> bool {
        self.failure_state
            .as_ref()
            .is_some_and(|failure| failure.quarantined)
    }

    /// Returns the latest typed local failure evidence, if any.
    pub const fn failure_state(&self) -> Option<&MissionFailureState> {
        self.failure_state.as_ref()
    }
    /// Returns the complete accepted MissionPlan.
    pub const fn plan(&self) -> &MissionPlan {
        &self.plan
    }

    /// Returns the original goal/source interpretation digest independently of current candidate text.
    pub fn goal_gate(&self) -> Option<&str> {
        self.goal_gate.as_deref()
    }

    /// Returns the exact independent goal receipt that originally completed this Mission.
    pub fn goal_receipt_digest(&self) -> Option<&str> {
        self.goal_receipt.as_deref()
    }

    /// Returns the accepted runtime revision, with zero denoting the original immutable admission.
    pub fn plan_revision(&self) -> u64 {
        self.revisions.len() as u64
    }

    /// Returns original accepted versions and their exact completed-Task lineage.
    pub fn plan_revisions(&self) -> &[AcceptedPlanRevision] {
        &self.revisions
    }

    /// Returns the immutable original admission Group independently of the current configuration.
    pub fn original_group_id(&self) -> &ExecutionGroupId {
        self.revisions
            .first()
            .map_or(&self.group_id, |version| &version.source_group_id)
    }

    /// Returns the Mission-level Execution Group identity.
    pub const fn group_id(&self) -> &ExecutionGroupId {
        &self.group_id
    }

    /// Returns the orchestration-owned Mission lifecycle.
    pub const fn lifecycle(&self) -> MissionExecutionLifecycle {
        self.lifecycle
    }

    /// Returns the durable Mission acceptance time used by task timing offsets.
    pub const fn accepted_at(&self) -> TimestampMs {
        self.accepted_at
    }

    /// Returns durable scheduling evidence for one Task without granting binding authority.
    pub fn scheduling_deferral(&self, task_id: &TaskId) -> Option<SchedulingDeferral> {
        self.scheduling_deferrals.get(task_id).copied()
    }
}

/// Errors raised when Mission orchestration invariants are violated.
#[derive(Debug)]
pub enum OrchestrationError {
    /// Deployment bounds cannot admit another nonterminal Mission or its declared logical slots.
    AdmissionCapacityExceeded,
    /// Control rejected a lifecycle or ownership transition.
    Control(ControlError),
    /// Current evidence cannot produce a dispatchable assignment; the Task remains Ready.
    SchedulingDeferred(SchedulingDeferral),
    /// Input contract is invalid or requests an unsupported execution mechanism.
    InvalidContract(String),
    /// One exact accepted Task's runtime outcome violates its declared completion contract.
    RuntimeContractViolation {
        /// Logical Task to which all violation evidence is attributed.
        task_ref: TaskRef,
        /// Typed reason, independent of Control/infrastructure diagnostics.
        violation: domain::TaskRuntimeContractViolation,
    },
    /// A Mission identity was absent or reused.
    Mission(String),
}

impl Display for OrchestrationError {
    /// Formats a stable orchestration diagnostic.
    fn fmt(&self, formatter: &mut Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::AdmissionCapacityExceeded => {
                formatter.write_str("Controller Mission admission capacity reached")
            }
            Self::Control(error) => write!(formatter, "control rejected orchestration: {error}"),
            Self::SchedulingDeferred(SchedulingDeferral::WindowMissed) => {
                formatter.write_str("joint scheduling window missed")
            }
            Self::SchedulingDeferred(reason) => {
                write!(formatter, "joint scheduling deferred: {}", reason.as_str())
            }
            Self::InvalidContract(reason) | Self::Mission(reason) => formatter.write_str(reason),
            Self::RuntimeContractViolation {
                task_ref,
                violation,
            } => {
                write!(
                    formatter,
                    "Task {task_ref} runtime contract rejected: {violation:?}"
                )
            }
        }
    }
}

impl std::error::Error for OrchestrationError {}

impl From<ControlError> for OrchestrationError {
    /// Preserves Control diagnostics across the orchestration boundary.
    fn from(value: ControlError) -> Self {
        Self::Control(value)
    }
}

/// Copy-on-write Mission map whose cached checkpoint JSON resets automatically on any mutation.
#[derive(Debug, Default, Clone)]
struct CachedMissionExecutions {
    /// Shared accepted Mission map; mutated exclusively via DerefMut.
    inner: std::sync::Arc<BTreeMap<MissionId, MissionExecution>>,
    /// Exact serialized orchestration checkpoint JSON and its pre-escaped JSON string token.
    checkpoint_json:
        std::sync::Arc<std::sync::OnceLock<(String, Box<serde_json::value::RawValue>)>>,
}

impl CachedMissionExecutions {
    /// Creates an empty cached Mission map.
    fn new() -> Self {
        Self::default()
    }

    /// Populates or borrows `(plain_json, escaped_json_string_token)` for this immutable snapshot.
    fn cached_entry(
        &self,
        encode: impl FnOnce(&BTreeMap<MissionId, MissionExecution>) -> Result<String, OrchestrationError>,
    ) -> Result<&(String, Box<serde_json::value::RawValue>), OrchestrationError> {
        if let Some(cached) = self.checkpoint_json.get() {
            return Ok(cached);
        }
        let encoded = encode(&self.inner)?;
        let quoted = serde_json::to_string(&encoded).map_err(|error| {
            OrchestrationError::Mission(format!(
                "cannot escape orchestration checkpoint: {error}"
            ))
        })?;
        let escaped = serde_json::value::RawValue::from_string(quoted).map_err(|error| {
            OrchestrationError::Mission(format!(
                "cannot validate escaped orchestration checkpoint: {error}"
            ))
        })?;
        let _ = self.checkpoint_json.set((encoded, escaped));
        Ok(self
            .checkpoint_json
            .get()
            .expect("cached orchestration checkpoint initialized"))
    }
}

impl std::ops::Deref for CachedMissionExecutions {
    type Target = BTreeMap<MissionId, MissionExecution>;

    fn deref(&self) -> &Self::Target {
        &self.inner
    }
}

impl std::ops::DerefMut for CachedMissionExecutions {
    fn deref_mut(&mut self) -> &mut Self::Target {
        self.checkpoint_json = std::sync::Arc::new(std::sync::OnceLock::new());
        std::sync::Arc::make_mut(&mut self.inner)
    }
}

/// Deterministic Phase 1 Mission execution authority.
#[derive(Debug, Default, Clone)]
pub struct MissionOrchestrator {
    /// Startup-owned limits for prospective admission, independent of committed resources.
    admission_limits: MissionAdmissionLimits,
    /// Accepted Missions keyed independently from Task-local identity.
    executions: CachedMissionExecutions,
}

#[cfg(test)]
#[path = "mission/tests/mod.rs"]
mod tests;
