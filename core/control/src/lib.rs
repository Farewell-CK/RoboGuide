#![deny(clippy::missing_docs_in_private_items)]
#![deny(missing_docs)]
#![forbid(unsafe_code)]

//! Control Plane facade and composition root.

mod allocation;
mod belief;
mod calendar;
mod capacity_calendar;
mod coordination;
mod decision_policy;
mod deployment_publication;
mod federation;
mod group;
mod initial_preferences;
mod matching;
mod memory_authority;
mod memory_handoff;
mod mission_goal;
mod node;
mod node_identity;
mod node_session;
mod proposal;
mod quota;
mod reconciliation;
mod registry_provenance;
mod resource_allocations;
mod resource_topology;
mod scheduler;
mod scheduling_cost;
mod tenant;
mod verifier_registry;

pub use allocation::AllocationProjectionError;
pub use calendar::{ScheduledTaskReservation, SchedulingReservationPhase};
pub use coordination::CommittedPlan;
pub use federation::{FederationSession, FederationSessionState};
pub use group::{CommittedGroupContinuation, GroupContinuationProposal};
pub use group::{ContextBinding, ExecutionGroup, GroupLifecycle, RoleRequirementView};
pub use initial_preferences::{InitialCandidatePreferences, MAX_INITIAL_PREFERENCE_AGE_MS};
pub use matching::RoleCandidateDiagnostics;
pub use matching::{CandidateSet, RoleCandidates};
pub use node::CandidateExclusionReason;
pub use proposal::AssignmentProposal;
pub use quota::{QuotaClaim, QuotaError, QuotaLedger, QuotaLimit, QuotaUsage};
pub use reconciliation::{
    ActorTakeoverAuthorization, CommittedRecoveryAssignment, ReconciliationAssessment,
    RecoveryAssignmentProposal, RecoveryCandidateSet, RecoveryOutcome, RoleRecoveryNeed,
};
pub use scheduler::{
    BoundedJointScheduler, RecoverySchedulingDecision, RecoverySchedulingOutcome,
    RoleSchedulingSelection, SchedulerError, SchedulingOccupancy, SchedulingRoleConstraint,
    SchedulingSnapshot, TaskSchedulingContext, TaskSchedulingDecision, TaskSchedulingOutcome,
};
pub use tenant::{MissionTenantMigration, MissionTenantMigrationReceipt};

use coordination::Reservation;
use domain::{
    ActorBinding, ActorId, CoordinationContextId, ExecutionGroupId, LeaseId, MissionId, NodeId,
    NodeLease, PhysicalEntityId, ResourceId, ResourceKind, RoleId, TaskRef, TimestampMs,
};
use ports::SharedStateError;
use registry_provenance::RegistryProvenance;
use std::collections::{BTreeMap, BTreeSet};
use std::fmt::{Display, Formatter};

/// Default maximum age for a node status used by Control eligibility policy.
pub const DEFAULT_NODE_STATUS_TTL_MS: u64 = 5_000;

/// Default lease duration assigned by convenience registration.
pub const DEFAULT_NODE_LEASE_TTL_MS: u64 = ports::DEFAULT_NODE_LEASE_DURATION_MS;

/// Versioned durable representation of Control-owned commitments and Group state.
///
/// Process-local leases are deliberately absent because their monotonic timestamps cannot remain
/// authoritative after a process restart.
#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
pub struct ControlCheckpoint {
    /// Explicit original deployment geometry/calendar authority; absent for older interpretations.
    #[serde(default)]
    resource_topology_registry: Option<domain::ResourceTopologyRegistry>,
    /// Complete immutable accepted resource topology generations.
    #[serde(default)]
    resource_topology_history: BTreeMap<u64, domain::ResourceTopologyRegistry>,
    /// Current data-plane certificates; independent content scope is checked separately.
    #[serde(default)]
    artifact_authorization_registry: Option<domain::ArtifactAuthorizationRegistry>,
    /// Immutable original Artifact certificate policy revisions.
    #[serde(default)]
    artifact_authorization_history: BTreeMap<u64, domain::ArtifactAuthorizationRegistry>,
    /// Current complete tenant/category logical quota policy.
    #[serde(default)]
    resource_quota_registry: Option<domain::ResourceQuotaRegistry>,
    /// Immutable quota policy revisions used by original operator receipts.
    #[serde(default)]
    resource_quota_history: BTreeMap<u64, domain::ResourceQuotaRegistry>,
    /// Explicit content authority, retained independently of catalog discovery and placement.
    #[serde(default)]
    memory_authorization_registry: Option<domain::MemoryAuthorizationRegistry>,
    /// Complete immutable interpretations used by original Memory command receipts.
    #[serde(default)]
    memory_authorization_history: BTreeMap<u64, domain::MemoryAuthorizationRegistry>,
    /// Authorized source contracts, retained interpretation revisions and original evidence receipts.
    #[serde(default)]
    semantic_verifier_registry: Option<domain::SemanticVerifierRegistry>,
    /// Source-attributed scalar/Gaussian derivation contracts.
    #[serde(default)]
    belief_policy_registry: Option<domain::BeliefPolicyRegistry>,
    /// Immutable original Belief source/algorithm interpretations.
    #[serde(default)]
    belief_policy_history: BTreeMap<u64, domain::BeliefPolicyRegistry>,
    /// Immutable original source-administration receipts; retries cannot reapply an update.
    #[serde(default)]
    registry_command_receipts: BTreeMap<String, domain::RegistryCommandReceipt>,
    /// Original online deployment publication digests; never current physical routing.
    #[serde(default)]
    deployment_publication_history: BTreeMap<String, BTreeMap<u64, String>>,
    /// Complete immutable source interpretation history.
    #[serde(default)]
    semantic_verifier_history: BTreeMap<u64, domain::SemanticVerifierRegistry>,
    /// Source-qualified immutable evidence identities and consumer dispositions.
    #[serde(default)]
    semantic_verifier_receipts: BTreeMap<String, domain::SemanticVerifierReceipt>,
    /// Accepted Task source bindings; policy reload cannot silently replace semantic authority.
    #[serde(default)]
    mission_verifier_sources: BTreeMap<String, domain::SemanticVerifierSource>,
    /// Frozen original independent Mission-goal contracts; candidates cannot redefine these sources.
    #[serde(default)]
    mission_goal_contracts: BTreeMap<MissionId, domain::MissionGoalContract>,
    /// Complete immutable independently attributed Mission-goal measurement receipts.
    #[serde(default)]
    mission_goal_receipts: BTreeMap<String, domain::MissionGoalReceipt>,
    /// Original continuous-verification grace fences for exact attempt sets.
    #[serde(default)]
    semantic_verifier_watches: BTreeMap<String, domain::SemanticVerifierWatch>,
    /// Explicit State consumer authority and immutable retained deployment revisions.
    #[serde(default)]
    decision_policy_registry: Option<domain::DecisionPolicyRegistry>,
    /// Full original policy interpretation history, independent of current State records.
    #[serde(default)]
    decision_policy_history: BTreeMap<u64, domain::DecisionPolicyRegistry>,
    /// Explicit source-bound migration receipts; normal admission never reassigns legacy owners.
    #[serde(default)]
    tenant_migrations: BTreeMap<String, tenant::MissionTenantMigrationReceipt>,
    /// Durable revision/attribution watermark for operator HTTP authorization.
    #[serde(default)]
    operator_authorization: Option<domain::OperatorAuthorization>,
    /// Immutable accepted Mission tenant ownership, independent of model output.
    #[serde(default)]
    mission_tenants: BTreeMap<MissionId, String>,
    /// Optional deployment identity authority; absent for explicit legacy loopback/static profiles.
    #[serde(default)]
    node_identity_registry: Option<domain::NodeIdentityRegistry>,
    /// Latest admitted deployment provenance, containing no usable routing topology.
    #[serde(default)]
    registry_provenance: Option<RegistryProvenance>,
    /// Unique resource commitments keyed by resource identity.
    reservations: BTreeMap<ResourceId, Reservation>,
    /// Explicit original quantitative allocations; v56 writers always retain the complete ledger.
    #[serde(default)]
    capacity_ledger: resource_allocations::CapacityLedger,
    /// Future Ready-Task reservations owned by the Control calendar.
    #[serde(default)]
    scheduled_tasks: Vec<ScheduledTaskReservation>,
    /// Monotonic version invalidating stale Scheduler snapshots.
    #[serde(default)]
    calendar_version: u64,
    /// Mission-scoped actor bindings represented as values to avoid composite JSON map keys.
    actor_bindings: Vec<ActorBinding>,
    /// Deployment-owned actor placement constraints represented as values for stable JSON.
    #[serde(default)]
    actor_node_constraints: Vec<ActorNodeConstraint>,
    /// Mission-scoped deployment candidate restrictions installed before first matching.
    #[serde(default)]
    actor_candidate_restrictions: Vec<ActorCandidateRestriction>,
    /// Mission binding semantics keyed by mission identity.
    #[serde(default)]
    mission_binding_semantics: Vec<(domain::MissionId, domain::MissionBindingSemantics)>,
    /// Execution Groups represented as values to avoid relying on map-key codecs.
    groups: Vec<ExecutionGroup>,
    /// Committed replacement assignments awaiting Rebind or Abort.
    pending_recovery_commitments: Vec<CommittedRecoveryAssignment>,
    /// Maximum receive-time age accepted by Control eligibility policy.
    max_status_age_ms: u64,
    /// Explicit logical quota limits/claims; this never replaces physical reservation authority.
    #[serde(default)]
    quota_ledger: QuotaLedger,
    /// Exact legacy reservations without quota claims, retained until their original release.
    #[serde(default)]
    quota_unaccounted_resources: Option<Vec<ResourceId>>,
    /// Cross-domain prepare/commit sessions; only committed sessions can be dispatch-ready.
    #[serde(default)]
    federation_sessions: BTreeMap<String, FederationSession>,
}

