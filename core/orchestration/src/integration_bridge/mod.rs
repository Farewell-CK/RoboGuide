//! Composition bridge from formal Node Protocol facts into Runtime/Control/State semantics.

use control::ControlPlane;
use domain::{
    Capability, CapabilityContractRef, CapabilityKind, CorrelationId, EventPayload,
    ExecutionCommand, ExecutionCouplingMode, ExecutionValue, LeaseId, LocalRuntime,
    LocalSystemDescriptor, LocalSystemId, MemoryKind, MemoryProviderDescriptor, MemoryScopeLimit,
    MemoryVisibility, NodeContractVersion, NodeEvent, NodeHealth, NodeHeartbeat, NodeId, NodeLease,
    NodeStatus, Resource, ResourceId, ResourceKind, SensorDescriptor, SensorId,
    StateExportDescriptor, StateObjectClass, StateObjectRef, StateRecord, StateSemantic,
    StateSource, TimestampMs,
};
use integration::grpc::v0_4::node_message::Message as NodePayload;
use integration::grpc::v0_4::{CanonicalInvocation, ExecutionPhase, NodeRegistration, ScalarValue};
use integration::{GrpcNodeEvent, GrpcNodeRouter};
use ports::{
    EventSink, NodeLeasePolicy, SharedNodeStateReader, SharedNodeStateWriter, StateRecordReader,
    StateRecordWriter, TaskSatisfactionEvidenceReader, TaskSatisfactionEvidenceWriter,
};
use runtime::{
    ExecutionEvent, ExecutionStatus, PeerChannelReadinessEvidence, RuntimeExecutionCheckpoint,
    RuntimeExecutionManager, RuntimeRelationSnapshot, SharedSpatialEvidence,
};
use state::{InMemorySharedNodeState, InMemoryTaskSatisfactionState, StateRecordProjection};
use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::fmt::{Display, Formatter};

mod belief;
mod conversion;
mod dispatch;
mod execution_facts;
mod group_recovery;
mod ingestion;
mod liveness;
mod memory_preparation;
mod relation_view;
mod telemetry_persistence;
pub use telemetry_persistence::TelemetryPersistencePolicy;

use conversion::*;
pub use dispatch::{RecoveryDeploymentSupport, RecoverySupportDisposition};
pub use memory_preparation::MemoryDispatchPermit;

/// Schema marker for the complete Integration/Control/State controller checkpoint.
///
/// Version 23 fences independent original-goal authority and superseded Control Groups.
pub const CONTROLLER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v23";
/// Version 24 fences older writers while Runtime retains a peer readiness deadline.
const TIMED_PEER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v24";
/// Last inner wrapper without independent original Mission goal or retired-plan lineage authority.
const PRE_RUNTIME_REVISION_CONTROLLER_CHECKPOINT_SCHEMA: &str =
    "roboguide.controller-checkpoint/v22";
/// Last inner wrapper without accepted Memory prerequisite command identity.
const PRE_MEMORY_PREPARATION_CONTROLLER_CHECKPOINT_SCHEMA: &str =
    "roboguide.controller-checkpoint/v21";
/// Last inner authority checkpoint without exact Control-owned Group membership versions.
const PRE_MEMORY_AUTHORITY_CONTROLLER_CHECKPOINT_SCHEMA: &str =
    "roboguide.controller-checkpoint/v20";

/// Previous checkpoint has no persisted Task satisfaction evidence projection.
const PRE_SATISFACTION_CONTROLLER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v19";

/// Previous checkpoint retains Group recovery but has no original terminal receive-time authority.
const PRE_TIMING_CONTROLLER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v18";

/// Pre-Group recovery checkpoints have isolated Role declarations but no Group permission.
const PRE_GROUP_RECOVERY_CONTROLLER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v17";

/// Pre-declaration attempts restore without independent-stop or repetition support.
const PRE_RECOVERY_CONTROLLER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v16";

/// Historical registry watermark checkpoint accepted without renewal of evidence.
const PREVIOUS_CONTROLLER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v15";
/// Historical checkpoint with no registry watermark or operation progress.
const LEGACY_CONTROLLER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v14";