/// Control-owned deployment constraint that narrows a logical actor to one physical node.
///
/// This is deliberately distinct from [`ActorBinding`]: a placement constraint is supplied by
/// deployment or an experiment before matching, while a binding becomes authoritative only after
/// a proposal is committed and the Group is successfully bound. The constraint does not reserve
/// resources and does not select a node by itself; matching still checks current State eligibility.
#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct ActorNodeConstraint {
    /// Mission namespace for the placement policy.
    mission_id: MissionId,
    /// Logical actor whose candidate set is constrained.
    actor_id: ActorId,
    /// Physical node allowed for the actor when it is first matched.
    node_id: NodeId,
}

impl ActorNodeConstraint {
    /// Creates one mission-scoped actor placement constraint.
    pub const fn new(mission_id: MissionId, actor_id: ActorId, node_id: NodeId) -> Self {
        Self {
            mission_id,
            actor_id,
            node_id,
        }
    }

    /// Returns the mission namespace.
    pub const fn mission_id(&self) -> &MissionId {
        &self.mission_id
    }

    /// Returns the constrained logical actor.
    pub const fn actor_id(&self) -> &ActorId {
        &self.actor_id
    }

    /// Returns the only node permitted by this policy.
    pub const fn node_id(&self) -> &NodeId {
        &self.node_id
    }
}

/// Deployment evidence that narrows one logical Actor's eligible Node set.
///
/// This is a candidate filter, never a binding, reservation, or physical task
/// interpretation. Control still checks current registration, operation support,
/// health, resources, and commitment authority on every decision.
#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct ActorCandidateRestriction {
    /// Mission namespace for the immutable accepted-plan decision.
    mission_id: MissionId,
    /// Logical Actor constrained by the deployment evidence.
    actor_id: ActorId,
    /// Nodes permitted by the fixed deployment observation.
    allowed_nodes: BTreeSet<NodeId>,
    /// Digest of the deployment observation used for this decision.
    evidence_digest: String,
}

impl ActorCandidateRestriction {
    /// Returns the Mission owning this restriction.
    pub const fn mission_id(&self) -> &MissionId {
        &self.mission_id
    }

    /// Returns the logical Actor whose candidates are narrowed.
    pub const fn actor_id(&self) -> &ActorId {
        &self.actor_id
    }

    /// Returns the permitted current Node identities without selecting one.
    pub const fn allowed_nodes(&self) -> &BTreeSet<NodeId> {
        &self.allowed_nodes
    }

    /// Returns the exact source evidence digest.
    pub fn evidence_digest(&self) -> &str {
        &self.evidence_digest
    }
}

/// Accept only canonical lowercase SHA-256 source identities for durable restrictions.
fn valid_evidence_digest(value: &str) -> bool {
    value.len() == 71
        && value.starts_with("sha256:")
        && value[7..]
            .bytes()
            .all(|byte| byte.is_ascii_hexdigit() && !byte.is_ascii_uppercase())
}

/// Evaluates freshness using RoboGuide-local receive and decision times.
pub(crate) fn is_fresh_at(received_at: TimestampMs, now: TimestampMs, max_age_ms: u64) -> bool {
    now.as_millis().saturating_sub(received_at.as_millis()) <= max_age_ms
}

/// Errors raised by Control matching, scheduling, coordination, and Group logic.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ControlError {
    /// A referenced node was not registered.
    UnknownNode(NodeId),
    /// A referenced Group was not found.
    UnknownGroup(ExecutionGroupId),
    /// A role had no eligible candidate.
    NoCandidate(RoleId),
    /// A previously selected assignment no longer satisfies current deployment evidence.
    AssignmentUnavailable(String),
    /// A previously bound mission actor's node is no longer usable for a later task.
    ActorBindingRequiresReconciliation {
        /// Mission containing the actor binding.
        mission_id: MissionId,
        /// Actor whose continuity cannot currently be satisfied.
        actor_id: ActorId,
        /// Previously bound node requiring reconciliation.
        node_id: NodeId,
    },
    /// A deployment actor placement constraint currently has no eligible realization.
    ActorPlacementConstraintUnsatisfied {
        /// Mission containing the constrained actor.
        mission_id: MissionId,
        /// Actor whose constrained candidate is unavailable.
        actor_id: ActorId,
        /// Node required by the placement policy.
        node_id: NodeId,
    },
    /// A grounded actor's deployment entity has no registry entry.
    ActorGroundingUnresolved {
        /// Mission containing the grounded actor.
        mission_id: MissionId,
        /// Actor whose grounding cannot be resolved.
        actor_id: ActorId,
        /// Deployment entity without a providing node.
        entity_id: domain::PhysicalEntityId,
    },
    /// Distinct actor binding semantics cannot be satisfied by any candidate.
    DistinctBindingUnsatisfiable {
        /// Mission declaring the binding policy.
        mission_id: MissionId,
        /// Actor whose distinct occupancy cannot be honored.
        actor_id: ActorId,
        /// Peer actor already occupying the only remaining candidate node.
        occupied_by_actor: ActorId,
        /// Physical entity occupied by the peer actor.
        physical_entity_id: PhysicalEntityId,
    },
    /// An incoming Node declaration conflicts with current registration or resource ownership.
    RegistrationRejected(String),
    /// A proposal or internal invariant was invalid.
    InvalidProposal(String),
    /// Control allocation authority could not be projected due to an invariant violation.
    AllocationInvariant(String),
    /// A resource was already committed by another task or role.
    ResourceConflict {
        /// Conflicting resource.
        resource_id: ResourceId,
        /// Task currently holding the resource.
        owner_task_ref: TaskRef,
        /// Role currently holding the resource.
        owner_role_id: RoleId,
    },
    /// A Group role already owns a pending recovery commitment.
    PendingRecoveryCommitmentExists {
        /// Group with existing pending commitment.
        group_id: ExecutionGroupId,
        /// Role with existing pending commitment.
        role_id: RoleId,
    },
    /// No pending commitment exists for the supplied Group role.
    PendingRecoveryCommitmentNotFound {
        /// Expected Group.
        group_id: ExecutionGroupId,
        /// Expected Role.
        role_id: RoleId,
    },
    /// A commitment handle differs from current authority.
    PendingRecoveryCommitmentMismatch {
        /// Group whose handle is stale or forged.
        group_id: ExecutionGroupId,
        /// Role whose handle is stale or forged.
        role_id: RoleId,
    },
    /// A Group lifecycle transition was invalid.
    InvalidLifecycle(GroupLifecycle),
    /// A lease or heartbeat violated the Node Contract.
    InvalidLease(String),
    /// Shared Node State rejected an observation.
    SharedState(SharedStateError),
    /// A heartbeat used a lease not owned by its node.
    UnknownLease {
        /// Node that sent the unknown lease.
        node_id: NodeId,
        /// Rejected lease identity.
        lease_id: LeaseId,
    },
    /// A node attempted to use an expired lease.
    LeaseExpired {
        /// Node whose lease expired.
        node_id: NodeId,
        /// Expired lease identity.
        lease_id: LeaseId,
    },
}

impl Display for ControlError {
    /// Formats a stable Control rejection.
    fn fmt(&self, formatter: &mut Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::UnknownNode(id) => write!(formatter, "unknown node {id}"),
            Self::UnknownGroup(id) => write!(formatter, "unknown execution group {id}"),
            Self::NoCandidate(id) => write!(formatter, "no candidate for role {id}"),
            Self::AssignmentUnavailable(reason) => {
                write!(formatter, "assignment unavailable: {reason}")
            }
            Self::ActorBindingRequiresReconciliation {
                mission_id,
                actor_id,
                node_id,
            } => write!(
                formatter,
                "mission actor {mission_id}/{actor_id} remains bound to unavailable node {node_id}; reconciliation required"
            ),
            Self::ActorGroundingUnresolved {
                mission_id,
                actor_id,
                entity_id,
            } => write!(
                formatter,
                "actor {actor_id} of mission {mission_id} is grounded to entity {entity_id} \
                 that the deployment registry does not provide"
            ),
            Self::DistinctBindingUnsatisfiable {
                mission_id,
                actor_id,
                occupied_by_actor,
                physical_entity_id,
            } => write!(
                formatter,
                "actor {actor_id} of mission {mission_id} cannot use physical entity \
                 {physical_entity_id}: peer actor {occupied_by_actor} already occupies it"
            ),
            Self::ActorPlacementConstraintUnsatisfied {
                mission_id,
                actor_id,
                node_id,
            } => write!(
                formatter,
                "mission actor placement {mission_id}/{actor_id} requires unavailable or ineligible node {node_id}"
            ),
            Self::RegistrationRejected(reason) => {
                write!(formatter, "Node registration rejected: {reason}")
            }
            Self::InvalidProposal(reason) => write!(formatter, "invalid proposal: {reason}"),
            Self::AllocationInvariant(reason) => {
                write!(formatter, "allocation invariant violation: {reason}")
            }
            Self::ResourceConflict {
                resource_id,
                owner_task_ref,
                owner_role_id,
            } => write!(
                formatter,
                "resource conflict: {resource_id} held by task {owner_task_ref}, role {owner_role_id}"
            ),
            Self::PendingRecoveryCommitmentExists { group_id, role_id } => write!(
                formatter,
                "pending recovery commitment already exists for group {group_id}, role {role_id}"
            ),
            Self::PendingRecoveryCommitmentNotFound { group_id, role_id } => write!(
                formatter,
                "no pending recovery commitment for group {group_id}, role {role_id}"
            ),
            Self::PendingRecoveryCommitmentMismatch { group_id, role_id } => write!(
                formatter,
                "pending recovery commitment mismatch for group {group_id}, role {role_id}"
            ),
            Self::InvalidLifecycle(state) => write!(formatter, "invalid lifecycle: {state:?}"),
            Self::InvalidLease(reason) => write!(formatter, "invalid node lease: {reason}"),
            Self::SharedState(error) => write!(formatter, "shared state error: {error}"),
            Self::UnknownLease { node_id, lease_id } => {
                write!(formatter, "node {node_id} does not own lease {lease_id}")
            }
            Self::LeaseExpired { node_id, lease_id } => {
                write!(formatter, "lease {lease_id} for node {node_id} has expired")
            }
        }
    }
}

impl std::error::Error for ControlError {}

/// Authoritative in-process Control Plane state for the bootstrap.
#[derive(Debug, Clone)]
pub struct ControlPlane {
    /// Current explicit deployment geometry and local time constraints.
    resource_topology_registry: Option<domain::ResourceTopologyRegistry>,
    /// Original complete topology policy generations used by reservations and command receipts.
    resource_topology_history: BTreeMap<u64, domain::ResourceTopologyRegistry>,
    /// Current data-plane stable principal and certificate authority.
    artifact_authorization_registry: Option<domain::ArtifactAuthorizationRegistry>,
    /// Retained original certificate grants, including irrevocable retirement.
    artifact_authorization_history: BTreeMap<u64, domain::ArtifactAuthorizationRegistry>,
    /// Current complete tenant/category logical quota policy.
    resource_quota_registry: Option<domain::ResourceQuotaRegistry>,
    /// Retained original quota policy revisions for administration receipts.
    resource_quota_history: BTreeMap<u64, domain::ResourceQuotaRegistry>,
    /// Current tenant, content and participant policy; catalog metadata never grants this authority.
    memory_authorization_registry: Option<domain::MemoryAuthorizationRegistry>,
    /// Immutable original policy interpretations retained through revocation and restore.
    memory_authorization_history: BTreeMap<u64, domain::MemoryAuthorizationRegistry>,
    /// Authenticated semantic measurement source authority, independent of execution success.
    semantic_verifier_registry: Option<domain::SemanticVerifierRegistry>,
    /// Source-attributed scalar/Gaussian derivation contracts.
    belief_policy_registry: Option<domain::BeliefPolicyRegistry>,
    /// Immutable original Belief source/algorithm interpretations.
    belief_policy_history: BTreeMap<u64, domain::BeliefPolicyRegistry>,
    /// Immutable original source-administration receipts; retries cannot reapply an update.
    registry_command_receipts: BTreeMap<String, domain::RegistryCommandReceipt>,
    /// Bounded original administrator deployment publication digests.
    deployment_publication_history: BTreeMap<String, BTreeMap<u64, String>>,
    /// Retained original source meanings used by earlier admission receipts.
    semantic_verifier_history: BTreeMap<u64, domain::SemanticVerifierRegistry>,
    /// Complete original evidence/timing retained after Task/Mission terminal outcomes.
    semantic_verifier_receipts: BTreeMap<String, domain::SemanticVerifierReceipt>,
    /// Accepted Task source bindings; policy reload cannot silently replace semantic authority.
    mission_verifier_sources: BTreeMap<String, domain::SemanticVerifierSource>,
    /// Frozen original independent Mission-goal contracts; candidates cannot redefine these sources.
    mission_goal_contracts: BTreeMap<MissionId, domain::MissionGoalContract>,
    /// Complete immutable independently attributed Mission-goal measurement receipts.
    mission_goal_receipts: BTreeMap<String, domain::MissionGoalReceipt>,
    /// Original continuous-verification grace fences for exact attempt sets.
    semantic_verifier_watches: BTreeMap<String, domain::SemanticVerifierWatch>,
    /// Durable explicit source/consumer contracts; absence is the legacy no-extra-gate profile.
    decision_policy_registry: Option<domain::DecisionPolicyRegistry>,
    /// Retained original policy versions needed to audit earlier decisions.
    decision_policy_history: BTreeMap<u64, domain::DecisionPolicyRegistry>,
    /// Retained administrator attribution for explicit historical tenant migration.
    tenant_migrations: BTreeMap<String, tenant::MissionTenantMigrationReceipt>,
    /// HTTP authorization authority; transport receives only committed grants.
    operator_authorization: Option<domain::OperatorAuthorization>,
    /// Certificate-authorized Mission tenant namespaces retained after terminal execution.
    mission_tenants: BTreeMap<MissionId, String>,
    /// Durable deployment identity lifecycle; transport consumes only committed projections.
    node_identity_registry: Option<domain::NodeIdentityRegistry>,
    /// Renewable lease authority pending later ownership review.
    pub(crate) leases: BTreeMap<NodeId, NodeLease>,
    /// Live session continuity anchors, cleared with leases after process restart.
    pub(crate) node_sessions: BTreeMap<NodeId, node_session::NodeSessionAnchor>,
    /// Unique resource commitment authority.
    pub(crate) reservations: BTreeMap<ResourceId, Reservation>,
    /// Current quantitative claims, never inferred from legacy exclusive reservations.
    pub(crate) capacity_ledger: resource_allocations::CapacityLedger,
    /// Future Ready-Task interval reservations keyed by mission-scoped Task.
    pub(crate) scheduled_tasks: BTreeMap<TaskRef, ScheduledTaskReservation>,
    /// Monotonic Control calendar version.
    pub(crate) calendar_version: u64,
    /// Mission-scoped actor binding authority, populated only after successful binding.
    pub(crate) actor_bindings: BTreeMap<(MissionId, ActorId), ActorBinding>,
    /// Deployment-owned actor placement constraints applied before first successful binding.
    pub(crate) actor_node_constraints: BTreeMap<(MissionId, ActorId), ActorNodeConstraint>,
    /// Deployment candidate restrictions persisted with Control authority.
    pub(crate) actor_candidate_restrictions:
        BTreeMap<(MissionId, ActorId), ActorCandidateRestriction>,
    /// Transient initial search hints, fenced by first Bind and absent from checkpoints.
    pub(crate) initial_candidate_preferences: BTreeMap<TaskRef, InitialCandidatePreferences>,
    /// Current deployment topology, deliberately reacquired rather than checkpointed.
    pub(crate) physical_entity_registry: Option<domain::PhysicalEntityRegistrySnapshot>,
    /// Durable revision/digest watermark that survives separately from current topology.
    registry_provenance: Option<RegistryProvenance>,
    /// Mission binding semantics registered from each accepted plan.
    pub(crate) mission_binding_semantics:
        BTreeMap<domain::MissionId, domain::MissionBindingSemantics>,
    /// Dynamic Execution Groups owned by Group Manager.
    pub(crate) groups: group::ExecutionGroups,
    /// Committed replacement assignments awaiting Consume or Abort.
    pub(crate) pending_recovery_commitments:
        BTreeMap<(ExecutionGroupId, TaskRef, RoleId), CommittedRecoveryAssignment>,
    /// Maximum receive-time age accepted by Control eligibility policy.
    pub(crate) max_status_age_ms: u64,
    /// Durable logical quota ledger kept separate from physical resource reservations.
    pub(crate) quota_ledger: QuotaLedger,
    /// Legacy resource reservations whose original demand cannot be inferred after upgrade.
    pub(crate) quota_unaccounted_resources: BTreeSet<ResourceId>,
    /// Durable cross-domain session authority.
    pub(crate) federation_sessions: BTreeMap<String, FederationSession>,
}

impl Default for ControlPlane {
    /// Creates an empty Control Plane with default freshness policy.
    fn default() -> Self {
        Self::with_status_ttl(DEFAULT_NODE_STATUS_TTL_MS)
    }
}

impl ControlPlane {
    /// Creates an empty Control Plane.
    pub fn new() -> Self {
        Self::default()
    }

    /// Returns the durable logical quota ledger; it never grants physical resource ownership.
    pub fn quota_ledger(&self) -> &QuotaLedger {
        &self.quota_ledger
    }

    /// Returns current logical quota usage and remaining tenant/category capacity.
    pub fn quota_usage(&self, tenant_id: &str, kind: ResourceKind) -> (u64, Option<u64>) {
        (
            self.quota_ledger.used(tenant_id, kind),
            self.quota_ledger.remaining(tenant_id, kind),
        )
    }

    /// Returns the current revisioned resource quota policy, if explicitly configured.
    pub fn resource_quota_registry(&self) -> Option<&domain::ResourceQuotaRegistry> {
        self.resource_quota_registry.as_ref()
    }

    /// Installs a complete expected-revision quota policy after checking legacy usage and claims.
    pub fn accept_resource_quota_registry(
        &mut self,
        registry: domain::ResourceQuotaRegistry,
        expected_revision: u64,
    ) -> Result<(), ControlError> {
        registry.validate().map_err(ControlError::InvalidProposal)?;
        match &self.resource_quota_registry {
            Some(previous) => {
                if previous == &registry && previous.revision == expected_revision {
                    return Ok(());
                }
                if previous.revision != expected_revision {
                    return Err(ControlError::InvalidProposal(
                        "resource quota expected revision conflicts".into(),
                    ));
                }
                previous
                    .validates_successor(&registry)
                    .map_err(ControlError::InvalidProposal)?;
            }
            None if expected_revision == 0 && registry.revision == 1 => {
                if !self.quota_ledger.limits().is_empty()
                    && self.quota_ledger.limits() != registry.limits.as_slice()
                {
                    return Err(ControlError::InvalidProposal(
                        "initial quota policy must exactly adopt legacy configured limits".into(),
                    ));
                }
            }
            None => {
                return Err(ControlError::InvalidProposal(
                    "initial resource quota policy requires revision one".into(),
                ));
            }
        }
        if self.resource_quota_history.len() >= 1024 {
            return Err(ControlError::InvalidProposal(
                "resource quota policy history is full".into(),
            ));
        }
        for resource_id in &self.quota_unaccounted_resources {
            let Some(reservation) = self.reservations.get(resource_id) else {
                continue;
            };
            let tenant = self.reservation_quota_tenant(reservation);
            if (tenant.is_none() && !registry.limits.is_empty())
                || (tenant.is_some_and(|tenant| {
                    registry
                        .limits
                        .iter()
                        .any(|limit| limit.tenant_id == tenant)
                }))
            {
                return Err(ControlError::InvalidProposal(
                    "legacy resource demand or tenant is unavailable under the proposed quota policy"
                        .into(),
                ));
            }
        }
        let mut candidate = self.quota_ledger.clone();
        candidate
            .replace_limits(&registry.limits)
            .map_err(|error| ControlError::InvalidProposal(error.to_string()))?;
        self.resource_quota_history
            .insert(registry.revision, registry.clone());
        self.resource_quota_registry = Some(registry);
        self.quota_ledger = candidate;
        Ok(())
    }