/// Remote execution lifecycle observed by Runtime before Control terminal handling.
#[derive(Debug, Clone, Copy, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub enum RemoteExecutionStatus {
    /// Node accepted the command.
    Accepted,
    /// Node reports active execution.
    Running,
    /// Node completed the command.
    Completed,
    /// Node failed the command.
    Failed,
    /// Node cancelled the command.
    Cancelled,
    /// Node could not identify the command.
    Unknown,
}

/// Terminal local-execution result derived from Role facts without mutating Control.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ObservedTaskExecutionResult {
    /// Every currently bound Role reached a successful terminal execution state.
    ExecutionCompleted,
    /// At least one currently bound role failed, cancelled, or became unknown.
    Failed,
}

/// One terminal local-execution outcome for Mission orchestration to consume explicitly.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ObservedTaskExecutionOutcome {
    /// Earliest original first terminal receive time across current Roles.
    earliest_completion_received_at: Option<TimestampMs>,
    /// Latest original first terminal receive time across current Roles, or unavailable legacy evidence.
    completion_received_at: Option<TimestampMs>,
    /// Mission-level Group containing the TaskExecution.
    group_id: domain::ExecutionGroupId,
    /// Mission-scoped Task represented by the execution result.
    task_ref: domain::TaskRef,
    /// Runtime-derived terminal Role execution result.
    result: ObservedTaskExecutionResult,
}

/// Read-only Group-scoped view assembled from existing State evidence.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GroupSharedViewSnapshot {
    /// Mission-level Group that owns the view.
    group_id: domain::ExecutionGroupId,
    /// Coordination Context selecting the exposed member fields.
    context_id: domain::CoordinationContextId,
    /// Optional common map/frame interpretation.
    spatial_reference: Option<domain::SharedSpatialReference>,
    /// One result per logical Task/Role and declared field/schema binding.
    entries: Vec<GroupSharedViewEntry>,
}

/// Freshness classification for one Group view binding.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum GroupViewFreshness {
    /// Current State evidence remains inside its receive-relative validity window.
    Fresh,
    /// State evidence exists but its validity window has elapsed.
    Stale,
    /// No matching State evidence exists for the currently bound member.
    Unknown,
}

/// Strong localization status of one member against the Context's shared map/frame.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum GroupSpatialVerification {
    /// Current-attempt evidence proves the declared map revision and frame.
    Verified,
    /// No current-attempt strong localization evidence is available.
    Unknown,
    /// Current-attempt evidence names a different map revision or frame.
    Mismatched,
}

/// Read-only evidence for one logical Group member field.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GroupSharedViewEntry {
    /// Mission-scoped Task containing the logical member.
    task_ref: domain::TaskRef,
    /// Task-local Role occupying the logical member slot.
    role_id: domain::RoleId,
    /// Current bound Node supplying evidence.
    node_id: NodeId,
    /// Typed semantic field.
    field: domain::GroupViewField,
    /// Exact State payload schema selected by the Context, absent for Runtime execution status.
    payload_schema: Option<String>,
    /// Exact registered State export selected by the Context, absent for Runtime execution status.
    state_export_id: Option<String>,
    /// Latest independently attributed State evidence, when present.
    record: Option<StateRecord>,
    /// Current Runtime-owned execution status for an Execution field.
    execution_status: Option<RemoteExecutionStatus>,
    /// Receive-time freshness result, or Unknown when no record exists.
    freshness: Option<GroupViewFreshness>,
    /// Current-attempt strong localization evidence for the member, when available.
    spatial_evidence: Option<SharedSpatialEvidence>,
    /// Comparison with the Context's declared map/frame, when one is declared.
    spatial_verification: Option<GroupSpatialVerification>,
}

impl GroupSharedViewEntry {
    /// Returns the logical Task member.
    pub const fn task_ref(&self) -> &domain::TaskRef {
        &self.task_ref
    }

    /// Returns the logical Role member.
    pub const fn role_id(&self) -> &domain::RoleId {
        &self.role_id
    }

    /// Returns the current physical placement as evidence, not relation identity.
    pub const fn node_id(&self) -> &NodeId {
        &self.node_id
    }