    /// Atomically retains quota usage for exact resource commitments under the Mission tenant.
    pub(crate) fn commit_resource_quotas(
        &mut self,
        mission_id: &MissionId,
        demands: Vec<(ResourceId, ResourceKind, u32)>,
    ) -> Result<(), ControlError> {
        if demands.is_empty() {
            return Ok(());
        }
        self.validate_resource_quotas(mission_id, &demands)?;
        let tenant_id = self.resource_quota_tenant(mission_id)?;
        let mut candidate = self.quota_ledger.clone();
        for (resource_id, kind, units) in &demands {
            candidate
                .track_resource(QuotaClaim {
                    allocation_id: None,
                    claim_id: crate::quota::resource_claim_id(resource_id.as_str()),
                    tenant_id: tenant_id.clone(),
                    kind: *kind,
                    units: u64::from(*units),
                    resource_id: Some(resource_id.clone()),
                })
                .map_err(|error| ControlError::InvalidProposal(error.to_string()))?;
        }
        self.quota_ledger = candidate;
        for (resource_id, _, _) in &demands {
            self.quota_unaccounted_resources.remove(resource_id);
        }
        Ok(())
    }

    /// Checks exact resource claims without changing checkpointed quota state.
    pub(crate) fn validate_resource_quotas(
        &self,
        mission_id: &MissionId,
        demands: &[(ResourceId, ResourceKind, u32)],
    ) -> Result<(), ControlError> {
        if demands.is_empty() {
            return Ok(());
        }
        let tenant_id = self.resource_quota_tenant(mission_id)?;
        if self.quota_unaccounted_resources.iter().any(|resource_id| {
            self.reservations
                .get(resource_id)
                .is_some_and(|reservation| {
                    let owner_tenant = self.reservation_quota_tenant(reservation);
                    (owner_tenant.is_none() || owner_tenant == Some(tenant_id.as_str()))
                        && demands
                            .iter()
                            .any(|(_, kind, _)| self.quota_ledger.has_limit(&tenant_id, *kind))
                })
        }) {
            return Err(ControlError::InvalidProposal(
                "legacy resource demand is unavailable for a tenant/category with a quota limit"
                    .into(),
            ));
        }
        let mut candidate = self.quota_ledger.clone();
        for (resource_id, kind, units) in demands {
            candidate
                .track_resource(QuotaClaim {
                    allocation_id: None,
                    claim_id: crate::quota::resource_claim_id(resource_id.as_str()),
                    tenant_id: tenant_id.clone(),
                    kind: *kind,
                    units: u64::from(*units),
                    resource_id: Some(resource_id.clone()),
                })
                .map_err(|error| ControlError::InvalidProposal(error.to_string()))?;
        }
        Ok(())
    }

    /// Resolves the original authenticated Mission tenant or the explicit legacy local profile.
    fn resource_quota_tenant(&self, mission_id: &MissionId) -> Result<String, ControlError> {
        if let Some(tenant) = self.mission_tenant(mission_id) {
            return Ok(tenant.to_owned());
        }
        if self.node_identity_registry().is_some() {
            return Err(ControlError::InvalidProposal(
                "resource quota requires immutable Mission tenant registration".into(),
            ));
        }
        Ok("local".into())
    }

    /// Returns a reservation tenant only from immutable Mission authority or the legacy local profile.
    fn reservation_quota_tenant<'a>(&'a self, reservation: &'a Reservation) -> Option<&'a str> {
        self.mission_tenant(reservation.task_ref.mission_id())
            .or_else(|| self.node_identity_registry().is_none().then_some("local"))
    }

    /// Releases the quota record paired with an exact Control reservation.
    pub(crate) fn release_resource_quota(&mut self, resource_id: &ResourceId) {
        self.quota_ledger.release_resource(resource_id.as_str());
        self.quota_unaccounted_resources.remove(resource_id);
    }

    /// Builds the exact quota claims retained by one validated proposal.
    pub(crate) fn proposal_quota_demands(
        proposal: &AssignmentProposal,
    ) -> Result<Vec<(ResourceId, ResourceKind, u32)>, ControlError> {
        let mut demands = Vec::new();
        for assignment in proposal.assignments() {
            if assignment.resource_ids().is_empty() {
                continue;
            }
            let requirement = proposal
                .requirement_for_role(assignment.role_id())
                .ok_or_else(|| {
                    ControlError::InvalidProposal(
                        "resource quota requires the original Role requirement".into(),
                    )
                })?;
            if assignment.resource_ids().len() != requirement.resource_requirements().len() {
                return Err(ControlError::InvalidProposal(
                    "resource quota demand differs from exact Role resource requirements".into(),
                ));
            }
            demands.extend(
                assignment
                    .resource_ids()
                    .iter()
                    .cloned()
                    .zip(requirement.resource_requirements().iter())
                    .filter(|(_, demand)| {
                        demand.allocation_mode() == domain::ResourceAllocationMode::Exclusive
                    })
                    .map(|(resource, demand)| (resource, demand.kind(), demand.units())),
            );
        }
        Ok(demands)
    }

    /// Persists one exact cross-domain prepare; retries with the same identity are idempotent.
    pub fn prepare_federation_session(
        &mut self,
        session: FederationSession,
        now: TimestampMs,
    ) -> Result<(), ControlError> {
        if session.state != FederationSessionState::Prepared || session.tenant_id.trim().is_empty()
        {
            return Err(ControlError::InvalidProposal(
                "new federation prepare requires an exact tenant and Prepared phase".into(),
            ));
        }
        session
            .validate_at(now)
            .map_err(ControlError::InvalidProposal)?;
        if let Some(existing) = self.federation_sessions.get(&session.transaction_id) {
            if existing == &session {
                return Ok(());
            }
            return Err(ControlError::InvalidProposal(
                "federation transaction identity conflicts".into(),
            ));
        }
        self.federation_sessions
            .insert(session.transaction_id.clone(), session);
        Ok(())
    }

    /// Commits one prepared transaction only under the same source epoch and immutable digests.
    pub fn commit_federation_session(
        &mut self,
        transaction_id: &str,
        source_epoch: u64,
        plan_digest: &str,
        ownership_digest: &str,
        now: TimestampMs,
    ) -> Result<(), ControlError> {
        let session = self
            .federation_sessions
            .get_mut(transaction_id)
            .ok_or_else(|| {
                ControlError::InvalidProposal("unknown federation transaction".into())
            })?;
        if session.tenant_id.trim().is_empty() {
            return Err(ControlError::InvalidProposal(
                "legacy federation tenant authority is unavailable".into(),
            ));
        }
        if session.state == FederationSessionState::Committed
            && session.source_epoch == source_epoch
            && session.plan_digest == plan_digest
            && session.ownership_digest == ownership_digest
        {
            return Ok(());
        }
        if session.state != FederationSessionState::Prepared
            || session.source_epoch != source_epoch
            || session.plan_digest != plan_digest
            || session.ownership_digest != ownership_digest
            || now >= session.deadline
        {
            return Err(ControlError::InvalidProposal(
                "federation commit is stale, expired or identity-mismatched".into(),
            ));
        }
        session.state = FederationSessionState::Committed;
        Ok(())
    }

    /// Aborts one prepared transaction without releasing unrelated Control ownership.
    pub fn abort_federation_session(
        &mut self,
        transaction_id: &str,
        now: TimestampMs,
    ) -> Result<(), ControlError> {
        let session = self
            .federation_sessions
            .get_mut(transaction_id)
            .ok_or_else(|| {
                ControlError::InvalidProposal("unknown federation transaction".into())
            })?;
        if session.state == FederationSessionState::Aborted {
            return Ok(());
        }
        if session.state != FederationSessionState::Prepared || now >= session.deadline {
            return Err(ControlError::InvalidProposal(
                "federation abort is stale or no longer prepared".into(),
            ));
        }
        session.state = FederationSessionState::Aborted;
        Ok(())
    }

    /// Returns participant-local commitment only; remote decisions and dispatch require independent gates.
    pub fn federation_dispatch_ready(&self, transaction_id: &str, now: TimestampMs) -> bool {
        self.federation_sessions
            .get(transaction_id)
            .is_some_and(|session| {
                !session.tenant_id.trim().is_empty()
                    && session.state == FederationSessionState::Committed
                    && now < session.deadline
            })
    }

    /// Returns one immutable cross-domain session for read-only reconciliation.
    pub fn federation_session(&self, transaction_id: &str) -> Option<&FederationSession> {
        self.federation_sessions.get(transaction_id)
    }