    /// Returns the typed semantic field.
    pub const fn field(&self) -> domain::GroupViewField {
        self.field
    }

    /// Returns the selected State payload schema.
    pub fn payload_schema(&self) -> Option<&str> {
        self.payload_schema.as_deref()
    }

    /// Returns the exact node-wide State export identity.
    pub fn state_export_id(&self) -> Option<&str> {
        self.state_export_id.as_deref()
    }

    /// Returns the latest attributed State record when one exists.
    pub const fn record(&self) -> Option<&StateRecord> {
        self.record.as_ref()
    }

    /// Returns current Runtime status for an Execution field, when an attempt exists.
    pub const fn execution_status(&self) -> Option<RemoteExecutionStatus> {
        self.execution_status
    }

    /// Returns receive-time freshness when the Context requested it, including Unknown.
    pub const fn freshness(&self) -> Option<GroupViewFreshness> {
        self.freshness
    }

    /// Returns strong localization evidence tied to the current physical attempt.
    pub const fn spatial_evidence(&self) -> Option<&SharedSpatialEvidence> {
        self.spatial_evidence.as_ref()
    }

    /// Returns whether current evidence proves the declared shared spatial reference.
    pub const fn spatial_verification(&self) -> Option<GroupSpatialVerification> {
        self.spatial_verification
    }
}

impl GroupSharedViewSnapshot {
    /// Returns the owning Group.
    pub const fn group_id(&self) -> &domain::ExecutionGroupId {
        &self.group_id
    }

    /// Returns the declaring Context.
    pub const fn context_id(&self) -> &domain::CoordinationContextId {
        &self.context_id
    }

    /// Returns the optional shared spatial interpretation.
    pub const fn spatial_reference(&self) -> Option<&domain::SharedSpatialReference> {
        self.spatial_reference.as_ref()
    }

    /// Returns one deterministic result per member and declared binding.
    pub fn entries(&self) -> &[GroupSharedViewEntry] {
        &self.entries
    }
}

impl ObservedTaskExecutionOutcome {
    /// Reads the earliest current Role completion receipt for acceptance-anchor validation.
    pub const fn earliest_completion_received_at(&self) -> Option<TimestampMs> {
        self.earliest_completion_received_at
    }
    /// Returns current-attempt aggregate completion receipt time without using processing time.
    pub const fn completion_received_at(&self) -> Option<TimestampMs> {
        self.completion_received_at
    }
    /// Returns the Mission-level Group containing this Task.
    pub const fn group_id(&self) -> &domain::ExecutionGroupId {
        &self.group_id
    }

    /// Returns the Mission-scoped Task represented by this execution result.
    pub const fn task_ref(&self) -> &domain::TaskRef {
        &self.task_ref
    }

    /// Returns the terminal Role execution result observed by Runtime.
    pub const fn result(&self) -> ObservedTaskExecutionResult {
        self.result
    }
}

/// Live composition state consuming Integration events and routing Runtime commands.
#[derive(Clone)]
pub struct IntegrationRuntimeBridge<E: Clone> {
    /// Optional observation-only sink, absent from all authority checkpoints.
    diagnostics: ports::DiagnosticHandle,
    /// Existing Control authority for node leases and registration.
    control: CachedControl,
    /// Shared Node State updated by remote facts.
    state: InMemorySharedNodeState,
    /// Source-aware State records kept separate from typed authority projections.
    state_records: StateRecordProjection,
    /// Startup policy for explicitly named periodic telemetry schemas.
    telemetry_persistence: std::sync::Arc<TelemetryPersistencePolicy>,
    /// Most recent durable records for keys whose live projection advanced without an event.
    deferred_state: BTreeMap<domain::StateRecordKey, std::sync::Arc<StateRecord>>,
    /// Independently attributed Task satisfaction evidence projected by the State plane.
    task_satisfaction: InMemoryTaskSatisfactionState,
    /// Existing domain event sink used by Runtime/Control.
    events: E,
    /// Current formal gRPC Node routes.
    router: GrpcNodeRouter,
    /// Shared heartbeat and Control Node lease policy selected by the application.
    node_lease_policy: NodeLeasePolicy,
    /// Standalone admission policy for new channels only.
    peer_ready_timeout_ms: Option<u64>,
    /// Runtime-owned live execution registry and sole execution checkpoint authority.
    runtime: CachedRuntime,
    /// Canonical Runtime transitions awaiting application/orchestration consumption.
    runtime_events: VecDeque<ExecutionEvent>,
    /// Whether restored Unknown attempts still need one application-visible recovery transition.
    restored_recovery_pending: bool,
}

/// Returns the JSON-escaped inner characters of `raw` without surrounding quotes.
fn escape_json_inner(raw: &str) -> Result<String, IntegrationRuntimeError> {
    let quoted = serde_json::to_string(raw)
        .map_err(|error| IntegrationRuntimeError::Checkpoint(error.to_string()))?;
    let inner = quoted
        .strip_prefix('"')
        .and_then(|value| value.strip_suffix('"'))
        .ok_or_else(|| {
            IntegrationRuntimeError::Checkpoint("escaped JSON string missing quotes".into())
        })?;
    Ok(inner.to_string())
}

/// Copy-on-write Control authority whose durable checkpoint cache survives lease/session-only updates.
#[derive(Debug, Clone)]
struct CachedControl {
    /// Shared Control authority; durable-state mutations invalidate via DerefMut.
    inner: std::sync::Arc<ControlPlane>,
    /// Exact serialized ControlCheckpoint JSON and its pre-escaped inner representation.
    checkpoint_cache:
        std::sync::Arc<std::sync::OnceLock<(Box<serde_json::value::RawValue>, String)>>,
}

impl CachedControl {
    /// Wraps one ControlPlane with an empty lazy checkpoint cache.
    fn new(control: ControlPlane) -> Self {
        Self {
            inner: std::sync::Arc::new(control),
            checkpoint_cache: std::sync::Arc::new(std::sync::OnceLock::new()),
        }
    }

    /// Populates or borrows `(raw_json, escaped_inner)` for `ControlPlane::checkpoint()`.
    fn cached_entry(
        &self,
    ) -> Result<&(Box<serde_json::value::RawValue>, String), IntegrationRuntimeError> {
        if let Some(cached) = self.checkpoint_cache.get() {
            return Ok(cached);
        }
        let encoded = serde_json::to_string(&self.inner.checkpoint())
            .map_err(|error| IntegrationRuntimeError::Checkpoint(error.to_string()))?;
        let escaped = escape_json_inner(&encoded)?;
        let raw = serde_json::value::RawValue::from_string(encoded)
            .map_err(|error| IntegrationRuntimeError::Checkpoint(error.to_string()))?;
        let _ = self.checkpoint_cache.set((raw, escaped));
        Ok(self
            .checkpoint_cache
            .get()
            .expect("cached control checkpoint initialized"))
    }

    /// Borrows exact pre-serialized ControlCheckpoint JSON.
    fn checkpoint_raw(&self) -> Result<&serde_json::value::RawValue, IntegrationRuntimeError> {
        Ok(self.cached_entry()?.0.as_ref())
    }

    /// Borrows pre-escaped inner JSON bytes of ControlCheckpoint.
    fn checkpoint_escaped_inner(&self) -> Result<&str, IntegrationRuntimeError> {
        Ok(self.cached_entry()?.1.as_str())
    }

    /// Lease/session-only helper: skips cloning on no-op and does not alter `ControlCheckpoint`.
    fn accept_session_liveness<
        S: ports::SharedNodeStateReader + ports::SharedNodeStateWriter,
        E: EventSink,
    >(
        &mut self,
        state: &mut S,
        evidence: &domain::NodeSessionLivenessEvidence,
        decision_at: TimestampMs,
        correlation_id: &CorrelationId,
        events: &mut E,
    ) -> Result<bool, control::ControlError> {
        if !self.inner.session_liveness_pending(evidence) {
            return Ok(false);
        }
        std::sync::Arc::make_mut(&mut self.inner).accept_session_liveness(
            state,
            evidence,
            decision_at,
            correlation_id,
            events,
        )
    }