    /// Creates an empty Control Plane with explicit receive-time freshness TTL.
    pub const fn with_status_ttl(max_status_age_ms: u64) -> Self {
        Self {
            resource_topology_registry: None,
            resource_topology_history: BTreeMap::new(),
            artifact_authorization_registry: None,
            artifact_authorization_history: BTreeMap::new(),
            resource_quota_registry: None,
            resource_quota_history: BTreeMap::new(),
            memory_authorization_registry: None,
            memory_authorization_history: BTreeMap::new(),
            semantic_verifier_registry: None,
            belief_policy_registry: None,
            belief_policy_history: BTreeMap::new(),
            registry_command_receipts: BTreeMap::new(),
            deployment_publication_history: BTreeMap::new(),
            semantic_verifier_history: BTreeMap::new(),
            semantic_verifier_receipts: BTreeMap::new(),
            mission_verifier_sources: BTreeMap::new(),
            mission_goal_contracts: BTreeMap::new(),
            mission_goal_receipts: BTreeMap::new(),
            semantic_verifier_watches: BTreeMap::new(),
            decision_policy_registry: None,
            decision_policy_history: BTreeMap::new(),
            tenant_migrations: BTreeMap::new(),
            operator_authorization: None,
            node_identity_registry: None,
            mission_tenants: BTreeMap::new(),
            leases: BTreeMap::new(),
            node_sessions: BTreeMap::new(),
            reservations: BTreeMap::new(),
            capacity_ledger: resource_allocations::CapacityLedger::new(),
            scheduled_tasks: BTreeMap::new(),
            calendar_version: 0,
            actor_bindings: BTreeMap::new(),
            actor_node_constraints: BTreeMap::new(),
            actor_candidate_restrictions: BTreeMap::new(),
            initial_candidate_preferences: BTreeMap::new(),
            physical_entity_registry: None,
            registry_provenance: None,
            mission_binding_semantics: BTreeMap::new(),
            groups: group::ExecutionGroups::new(),
            pending_recovery_commitments: BTreeMap::new(),
            max_status_age_ms,
            quota_ledger: QuotaLedger::new(),
            quota_unaccounted_resources: BTreeSet::new(),
            federation_sessions: BTreeMap::new(),
        }
    }

    /// Captures durable Control authority without process-local lease timestamps.
    pub fn checkpoint(&self) -> ControlCheckpoint {
        ControlCheckpoint {
            resource_topology_registry: self.resource_topology_registry.clone(),
            resource_topology_history: self.resource_topology_history.clone(),
            artifact_authorization_registry: self.artifact_authorization_registry.clone(),
            artifact_authorization_history: self.artifact_authorization_history.clone(),
            resource_quota_registry: self.resource_quota_registry.clone(),
            resource_quota_history: self.resource_quota_history.clone(),
            memory_authorization_registry: self.memory_authorization_registry.clone(),
            memory_authorization_history: self.memory_authorization_history.clone(),
            semantic_verifier_registry: self.semantic_verifier_registry.clone(),
            belief_policy_registry: self.belief_policy_registry.clone(),
            belief_policy_history: self.belief_policy_history.clone(),
            registry_command_receipts: self.registry_command_receipts.clone(),
            deployment_publication_history: self.deployment_publication_history.clone(),
            semantic_verifier_history: self.semantic_verifier_history.clone(),
            semantic_verifier_receipts: self.semantic_verifier_receipts.clone(),
            mission_verifier_sources: self.mission_verifier_sources.clone(),
            mission_goal_contracts: self.mission_goal_contracts.clone(),
            mission_goal_receipts: self.mission_goal_receipts.clone(),
            semantic_verifier_watches: self.semantic_verifier_watches.clone(),
            decision_policy_registry: self.decision_policy_registry.clone(),
            decision_policy_history: self.decision_policy_history.clone(),
            tenant_migrations: self.tenant_migrations.clone(),
            operator_authorization: self.operator_authorization.clone(),
            node_identity_registry: self.node_identity_registry.clone(),
            mission_tenants: self.mission_tenants.clone(),
            registry_provenance: self.registry_provenance.clone(),
            reservations: self.reservations.clone(),
            capacity_ledger: self.capacity_ledger.clone(),
            scheduled_tasks: self.scheduled_tasks.values().cloned().collect(),
            calendar_version: self.calendar_version,
            actor_bindings: self.actor_bindings.values().cloned().collect(),
            actor_node_constraints: self.actor_node_constraints.values().cloned().collect(),
            actor_candidate_restrictions: self
                .actor_candidate_restrictions
                .values()
                .cloned()
                .collect(),
            mission_binding_semantics: self
                .mission_binding_semantics
                .iter()
                .map(|(mission_id, semantics)| (mission_id.clone(), semantics.clone()))
                .collect(),
            groups: self.groups.values().cloned().collect(),
            pending_recovery_commitments: self
                .pending_recovery_commitments
                .values()
                .cloned()
                .collect(),
            max_status_age_ms: self.max_status_age_ms,
            quota_ledger: self.quota_ledger.clone(),
            quota_unaccounted_resources: Some(
                self.reservations
                    .keys()
                    .filter(|resource_id| {
                        self.quota_unaccounted_resources.contains(*resource_id)
                            || !self.quota_ledger.has_resource_claim(resource_id.as_str())
                    })
                    .cloned()
                    .collect(),
            ),
            federation_sessions: self.federation_sessions.clone(),
        }
    }