    /// Lease/session-only helper: skips cloning on no-op and does not alter `ControlCheckpoint`.
    fn accept_session_reported_health<
        S: ports::SharedNodeStateReader + ports::SharedNodeStateWriter,
        E: EventSink,
    >(
        &mut self,
        state: &mut S,
        evidence: &domain::NodeSessionLivenessEvidence,
        decision_at: TimestampMs,
        correlation_id: &CorrelationId,
        events: &mut E,
    ) -> Result<bool, control::ControlError> {
        if !self.inner.session_health_pending(evidence) {
            return Ok(false);
        }
        std::sync::Arc::make_mut(&mut self.inner).accept_session_reported_health(
            state,
            evidence,
            decision_at,
            correlation_id,
            events,
        )
    }

    /// Lease/session-only helper: does not alter any field serialized in `ControlCheckpoint`.
    #[allow(clippy::too_many_arguments)]
    fn accept_received_heartbeat<
        S: ports::SharedNodeStateReader + ports::SharedNodeStateWriter,
        E: EventSink,
    >(
        &mut self,
        state: &mut S,
        heartbeat: domain::NodeHeartbeat,
        wire_sequence: u64,
        received_at: TimestampMs,
        decision_at: TimestampMs,
        lease_duration_ms: u64,
        correlation_id: &CorrelationId,
        events: &mut E,
    ) -> Result<(), control::ControlError> {
        std::sync::Arc::make_mut(&mut self.inner).accept_received_heartbeat(
            state,
            heartbeat,
            wire_sequence,
            received_at,
            decision_at,
            lease_duration_ms,
            correlation_id,
            events,
        )
    }

    /// Lease/session-only helper: skips cloning when no reachable lease is expired and preserves `ControlCheckpoint`.
    fn expire_leases<
        S: ports::SharedNodeStateReader + ports::SharedNodeStateWriter,
        E: EventSink,
    >(
        &mut self,
        state: &mut S,
        now: TimestampMs,
        correlation_id: &CorrelationId,
        events: &mut E,
    ) -> Result<Vec<NodeId>, control::ControlError> {
        if !self.inner.has_expired_leases(state, now) {
            return Ok(Vec::new());
        }
        std::sync::Arc::make_mut(&mut self.inner).expire_leases(state, now, correlation_id, events)
    }
}

impl std::ops::Deref for CachedControl {
    type Target = ControlPlane;

    fn deref(&self) -> &Self::Target {
        &self.inner
    }
}

impl std::ops::DerefMut for CachedControl {
    fn deref_mut(&mut self) -> &mut Self::Target {
        self.checkpoint_cache = std::sync::Arc::new(std::sync::OnceLock::new());
        std::sync::Arc::make_mut(&mut self.inner)
    }
}

/// Runtime bytes and the minimum reader version inferred from that exact typed snapshot.
#[derive(Debug)]
struct RuntimeCheckpointEntry {
    /// Original object embedded in the owned Integration checkpoint.
    raw: Box<serde_json::value::RawValue>,
    /// Escaped bytes embedded in the server wrapper.
    escaped: String,
    /// Inner schema required to preserve all Runtime deadlines.
    schema: &'static str,
}

/// Copy-on-write Runtime projection whose cached checkpoint JSON resets on any mutation.
#[derive(Debug, Clone)]
struct CachedRuntime {
    /// Shared live Runtime authority; mutated exclusively via DerefMut.
    inner: std::sync::Arc<RuntimeExecutionManager>,
    /// Exact serialized RuntimeExecutionCheckpoint JSON and its pre-escaped inner representation.
    checkpoint_cache: std::sync::Arc<std::sync::OnceLock<RuntimeCheckpointEntry>>,
}

impl CachedRuntime {
    /// Wraps one RuntimeExecutionManager with an empty lazy checkpoint cache.
    fn new(runtime: RuntimeExecutionManager) -> Self {
        Self {
            inner: std::sync::Arc::new(runtime),
            checkpoint_cache: std::sync::Arc::new(std::sync::OnceLock::new()),
        }
    }