    /// Restores durable Control authority and rejects duplicate or inconsistent checkpoint data.
    ///
    /// Node leases start empty so every node must establish fresh authority in the new process.
    pub fn restore(checkpoint: ControlCheckpoint) -> Result<Self, ControlError> {
        if let Some(authorization) = &checkpoint.operator_authorization {
            authorization
                .validate()
                .map_err(ControlError::InvalidProposal)?;
        }
        if checkpoint
            .mission_tenants
            .values()
            .any(|tenant| tenant.trim().is_empty() || tenant.len() > 128)
        {
            return Err(ControlError::InvalidProposal(
                "invalid Mission tenant checkpoint".into(),
            ));
        }
        if let Some(registry) = &checkpoint.node_identity_registry {
            registry
                .validate()
                .map_err(|error| ControlError::InvalidLease(error.to_string()))?;
        }
        let reservation_ids = checkpoint
            .reservations
            .keys()
            .map(|resource_id| resource_id.as_str().to_owned())
            .collect::<BTreeSet<_>>();
        let mut resource_claim_ids = BTreeSet::new();
        for claim in checkpoint
            .quota_ledger
            .claims()
            .iter()
            .filter(|claim| claim.allocation_id.is_none())
        {
            if let Some(resource_id) = &claim.resource_id
                && (!reservation_ids.contains(resource_id.as_str())
                    || !resource_claim_ids.insert(resource_id.as_str().to_owned()))
            {
                return Err(ControlError::InvalidProposal(
                    "quota checkpoint resource claim has no unique reservation".into(),
                ));
            }
        }
        let derived_unaccounted = checkpoint
            .reservations
            .keys()
            .filter(|resource_id| !resource_claim_ids.contains(resource_id.as_str()))
            .cloned()
            .collect::<BTreeSet<_>>();
        let quota_unaccounted_resources = match &checkpoint.quota_unaccounted_resources {
            Some(resources) => {
                let stored = resources.iter().cloned().collect::<BTreeSet<_>>();
                if stored.len() != resources.len() || stored != derived_unaccounted {
                    return Err(ControlError::InvalidProposal(
                        "quota checkpoint unavailable-resource fence differs from reservations"
                            .into(),
                    ));
                }
                stored
            }
            None => derived_unaccounted,
        };
        if checkpoint.registry_provenance.is_none()
            && checkpoint
                .actor_bindings
                .iter()
                .any(|binding| binding.physical_entity_id().is_some())
        {
            return Err(ControlError::InvalidProposal(
                "physical Actor checkpoint lacks registry anti-rollback provenance; trusted checkpoint migration required".to_string(),
            ));
        }
        if let Some(provenance) = &checkpoint.registry_provenance {
            for binding in &checkpoint.actor_bindings {
                provenance.validate_binding(binding)?;
            }
        }
        let mut actor_bindings = BTreeMap::new();
        for binding in checkpoint.actor_bindings {
            let key = (binding.mission_id().clone(), binding.actor_id().clone());
            if actor_bindings.insert(key, binding).is_some() {
                return Err(ControlError::InvalidProposal(
                    "checkpoint contains duplicate actor binding".to_string(),
                ));
            }
        }
        let mut groups = BTreeMap::new();
        for group in checkpoint.groups {
            if groups.insert(group.group_id().clone(), group).is_some() {
                return Err(ControlError::InvalidProposal(
                    "checkpoint contains duplicate execution group".to_string(),
                ));
            }
        }
        let mut actor_node_constraints = BTreeMap::new();
        for constraint in checkpoint.actor_node_constraints {
            let key = (
                constraint.mission_id().clone(),
                constraint.actor_id().clone(),
            );
            if actor_node_constraints.insert(key, constraint).is_some() {
                return Err(ControlError::InvalidProposal(
                    "checkpoint contains duplicate actor placement constraint".to_string(),
                ));
            }
        }
        for ((mission_id, actor_id), constraint) in &actor_node_constraints {
            if let Some(binding) = actor_bindings.get(&(mission_id.clone(), actor_id.clone()))
                && binding.node_id() != constraint.node_id()
            {
                return Err(ControlError::InvalidProposal(
                    "checkpoint actor placement conflicts with committed actor binding".to_string(),
                ));
            }
        }
        let mut actor_candidate_restrictions = BTreeMap::new();
        for restriction in checkpoint.actor_candidate_restrictions {
            let key = (restriction.mission_id.clone(), restriction.actor_id.clone());
            if restriction.allowed_nodes.is_empty()
                || !valid_evidence_digest(&restriction.evidence_digest)
                || actor_candidate_restrictions
                    .insert(key, restriction)
                    .is_some()
            {
                return Err(ControlError::InvalidProposal(
                    "checkpoint contains invalid actor candidate restriction".to_string(),
                ));
            }
        }
        for (key, restriction) in &actor_candidate_restrictions {
            if actor_bindings
                .get(key)
                .is_some_and(|binding| !restriction.allowed_nodes.contains(binding.node_id()))
                || actor_node_constraints.get(key).is_some_and(|placement| {
                    !restriction.allowed_nodes.contains(placement.node_id())
                })
            {
                return Err(ControlError::InvalidProposal(
                    "checkpoint actor candidate restriction conflicts with binding or placement"
                        .to_string(),
                ));
            }
        }
        let mut mission_binding_semantics = BTreeMap::new();
        for (mission_id, semantics) in checkpoint.mission_binding_semantics {
            if mission_binding_semantics
                .insert(mission_id.clone(), semantics.clone())
                .is_some()
            {
                return Err(ControlError::InvalidProposal(format!(
                    "checkpoint contains duplicate mission binding semantics for {mission_id}"
                )));
            }
            // Restored bindings can be checked against immutable Mission semantics here. The
            // deployment topology is reacquired and revalidated separately after restart.
            for (actor_id, entity_id) in semantics.grounded_actors() {
                let Some(binding) = actor_bindings.get(&(mission_id.clone(), actor_id.clone()))
                else {
                    continue;
                };
                if binding.physical_entity_id() != Some(entity_id) {
                    return Err(ControlError::InvalidProposal(format!(
                        "checkpoint actor {actor_id} binding violates its grounding entity"
                    )));
                }
            }
            for constraint in semantics.context_constraints() {
                let mut occupied = BTreeMap::new();
                for actor_id in constraint.actor_ids() {
                    if let Some(binding) =
                        actor_bindings.get(&(mission_id.clone(), actor_id.clone()))
                        && let Some(entity_id) = binding.physical_entity_id()
                        && let Some(previous) = occupied.insert(entity_id.clone(), actor_id.clone())
                    {
                        return Err(ControlError::InvalidProposal(format!(
                            "checkpoint Context {} binds {previous} and {actor_id} to the same physical entity",
                            constraint.context_id()
                        )));
                    }
                }
            }
        }
        let mut pending_recovery_commitments = BTreeMap::new();
        for commitment in checkpoint.pending_recovery_commitments {
            let key = (
                commitment.group_id().clone(),
                commitment.task_ref().clone(),
                commitment.role_id().clone(),
            );
            if pending_recovery_commitments
                .insert(key, commitment)
                .is_some()
            {
                return Err(ControlError::InvalidProposal(
                    "checkpoint contains duplicate pending recovery commitment".to_string(),
                ));
            }
        }
        let mut scheduled_tasks = BTreeMap::new();
        for reservation in checkpoint.scheduled_tasks {
            let group = groups.get(reservation.group_id()).ok_or_else(|| {
                ControlError::InvalidProposal(
                    "checkpoint scheduling reservation references an unknown Group".to_string(),
                )
            })?;
            let task = group
                .task_execution(reservation.task_ref())
                .ok_or_else(|| {
                    ControlError::InvalidProposal(
                        "checkpoint scheduling reservation references an unknown Task".to_string(),
                    )
                })?;
            let valid_phase = match reservation.phase() {
                SchedulingReservationPhase::Scheduled | SchedulingReservationPhase::Invalidated => {
                    task.lifecycle() == domain::TaskExecutionLifecycle::Ready
                }
                SchedulingReservationPhase::Activated => matches!(
                    task.lifecycle(),
                    domain::TaskExecutionLifecycle::Active
                        | domain::TaskExecutionLifecycle::Blocked
                        | domain::TaskExecutionLifecycle::AwaitingSatisfaction
                ),
            };
            if !valid_phase {
                return Err(ControlError::InvalidProposal(
                    "checkpoint scheduling reservation conflicts with Task lifecycle".to_string(),
                ));
            }
            if scheduled_tasks
                .insert(reservation.task_ref().clone(), reservation)
                .is_some()
            {
                return Err(ControlError::InvalidProposal(
                    "checkpoint contains duplicate scheduled Task reservation".to_string(),
                ));
            }
        }
        let restored = Self {
            resource_topology_registry: checkpoint.resource_topology_registry,
            resource_topology_history: checkpoint.resource_topology_history,
            artifact_authorization_registry: checkpoint.artifact_authorization_registry,
            artifact_authorization_history: checkpoint.artifact_authorization_history,
            resource_quota_registry: checkpoint.resource_quota_registry,
            resource_quota_history: checkpoint.resource_quota_history,
            memory_authorization_registry: checkpoint.memory_authorization_registry,
            memory_authorization_history: checkpoint.memory_authorization_history,
            semantic_verifier_registry: checkpoint.semantic_verifier_registry,
            belief_policy_registry: checkpoint.belief_policy_registry,
            belief_policy_history: checkpoint.belief_policy_history,
            registry_command_receipts: checkpoint.registry_command_receipts,
            deployment_publication_history: checkpoint.deployment_publication_history,
            semantic_verifier_history: checkpoint.semantic_verifier_history,
            semantic_verifier_receipts: checkpoint.semantic_verifier_receipts,
            mission_verifier_sources: checkpoint.mission_verifier_sources,
            mission_goal_contracts: checkpoint.mission_goal_contracts,
            mission_goal_receipts: checkpoint.mission_goal_receipts,
            semantic_verifier_watches: checkpoint.semantic_verifier_watches,
            decision_policy_registry: checkpoint.decision_policy_registry,
            decision_policy_history: checkpoint.decision_policy_history,
            tenant_migrations: checkpoint.tenant_migrations,
            operator_authorization: checkpoint.operator_authorization,
            mission_tenants: checkpoint.mission_tenants,
            node_identity_registry: checkpoint.node_identity_registry,
            leases: BTreeMap::new(),
            node_sessions: BTreeMap::new(),
            reservations: checkpoint.reservations,
            capacity_ledger: checkpoint.capacity_ledger,
            scheduled_tasks,
            calendar_version: checkpoint.calendar_version,
            actor_bindings,
            actor_node_constraints,
            actor_candidate_restrictions,
            initial_candidate_preferences: BTreeMap::new(),
            physical_entity_registry: None,
            registry_provenance: checkpoint.registry_provenance,
            mission_binding_semantics,
            groups: groups.into(),
            pending_recovery_commitments,
            max_status_age_ms: checkpoint.max_status_age_ms,
            quota_ledger: checkpoint.quota_ledger,
            quota_unaccounted_resources,
            federation_sessions: checkpoint.federation_sessions,
        };
        restored
            .quota_ledger
            .validate()
            .map_err(|error| ControlError::InvalidProposal(error.to_string()))?;
        for claim in restored
            .quota_ledger
            .claims()
            .iter()
            .filter(|claim| claim.allocation_id.is_none())
        {
            if let Some(resource_id) = &claim.resource_id {
                let reservation = restored.reservations.get(resource_id).ok_or_else(|| {
                    ControlError::InvalidProposal(
                        "quota checkpoint resource claim lost its reservation".into(),
                    )
                })?;
                let reservation_tenant = restored
                    .reservation_quota_tenant(reservation)
                    .ok_or_else(|| {
                        ControlError::InvalidProposal(
                            "quota checkpoint reservation tenant is unavailable".into(),
                        )
                    })?;
                if claim.tenant_id != reservation_tenant {
                    return Err(ControlError::InvalidProposal(
                        "quota checkpoint resource claim changed Mission tenant".into(),
                    ));
                }
            }
        }
        restored.capacity_ledger.validate()?;
        restored.validate_capacity_checkpoint()?;
        restored.validate_resource_quota_checkpoint()?;
        restored.validate_resource_topology_checkpoint()?;
        if restored.reservations.keys().any(|resource_id| {
            !restored
                .quota_ledger
                .has_resource_claim(resource_id.as_str())
                && !restored.quota_unaccounted_resources.contains(resource_id)
        }) {
            return Err(ControlError::InvalidProposal(
                "quota checkpoint reservation lacks claim or explicit legacy fence".into(),
            ));
        }
        for session in restored.federation_sessions.values() {
            session
                .validate_at(TimestampMs::new(0))
                .map_err(ControlError::InvalidProposal)?;
        }
        restored.validate_tenant_checkpoint()?;
        restored.validate_memory_authority_checkpoint()?;
        restored.validate_belief_policy_checkpoint()?;
        restored.validate_decision_policy_checkpoint()?;
        restored.validate_semantic_verifier_checkpoint()?;
        restored.validate_mission_goal_checkpoint()?;
        restored.validate_group_checkpoint_authority()?;
        restored.validate_scheduling_checkpoint_authority()?;
        restored.allocation_snapshot(TimestampMs::new(0))?;
        Ok(restored)
    }