    /// Computes both encodings and their schema once per Runtime mutation.
    fn cached_entry(&self) -> Result<&RuntimeCheckpointEntry, IntegrationRuntimeError> {
        if let Some(cached) = self.checkpoint_cache.get() {
            return Ok(cached);
        }
        let checkpoint = self.inner.checkpoint();
        let schema = if checkpoint.has_peer_ready_deadlines() {
            TIMED_PEER_CHECKPOINT_SCHEMA
        } else {
            CONTROLLER_CHECKPOINT_SCHEMA
        };
        let encoded = serde_json::to_string(&checkpoint)
            .map_err(|error| IntegrationRuntimeError::Checkpoint(error.to_string()))?;
        let escaped = escape_json_inner(&encoded)?;
        let raw = serde_json::value::RawValue::from_string(encoded)
            .map_err(|error| IntegrationRuntimeError::Checkpoint(error.to_string()))?;
        let _ = self.checkpoint_cache.set(RuntimeCheckpointEntry {
            raw,
            escaped,
            schema,
        });
        Ok(self
            .checkpoint_cache
            .get()
            .expect("cached runtime checkpoint initialized"))
    }

    /// Returns borrowed pre-serialized Runtime checkpoint JSON for byte-identical embedding.
    fn checkpoint_raw(&self) -> Result<&serde_json::value::RawValue, IntegrationRuntimeError> {
        Ok(self.cached_entry()?.raw.as_ref())
    }

    /// Borrows pre-escaped inner JSON bytes of RuntimeExecutionCheckpoint.
    fn checkpoint_escaped_inner(&self) -> Result<&str, IntegrationRuntimeError> {
        Ok(self.cached_entry()?.escaped.as_str())
    }
}

impl std::ops::Deref for CachedRuntime {
    type Target = RuntimeExecutionManager;

    fn deref(&self) -> &Self::Target {
        &self.inner
    }
}

impl std::ops::DerefMut for CachedRuntime {
    fn deref_mut(&mut self) -> &mut Self::Target {
        self.checkpoint_cache = std::sync::Arc::new(std::sync::OnceLock::new());
        std::sync::Arc::make_mut(&mut self.inner)
    }
}

/// Borrowed write view of `ControllerCheckpoint` with exact field order and zero-copy Control/Runtime JSON.
#[derive(serde::Serialize)]
struct ControllerCheckpointView<'a, Record = StateRecord> {
    /// Exact schema marker validated before any state is restored.
    schema: &'a str,
    /// Control-owned commitments, bindings, and Group lifecycle.
    control: &'a serde_json::value::RawValue,
    /// Shared reported node facts; health receive times persist while liveness is rebased on restore.
    nodes: Vec<domain::NodeStateSnapshot>,
    /// Independently attributed State channels, preserving their original receive times.
    state_records: Vec<Record>,
    /// Independently attributed Task satisfaction evidence, preserving source and receive times.
    task_satisfaction: Vec<domain::TaskSatisfactionEvidence>,
    /// Runtime-owned live execution contexts and continuity state.
    runtime: &'a serde_json::value::RawValue,
}

/// Dynamic middle fields of `ControllerCheckpoint` serialized between cached `control` and `runtime`.
#[derive(serde::Serialize)]
struct ControllerCheckpointDynamicFields<Record = StateRecord> {
    /// Shared reported node facts.
    nodes: Vec<domain::NodeStateSnapshot>,
    /// Independently attributed State channels.
    state_records: Vec<Record>,
    /// Independently attributed Task satisfaction evidence.
    task_satisfaction: Vec<domain::TaskSatisfactionEvidence>,
}

/// Complete durable projection required to reconstruct the controller process.
#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
#[serde(bound(deserialize = "Record: serde::Deserialize<'de>"))]
struct ControllerCheckpoint<Record = StateRecord> {
    /// Exact schema marker validated before any state is restored.
    schema: String,
    /// Control-owned commitments, bindings, and Group lifecycle.
    control: control::ControlCheckpoint,
    /// Shared reported node facts; health receive times persist while liveness is rebased on restore.
    nodes: Vec<domain::NodeStateSnapshot>,
    /// Independently attributed State channels, preserving their original receive times.
    #[serde(default)]
    state_records: Vec<Record>,
    /// Independently attributed Task satisfaction evidence, preserving source and receive times.
    #[serde(default)]
    task_satisfaction: Vec<domain::TaskSatisfactionEvidence>,
    /// Runtime-owned live execution contexts and continuity state.
    runtime: RuntimeExecutionCheckpoint,
}