    /// Validates the complete quota policy history against its checkpointed ledger and old owners.
    fn validate_resource_quota_checkpoint(&self) -> Result<(), ControlError> {
        if self.resource_quota_history.len() > 1024 {
            return Err(ControlError::InvalidProposal(
                "resource quota policy history is invalid".into(),
            ));
        }
        let mut previous: Option<&domain::ResourceQuotaRegistry> = None;
        for (revision, registry) in &self.resource_quota_history {
            registry.validate().map_err(ControlError::InvalidProposal)?;
            if revision != &registry.revision {
                return Err(ControlError::InvalidProposal(
                    "resource quota history revision conflicts".into(),
                ));
            }
            if let Some(old) = previous {
                old.validates_successor(registry)
                    .map_err(ControlError::InvalidProposal)?;
            } else if *revision != 1 {
                return Err(ControlError::InvalidProposal(
                    "resource quota history does not start at one".into(),
                ));
            }
            previous = Some(registry);
        }
        match (&self.resource_quota_registry, previous) {
            (Some(current), Some(last)) if current == last => {}
            (None, None) => {}
            _ => {
                return Err(ControlError::InvalidProposal(
                    "current resource quota policy lacks exact original history".into(),
                ));
            }
        }
        let configured_limits = self
            .resource_quota_registry
            .as_ref()
            .map_or(&[][..], |registry| registry.limits.as_slice());
        if self.resource_quota_registry.is_some() && self.quota_ledger.limits() != configured_limits
        {
            return Err(ControlError::InvalidProposal(
                "resource quota ledger limits differ from current policy".into(),
            ));
        }
        for resource_id in &self.quota_unaccounted_resources {
            let Some(reservation) = self.reservations.get(resource_id) else {
                return Err(ControlError::InvalidProposal(
                    "legacy quota fence lost its original reservation".into(),
                ));
            };
            let tenant = self.reservation_quota_tenant(reservation);
            if (tenant.is_none() && !configured_limits.is_empty())
                || (tenant.is_some_and(|tenant| {
                    configured_limits
                        .iter()
                        .any(|limit| limit.tenant_id == tenant)
                }))
            {
                return Err(ControlError::InvalidProposal(
                    "legacy resource demand or tenant is unavailable under current quota policy"
                        .into(),
                ));
            }
        }
        Ok(())
    }

    /// Records an actor binding after a successful committed task and Group binding.
    #[cfg(test)]
    pub(crate) fn record_actor_binding(
        &mut self,
        mission_id: MissionId,
        actor_id: ActorId,
        node_id: NodeId,
    ) -> Result<(), ControlError> {
        let physical = self.validate_actor_binding_intent(&mission_id, &actor_id, &node_id)?;
        let key = (mission_id.clone(), actor_id.clone());
        if let Some(existing) = self.actor_bindings.get(&key) {
            if existing.node_id() != &node_id
                || physical.as_ref().is_some_and(|(entity_id, _, _)| {
                    existing.physical_entity_id() != Some(entity_id)
                })
            {
                return Err(ControlError::InvalidProposal(
                    "mission actor is already bound to another physical executor".to_string(),
                ));
            }
            return Ok(());
        }
        let binding = match physical {
            Some((entity_id, registry_id, revision)) => ActorBinding::new_physical(
                mission_id,
                actor_id,
                node_id,
                entity_id,
                registry_id,
                revision,
            ),
            None => ActorBinding::new(mission_id, actor_id, node_id),
        };
        self.actor_bindings.insert(key, binding);
        Ok(())
    }

    /// Validates one intended actor binding against every binding invariant.
    ///
    /// A grounded actor must resolve its exact deployment entity to the proposed Node.
    /// Context-specific physical distinctness is checked separately before Commit and Bind.
    pub(crate) fn validate_actor_binding_intent(
        &self,
        mission_id: &MissionId,
        actor_id: &ActorId,
        node_id: &NodeId,
    ) -> Result<
        Option<(
            domain::PhysicalEntityId,
            domain::PhysicalEntityRegistryId,
            u64,
        )>,
        ControlError,
    > {
        let key = (mission_id.clone(), actor_id.clone());
        if let Some(constraint) = self.actor_node_constraints.get(&key)
            && constraint.node_id() != node_id
        {
            return Err(ControlError::InvalidProposal(
                "actor binding violates deployment placement constraint".to_string(),
            ));
        }
        if let Some(restriction) = self.actor_candidate_restrictions.get(&key)
            && !restriction.allowed_nodes.contains(node_id)
        {
            return Err(ControlError::InvalidProposal(
                "actor binding violates deployment candidate restriction".to_string(),
            ));
        }
        let Some(semantics) = self.mission_binding_semantics.get(mission_id) else {
            return Ok(None);
        };
        if !semantics.requires_physical_entities() {
            return Ok(None);
        }
        let registry = self.physical_entity_registry.as_ref().ok_or_else(|| {
            ControlError::InvalidProposal(
                "physical entity registry is not installed for MissionPlan v0.8 binding"
                    .to_string(),
            )
        })?;
        let registration = if let Some(entity_id) = semantics.grounding(actor_id) {
            match registry.entity(entity_id) {
                Some(registration) if registration.node_id() == node_id => registration,
                Some(registration) => {
                    return Err(ControlError::InvalidProposal(format!(
                        "grounded actor {actor_id} may only bind node {} but intent is {node_id}",
                        registration.node_id()
                    )));
                }
                None => {
                    return Err(ControlError::ActorGroundingUnresolved {
                        mission_id: mission_id.clone(),
                        actor_id: actor_id.clone(),
                        entity_id: entity_id.clone(),
                    });
                }
            }
        } else {
            registry.entity_for_node(node_id).ok_or_else(|| {
                ControlError::InvalidProposal(format!(
                    "node {node_id} has no routable physical entity in registry revision {}",
                    registry.revision()
                ))
            })?
        };
        Ok(Some((
            registration.entity_id().clone(),
            registry.registry_id().clone(),
            registry.revision(),
        )))
    }

    /// Exposes the actor binding map for corruption-style tests.
    #[cfg(test)]
    pub(crate) fn actor_bindings_for_test(
        &mut self,
    ) -> &mut BTreeMap<(MissionId, ActorId), ActorBinding> {
        &mut self.actor_bindings
    }

    /// Returns the authoritative binding for one mission actor, if any.
    pub fn actor_binding(
        &self,
        mission_id: &MissionId,
        actor_id: &ActorId,
    ) -> Option<&ActorBinding> {
        self.actor_bindings
            .get(&(mission_id.clone(), actor_id.clone()))
    }

    /// Installs one complete current deployment topology and fences stale durable bindings.
    ///
    /// The snapshot is deliberately not restored from a Control checkpoint. A restart must supply
    /// current deployment evidence, and a changed entity-to-Node association remains an explicit
    /// reconciliation condition instead of silently migrating Actor authority.
    pub fn install_physical_entity_registry(
        &mut self,
        snapshot: domain::PhysicalEntityRegistrySnapshot,
    ) -> Result<(), ControlError> {
        let provenance = RegistryProvenance::from_snapshot(&snapshot);
        if let Some(current) = &self.registry_provenance {
            current.validate_successor(&provenance)?;
        }
        for binding in self.actor_bindings.values() {
            let Some(entity_id) = binding.physical_entity_id() else {
                continue;
            };
            let registration = snapshot.entity(entity_id).ok_or_else(|| {
                ControlError::ActorBindingRequiresReconciliation {
                    mission_id: binding.mission_id().clone(),
                    actor_id: binding.actor_id().clone(),
                    node_id: binding.node_id().clone(),
                }
            })?;
            if registration.node_id() != binding.node_id()
                || binding.registry_id() != Some(snapshot.registry_id())
                || binding
                    .registry_revision()
                    .is_none_or(|revision| snapshot.revision() < revision)
            {
                return Err(ControlError::ActorBindingRequiresReconciliation {
                    mission_id: binding.mission_id().clone(),
                    actor_id: binding.actor_id().clone(),
                    node_id: binding.node_id().clone(),
                });
            }
        }
        self.registry_provenance = Some(provenance);
        self.physical_entity_registry = Some(snapshot);
        Ok(())
    }

    /// Requires deployment topology before serving restored physical ActorBindings.
    ///
    /// A checkpoint records bind-time evidence, never a current registry; missing deployment
    /// evidence must not be interpreted as permission to route an existing physical binding.
    pub fn validate_physical_entity_registry_on_restore(&self) -> Result<(), ControlError> {
        if self.physical_entity_registry.is_none()
            && self
                .actor_bindings
                .values()
                .any(|binding| binding.physical_entity_id().is_some())
        {
            return Err(ControlError::InvalidProposal(
                "restored physical ActorBindings require a current deployment registry".to_string(),
            ));
        }
        if let Some(registry) = self.physical_entity_registry.as_ref() {
            for commitment in self.pending_recovery_commitments.values() {
                let Some(authorization) = commitment.actor_takeover() else {
                    continue;
                };
                if registry.registry_id() != authorization.registry_id()
                    || registry.revision() != authorization.registry_revision()
                    || registry
                        .entity(authorization.previous_entity_id())
                        .is_none_or(|entry| entry.node_id() != authorization.previous_node_id())
                    || registry
                        .entity(authorization.replacement_entity_id())
                        .is_none_or(|entry| entry.node_id() != authorization.replacement_node_id())
                {
                    return Err(ControlError::InvalidProposal(
                        "restored Actor takeover commitment requires its exact deployment registry"
                            .to_string(),
                    ));
                }
            }
        }
        Ok(())
    }

    /// Returns the current physical entity registry snapshot, when composition installed one.
    pub const fn physical_entity_registry(
        &self,
    ) -> Option<&domain::PhysicalEntityRegistrySnapshot> {
        self.physical_entity_registry.as_ref()
    }

    /// Returns the Node currently routing one physical entity.
    pub fn physical_entity_node(&self, entity_id: &domain::PhysicalEntityId) -> Option<&NodeId> {
        self.physical_entity_registry
            .as_ref()?
            .entity(entity_id)
            .map(domain::PhysicalEntityRegistration::node_id)
    }

    /// Registers one mission's binding semantics extracted from its accepted plan.
    ///
    /// Idempotent per mission; re-registering identical semantics is a no-op and
    /// conflicting re-registration is rejected because a mission's binding
    /// contract is immutable once accepted.
    pub fn register_mission_binding_semantics(
        &mut self,
        mission_id: domain::MissionId,
        semantics: domain::MissionBindingSemantics,
    ) -> Result<(), ControlError> {
        if let Some(existing) = self.mission_binding_semantics.get(&mission_id) {
            if *existing == semantics {
                return Ok(());
            }
            return Err(ControlError::InvalidProposal(format!(
                "mission {mission_id} binding semantics conflict with the accepted plan"
            )));
        }
        self.mission_binding_semantics.insert(mission_id, semantics);
        Ok(())
    }