/// Validated execution fact context received from one current Node session.
struct ReceivedExecutionFact<'a> {
    /// Reporting node identity.
    node_id: &'a str,
    /// Stable cross-session execution identity.
    execution_id: &'a str,
    /// Execution-local monotonic sequence.
    sequence: u64,
    /// Wire execution phase.
    phase: i32,
    /// Local diagnostic detail.
    reason: &'a str,
}

#[cfg(test)]
#[path = "tests/mod.rs"]
mod tests;

/// Runtime bridge failure.
#[derive(Debug)]
pub enum IntegrationRuntimeError {
    /// Core Control rejected a fact.
    Control(control::ControlError),
    /// Shared State rejected a fact.
    State(ports::SharedStateError),
    /// Source-aware State rejected an ordering or conflict invariant.
    StateRecord(ports::StateRecordError),
    /// Task satisfaction evidence rejected an ordering or conflict invariant.
    TaskSatisfactionState(ports::TaskSatisfactionStateError),
    /// Domain conversion failed.
    Domain(domain::DomainError),
    /// gRPC router rejected a command.
    Route(tonic::Status),
    /// Protocol conversion failed.
    Protocol(String),
    /// One Node-authored execution fact was conclusively rejected for its exact attempt.
    ///
    /// This is distinct from a Controller/runtime invariant failure: the application may fence
    /// the offending session without treating the whole fact driver as unhealthy.
    FactRejected(String),
    /// The committed Task is waiting for its declared Runtime coordination evidence.
    CoordinationNotReady,
    /// Stable execution id was reused for another command.
    ExecutionConflict(String),
    /// Durable controller checkpoint was malformed or incompatible.
    Checkpoint(String),
}
impl Display for IntegrationRuntimeError {
    /// Formats bridge failures.
    fn fmt(&self, f: &mut Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Control(error) => error.fmt(f),
            Self::State(error) => error.fmt(f),
            Self::StateRecord(error) => error.fmt(f),
            Self::TaskSatisfactionState(error) => error.fmt(f),
            Self::Domain(error) => error.fmt(f),
            Self::Route(error) => error.fmt(f),
            Self::Protocol(reason) => f.write_str(reason),
            Self::FactRejected(reason) => f.write_str(reason),
            Self::CoordinationNotReady => {
                f.write_str("TaskExecution coordination mechanisms are not ready")
            }
            Self::ExecutionConflict(id) => {
                write!(f, "execution {id} was reused with another command")
            }
            Self::Checkpoint(reason) => write!(f, "controller checkpoint failure: {reason}"),
        }
    }
}
impl std::error::Error for IntegrationRuntimeError {}
impl From<control::ControlError> for IntegrationRuntimeError {
    fn from(value: control::ControlError) -> Self {
        Self::Control(value)
    }
}
impl From<ports::SharedStateError> for IntegrationRuntimeError {
    fn from(value: ports::SharedStateError) -> Self {
        Self::State(value)
    }
}
impl From<ports::StateRecordError> for IntegrationRuntimeError {
    /// Preserves source-aware State projection failures at the composition boundary.
    fn from(value: ports::StateRecordError) -> Self {
        Self::StateRecord(value)
    }
}
impl From<ports::TaskSatisfactionStateError> for IntegrationRuntimeError {
    /// Preserves Task satisfaction State projection failures at the composition boundary.
    fn from(value: ports::TaskSatisfactionStateError) -> Self {
        Self::TaskSatisfactionState(value)
    }
}
impl From<domain::DomainError> for IntegrationRuntimeError {
    fn from(value: domain::DomainError) -> Self {
        Self::Domain(value)
    }
}
impl From<tonic::Status> for IntegrationRuntimeError {
    fn from(value: tonic::Status) -> Self {
        Self::Route(value)
    }
}