    /// Replaces binding semantics while a validated plan revision creates its successor Group.
    ///
    /// The revision path checks completed-task continuity and stale Actor cleanup before calling
    /// this method. Ordinary Group creation must continue to use the immutable registration above.
    pub(crate) fn replace_mission_binding_semantics_for_revision(
        &mut self,
        mission_id: domain::MissionId,
        semantics: domain::MissionBindingSemantics,
    ) {
        self.mission_binding_semantics.insert(mission_id, semantics);
    }

    /// Returns the registry node a not-yet-bound actor is grounded to.
    ///
    /// Grounding is the strongest pre-binding authority after an existing
    /// binding: the actor can only ever be matched to the node its deployment
    /// entity currently provides.
    pub(crate) fn grounded_actor_node(
        &self,
        mission_id: &MissionId,
        actor_id: &ActorId,
    ) -> Option<NodeId> {
        let semantics = self.mission_binding_semantics.get(mission_id)?;
        let entity_id = semantics.grounding(actor_id)?;
        self.physical_entity_registry
            .as_ref()?
            .entity(entity_id)
            .map(domain::PhysicalEntityRegistration::node_id)
            .cloned()
    }

    /// Removes candidate nodes occupied by an actor's distinct-occupancy peers.
    ///
    /// Returns the explicit unsatisfiable error naming the blocking peer when
    /// the filter empties the candidate set, so callers surface the real
    /// cardinality conflict instead of a generic no-candidate failure.
    pub(crate) fn retain_distinct_binding_candidates(
        &self,
        mission_id: &MissionId,
        context_id: &CoordinationContextId,
        actor_id: &ActorId,
        node_ids: &mut Vec<NodeId>,
    ) -> Result<(), ControlError> {
        let Some(semantics) = self.mission_binding_semantics.get(mission_id) else {
            return Ok(());
        };
        let peers = semantics.distinct_peers(context_id, actor_id);
        if peers.is_empty() {
            return Ok(());
        }
        let mut occupied: BTreeMap<PhysicalEntityId, ActorId> = BTreeMap::new();
        for peer in &peers {
            if let Some(binding) = self.actor_bindings.get(&(mission_id.clone(), peer.clone()))
                && let Some(entity_id) = binding.physical_entity_id()
            {
                occupied.insert(entity_id.clone(), peer.clone());
            }
        }
        if occupied.is_empty() {
            return Ok(());
        }
        let Some(registry) = &self.physical_entity_registry else {
            return Err(ControlError::InvalidProposal(
                "physical entity registry is not installed".to_string(),
            ));
        };
        node_ids.retain(|node_id| {
            registry
                .entity_for_node(node_id)
                .is_some_and(|registration| !occupied.contains_key(registration.entity_id()))
        });
        if node_ids.is_empty() {
            let (physical_entity_id, occupied_by_actor) = occupied.pop_first().expect("nonempty");
            return Err(ControlError::DistinctBindingUnsatisfiable {
                mission_id: mission_id.clone(),
                actor_id: actor_id.clone(),
                occupied_by_actor,
                physical_entity_id,
            });
        }
        Ok(())
    }

    /// Returns one mission's registered binding semantics.
    pub fn mission_binding_semantics(
        &self,
        mission_id: &MissionId,
    ) -> Option<&domain::MissionBindingSemantics> {
        self.mission_binding_semantics.get(mission_id)
    }

    /// Installs an idempotent deployment placement constraint for one mission actor.
    ///
    /// The node is intentionally not required to be registered yet, because startup configuration
    /// commonly loads before Node sessions connect. Matching will return an explicit unsatisfied
    /// constraint until the node is registered, healthy, leased, and otherwise eligible.
    pub fn set_actor_node_constraint(
        &mut self,
        mission_id: MissionId,
        actor_id: ActorId,
        node_id: NodeId,
    ) -> Result<(), ControlError> {
        let key = (mission_id.clone(), actor_id.clone());
        if let Some(binding) = self.actor_bindings.get(&key)
            && binding.node_id() != &node_id
        {
            return Err(ControlError::InvalidProposal(
                "actor placement conflicts with committed actor binding".to_string(),
            ));
        }
        if self
            .actor_candidate_restrictions
            .get(&key)
            .is_some_and(|restriction| !restriction.allowed_nodes.contains(&node_id))
        {
            return Err(ControlError::InvalidProposal(
                "actor placement conflicts with deployment candidate restriction".to_string(),
            ));
        }
        if let Some(existing) = self.actor_node_constraints.get(&key) {
            if existing.node_id() != &node_id {
                return Err(ControlError::InvalidProposal(
                    "mission actor already has a different placement constraint".to_string(),
                ));
            }
            return Ok(());
        }
        self.actor_node_constraints
            .insert(key, ActorNodeConstraint::new(mission_id, actor_id, node_id));
        Ok(())
    }

    /// Returns the deployment placement constraint for one mission actor, if configured.
    pub fn actor_node_constraint(
        &self,
        mission_id: &MissionId,
        actor_id: &ActorId,
    ) -> Option<&ActorNodeConstraint> {
        self.actor_node_constraints
            .get(&(mission_id.clone(), actor_id.clone()))
    }

    /// Returns all deployment placement constraints in stable Mission/Actor order.
    pub fn actor_node_constraints(&self) -> impl Iterator<Item = &ActorNodeConstraint> {
        self.actor_node_constraints.values()
    }

    /// Installs an idempotent deployment candidate filter before Actor binding.
    pub fn set_actor_candidate_restriction(
        &mut self,
        mission_id: MissionId,
        actor_id: ActorId,
        allowed_nodes: BTreeSet<NodeId>,
        evidence_digest: String,
    ) -> Result<(), ControlError> {
        if allowed_nodes.is_empty() || !valid_evidence_digest(&evidence_digest) {
            return Err(ControlError::InvalidProposal(
                "actor candidate restriction is empty or lacks a valid evidence digest".to_string(),
            ));
        }
        let key = (mission_id.clone(), actor_id.clone());
        if self
            .actor_bindings
            .get(&key)
            .is_some_and(|binding| !allowed_nodes.contains(binding.node_id()))
            || self
                .actor_node_constraints
                .get(&key)
                .is_some_and(|placement| !allowed_nodes.contains(placement.node_id()))
        {
            return Err(ControlError::InvalidProposal(
                "actor candidate restriction conflicts with binding or placement".to_string(),
            ));
        }
        let restriction = ActorCandidateRestriction {
            mission_id,
            actor_id,
            allowed_nodes,
            evidence_digest,
        };
        if let Some(existing) = self.actor_candidate_restrictions.get(&key) {
            if existing != &restriction {
                return Err(ControlError::InvalidProposal(
                    "mission actor already has a different candidate restriction".to_string(),
                ));
            }
            return Ok(());
        }
        self.actor_candidate_restrictions.insert(key, restriction);
        Ok(())
    }

    /// Returns the deployment's permitted Node set for one logical Actor.
    pub fn actor_candidate_restriction(
        &self,
        mission_id: &MissionId,
        actor_id: &ActorId,
    ) -> Option<&ActorCandidateRestriction> {
        self.actor_candidate_restrictions
            .get(&(mission_id.clone(), actor_id.clone()))
    }

    /// Enumerates durable deployment candidate restrictions in Mission/Actor order.
    pub fn actor_candidate_restrictions(&self) -> impl Iterator<Item = &ActorCandidateRestriction> {
        self.actor_candidate_restrictions.values()
    }

    /// Returns the node currently authorized to realize one Mission actor.
    ///
    /// A committed Actor binding is authoritative after first use. Before that point, an explicit
    /// deployment placement constraint limits initial matching and recovery without itself creating
    /// a binding.
    pub(crate) fn actor_authority_node(
        &self,
        mission_id: &MissionId,
        actor_id: &ActorId,
    ) -> Option<NodeId> {
        self.actor_binding(mission_id, actor_id)
            .map(ActorBinding::node_id)
            .cloned()
            .or_else(|| self.grounded_actor_node(mission_id, actor_id))
            .or_else(|| {
                self.actor_node_constraint(mission_id, actor_id)
                    .map(ActorNodeConstraint::node_id)
                    .cloned()
            })
    }

    /// Returns the current lease authority for one node.
    pub fn node_lease(&self, node_id: &NodeId) -> Option<&NodeLease> {
        self.leases.get(node_id)
    }

    /// Returns all current Execution Group identities in deterministic order.
    pub fn group_ids(&self) -> Vec<ExecutionGroupId> {
        self.groups.keys().cloned().collect()
    }
}

#[cfg(test)]
mod tests;

#[cfg(test)]
mod checkpoint_tests {
    use super::*;

    /// The versioned Control checkpoint remains JSON-compatible with typed resource map keys.
    #[test]
    fn checkpoint_round_trips_typed_resource_keys() {
        let mut control = ControlPlane::new();
        control.reservations.insert(
            ResourceId::new("space-a").expect("resource id valid"),
            Reservation {
                topology: None,
                task_ref: TaskRef::new(
                    MissionId::new("mission-a").expect("mission id valid"),
                    domain::TaskId::new("task-a").expect("task id valid"),
                ),
                role_id: RoleId::new("role-a").expect("role id valid"),
                group_id: None,
                scope: domain::ResourceBindingScope::Task,
                owner: domain::AllocationOwner::Task(TaskRef::new(
                    MissionId::new("mission-a").expect("mission id valid"),
                    domain::TaskId::new("task-a").expect("task id valid"),
                )),
            },
        );
        let json = serde_json::to_string(&control.checkpoint()).expect("checkpoint serializes");
        let decoded: ControlCheckpoint =
            serde_json::from_str(&json).expect("checkpoint deserializes");
        assert!(ControlPlane::restore(decoded).is_ok());
    }
}
