//! Reconciliation assessment and recovery authority transitions.

use super::model::{
    ActorTakeoverAuthorization, CommittedRecoveryAssignment, ReconciliationAssessment,
    RecoveryAssignmentProposal, RecoveryCandidateSet, RecoveryOutcome, RoleRecoveryNeed,
    recovery_commitment_key, recovery_role, validate_recovery_resources,
};
use crate::{
    ControlError, ControlPlane, GroupLifecycle, coordination::Reservation, valid_evidence_digest,
};
use domain::{
    CorrelationId, EventPayload, ExecutionGroupId, MissionPlan, NodeId, OperationRef, ResourceId,
    RoleId, TaskRequirement, TimestampMs,
};
use ports::{EventSink, SharedNodeStateReader};
use std::collections::BTreeMap;

impl ControlPlane {
    /// Validates a one-shot cross-entity takeover for one already unbound Actor role.
    ///
    /// This does not match, reserve or rebind anything. A grounded Mission Actor cannot migrate,
    /// and a deployment placement constraint remains authoritative. The caller must separately
    /// retain current-attempt stop proof through the stopped-recovery path.
    #[allow(clippy::too_many_arguments)]
    pub fn authorize_actor_takeover(
        &self,
        need: &RoleRecoveryNeed,
        requirement: &TaskRequirement,
        previous_entity_id: domain::PhysicalEntityId,
        replacement_entity_id: domain::PhysicalEntityId,
        evidence_digest: String,
    ) -> Result<ActorTakeoverAuthorization, ControlError> {
        let group = self
            .groups
            .get(need.group_id())
            .ok_or_else(|| ControlError::UnknownGroup(need.group_id().clone()))?;
        if group.lifecycle != GroupLifecycle::Blocked
            || group
                .recovery_unbound_role(need.task_ref(), need.role_id())
                .is_none_or(|owner| &owner.previous_node_id != need.current_node_id())
        {
            return Err(ControlError::InvalidProposal(
                "Actor takeover requires the exact blocked unbound role".into(),
            ));
        }
        if requirement.task_ref() != need.task_ref() {
            return Err(ControlError::InvalidProposal(
                "takeover Task does not match recovery need".into(),
            ));
        }
        self.preview_actor_takeover(
            need.group_id(),
            requirement,
            need.role_id(),
            need.current_node_id(),
            previous_entity_id,
            replacement_entity_id,
            evidence_digest,
        )
        .map(ActorTakeoverAuthorization)
    }

    /// Resolves immutable routing before requesting a stop. Only a blocked unbound role can use it.
    #[allow(clippy::too_many_arguments)]
    pub fn preview_actor_takeover(
        &self,
        group_id: &ExecutionGroupId,
        requirement: &TaskRequirement,
        role_id: &RoleId,
        previous_node_id: &NodeId,
        previous_entity_id: domain::PhysicalEntityId,
        replacement_entity_id: domain::PhysicalEntityId,
        evidence_digest: String,
    ) -> Result<domain::ActorTakeoverTarget, ControlError> {
        if previous_entity_id == replacement_entity_id || !valid_evidence_digest(&evidence_digest) {
            return Err(ControlError::InvalidProposal(
                "Actor takeover requires distinct entities and a canonical evidence digest".into(),
            ));
        }
        let group = self
            .groups
            .get(group_id)
            .ok_or_else(|| ControlError::UnknownGroup(group_id.clone()))?;
        let role = recovery_role(group, requirement, requirement.task_ref(), role_id)?;
        let actor_id = role.actor_id().ok_or_else(|| {
            ControlError::InvalidProposal("Actor takeover requires an Actor-bound role".into())
        })?;
        let binding = self
            .actor_binding(requirement.mission_id(), actor_id)
            .ok_or_else(|| {
                ControlError::InvalidProposal(
                    "Actor takeover requires an existing ActorBinding".into(),
                )
            })?;
        if group.task_executions().any(|task| {
            matches!(
                task.lifecycle(),
                domain::TaskExecutionLifecycle::Ready
                    | domain::TaskExecutionLifecycle::Active
                    | domain::TaskExecutionLifecycle::Blocked
            ) && task.assignments().iter().any(|assignment| {
                (task.task_ref() != requirement.task_ref() || assignment.role_id() != role_id)
                    && group
                        .role_requirement(task.task_ref(), assignment.role_id())
                        .and_then(|r| r.actor_id())
                        == Some(actor_id)
            })
        }) {
            return Err(ControlError::InvalidProposal(
                "another live Role still holds the same Mission Actor".into(),
            ));
        }
        if binding.node_id() != previous_node_id {
            return Err(ControlError::InvalidProposal(
                "Actor takeover source differs from the current ActorBinding".into(),
            ));
        }
        if self
            .mission_binding_semantics
            .get(requirement.mission_id())
            .and_then(|semantics| semantics.grounding(actor_id))
            .is_some()
        {
            return Err(ControlError::InvalidProposal(
                "a Mission Actor grounded to one entity cannot migrate".into(),
            ));
        }
        let registry = self.physical_entity_registry.as_ref().ok_or_else(|| {
            ControlError::InvalidProposal(
                "Actor takeover requires a current physical registry".into(),
            )
        })?;
        let previous = registry.entity(&previous_entity_id).ok_or_else(|| {
            ControlError::InvalidProposal("takeover source entity is not registered".into())
        })?;
        let replacement = registry.entity(&replacement_entity_id).ok_or_else(|| {
            ControlError::InvalidProposal("takeover replacement entity is not registered".into())
        })?;
        if previous.node_id() != previous_node_id
            || binding
                .physical_entity_id()
                .is_some_and(|entity| entity != &previous_entity_id)
        {
            return Err(ControlError::InvalidProposal(
                "takeover source entity does not match Actor authority".into(),
            ));
        }
        if self
            .actor_node_constraint(requirement.mission_id(), actor_id)
            .is_some()
        {
            return Err(ControlError::InvalidProposal(
                "fixed Actor placement must be replaced by an explicit candidate restriction before takeover".into(),
            ));
        }
        if self
            .actor_candidate_restriction(requirement.mission_id(), actor_id)
            .is_some_and(|restriction| !restriction.allowed_nodes().contains(replacement.node_id()))
        {
            return Err(ControlError::InvalidProposal(
                "takeover replacement violates the admitted Actor candidate restriction".into(),
            ));
        }
        if self
            .actor_bindings
            .iter()
            .any(|((mission_id, other_actor), other)| {
                mission_id == requirement.mission_id()
                    && other_actor != actor_id
                    && (other.physical_entity_id() == Some(&replacement_entity_id)
                        || other.node_id() == replacement.node_id())
            })
        {
            return Err(ControlError::InvalidProposal(
                "takeover replacement is already authoritative for another Mission Actor".into(),
            ));
        }
        Ok(domain::ActorTakeoverTarget {
            group_id: group_id.clone(),
            task_ref: requirement.task_ref().clone(),
            role_id: role_id.clone(),
            actor_id: actor_id.clone(),
            previous_node_id: previous_node_id.clone(),
            previous_entity_id,
            replacement_node_id: replacement.node_id().clone(),
            replacement_entity_id,
            registry_id: registry.registry_id().clone(),
            registry_revision: registry.revision(),
            evidence_digest,
        })
    }

    /// Checks a standby's current tenant, Role, declarations and operation before requesting stop.
    pub fn actor_takeover_standby_ready<S: SharedNodeStateReader>(
        &self,
        state: &S,
        target: &domain::ActorTakeoverTarget,
        role: &domain::RoleRequirement,
        operation: &OperationRef,
        now: TimestampMs,
    ) -> bool {
        let node = &target.replacement_node_id;
        self.node_tenant_allowed(target.task_ref.mission_id(), node)
            && self.node_is_eligible_for_role_operation(state, node, role, operation, now)
            && state.node(node).is_some_and(|snapshot| {
                let registration = snapshot.registration();
                registration
                    .execution_recovery_support(operation)
                    .is_some_and(|support| support.support.supports_role_retry())
                    && role.resource_requirements().iter().all(|demand| {
                        registration.resources().iter().any(|r| {
                            r.kind() == demand.kind()
                                && r.capacity() >= demand.units()
                                && r.allocation_mode() == demand.allocation_mode()
                                && r.resource_class() == demand.resource_class()
                        })
                    })
            })
    }

    /// Revalidates one takeover against current Control and deployment authority.
    fn validate_actor_takeover(
        &self,
        need: &RoleRecoveryNeed,
        requirement: &TaskRequirement,
        authorization: &ActorTakeoverAuthorization,
    ) -> Result<(), ControlError> {
        let current = self.authorize_actor_takeover(
            need,
            requirement,
            authorization.previous_entity_id().clone(),
            authorization.replacement_entity_id().clone(),
            authorization.evidence_digest().to_owned(),
        )?;
        if current != *authorization {
            return Err(ControlError::InvalidProposal(
                "Actor takeover authority or physical registry changed".into(),
            ));
        }
        Ok(())
    }
    /// Returns every Control-owned unbound recovery need in deterministic Group/Task/Role order.
    pub fn pending_role_recoveries(&self) -> Vec<RoleRecoveryNeed> {
        let mut pending = Vec::new();
        for group in self
            .groups
            .values()
            .filter(|group| group.lifecycle == GroupLifecycle::Blocked)
        {
            pending.extend(group.unbound_roles.iter().map(|(role_id, unbound)| {
                RoleRecoveryNeed::new(
                    group.group_id.clone(),
                    group.task_ref.clone(),
                    role_id.clone(),
                    unbound.previous_node_id.clone(),
                )
            }));
            pending.extend(group.task_unbound_roles.iter().map(
                |((task_ref, role_id), unbound)| {
                    RoleRecoveryNeed::new(
                        group.group_id.clone(),
                        task_ref.clone(),
                        role_id.clone(),
                        unbound.previous_node_id.clone(),
                    )
                },
            ));
        }
        pending
    }

    /// Returns the authoritative pending commitment for one Group role, if present.
    pub fn pending_recovery_commitment(
        &self,
        group_id: &ExecutionGroupId,
        role_id: &RoleId,
    ) -> Option<&CommittedRecoveryAssignment> {
        self.pending_recovery_commitments
            .iter()
            .find(|((pending_group, _, pending_role), _)| {
                pending_group == group_id && pending_role == role_id
            })
            .map(|(_, commitment)| commitment)
    }

    /// Returns the authoritative pending commitment for one Group Task role.
    pub fn pending_recovery_commitment_for_task(
        &self,
        group_id: &ExecutionGroupId,
        task_ref: &domain::TaskRef,
        role_id: &RoleId,
    ) -> Option<&CommittedRecoveryAssignment> {
        self.pending_recovery_commitments
            .get(&recovery_commitment_key(group_id, task_ref, role_id))
    }

    /// Verifies that a commitment handle is the current Control-owned pending value.
    pub(crate) fn validate_pending_recovery_commitment(
        &self,
        committed: &CommittedRecoveryAssignment,
    ) -> Result<(), ControlError> {
        let pending = self
            .pending_recovery_commitment_for_task(
                committed.group_id(),
                committed.task_ref(),
                committed.role_id(),
            )
            .ok_or_else(|| ControlError::PendingRecoveryCommitmentNotFound {
                group_id: committed.group_id().clone(),
                role_id: committed.role_id().clone(),
            })?;
        if pending != committed {
            return Err(ControlError::PendingRecoveryCommitmentMismatch {
                group_id: committed.group_id().clone(),
                role_id: committed.role_id().clone(),
            });
        }
        Ok(())
    }

    /// Verifies that every committed resource remains owned by its Group and role.
    pub(crate) fn validate_recovery_commitment_reservations(
        &self,
        committed: &CommittedRecoveryAssignment,
    ) -> Result<(), ControlError> {
        for resource_id in committed.committed_resource_ids() {
            let reservation = self
                .binding_reservation(
                    resource_id,
                    committed.group_id(),
                    committed.task_ref(),
                    committed.role_id(),
                )
                .ok_or_else(|| {
                    ControlError::InvalidProposal(format!(
                        "pending recovery resource {resource_id} has no reservation"
                    ))
                })?;
            if reservation.task_ref != *committed.task_ref()
                || reservation.role_id != *committed.role_id()
                || reservation.group_id.as_ref() != Some(committed.group_id())
            {
                return Err(ControlError::InvalidProposal(format!(
                    "resource {resource_id} is not owned by the pending recovery commitment"
                )));
            }
        }
        Ok(())
    }

    /// Compares one active Group's desired assignments with current Shared Node State.
    pub fn assess_group<S: SharedNodeStateReader, E: EventSink>(
        &self,
        state: &S,
        group_id: &ExecutionGroupId,
        requirement: &TaskRequirement,
        timestamp: TimestampMs,
        correlation_id: &CorrelationId,
        events: &mut E,
    ) -> Result<ReconciliationAssessment, ControlError> {
        self.assess_group_with_operations(
            state,
            group_id,
            requirement,
            &BTreeMap::new(),
            timestamp,
            correlation_id,
            events,
        )
    }

    /// Compares a normalized Mission Group against both capability and operation support facts.
    #[allow(clippy::too_many_arguments)]
    pub fn assess_group_for_mission<S: SharedNodeStateReader, E: EventSink>(
        &self,
        state: &S,
        mission: &MissionPlan,
        group_id: &ExecutionGroupId,
        requirement: &TaskRequirement,
        timestamp: TimestampMs,
        correlation_id: &CorrelationId,
        events: &mut E,
    ) -> Result<ReconciliationAssessment, ControlError> {
        let task = mission
            .task_graph()
            .tasks()
            .iter()
            .find(|task| task.requirement().task_ref() == requirement.task_ref())
            .ok_or_else(|| {
                ControlError::InvalidProposal(
                    "reconciliation Task is absent from the accepted MissionPlan".to_string(),
                )
            })?;
        self.assess_group_with_operations(
            state,
            group_id,
            requirement,
            task.execution_intents(),
            timestamp,
            correlation_id,
            events,
        )
    }

    /// Applies one assessment implementation with optional normalized role-operation evidence.
    #[allow(clippy::too_many_arguments)]
    fn assess_group_with_operations<S: SharedNodeStateReader, E: EventSink>(
        &self,
        state: &S,
        group_id: &ExecutionGroupId,
        requirement: &TaskRequirement,
        role_operations: &BTreeMap<RoleId, domain::ExecutionIntent>,
        timestamp: TimestampMs,
        correlation_id: &CorrelationId,
        events: &mut E,
    ) -> Result<ReconciliationAssessment, ControlError> {
        let group = self
            .groups
            .get(group_id)
            .ok_or_else(|| ControlError::UnknownGroup(group_id.clone()))?;
        if !matches!(
            group.lifecycle,
            GroupLifecycle::Bound | GroupLifecycle::Active | GroupLifecycle::Adapted
        ) {
            return Err(ControlError::InvalidLifecycle(group.lifecycle));
        }
        if group.task_ref != *requirement.task_ref()
            && group.task_execution(requirement.task_ref()).is_none()
        {
            return Err(ControlError::InvalidProposal(
                "reconciliation requirement belongs to another task".to_string(),
            ));
        }

        let mut unavailable = Vec::new();
        let assignments = group
            .task_execution(requirement.task_ref())
            .map(|execution| execution.assignments())
            .unwrap_or_else(|| group.assignments.as_slice());
        for assignment in assignments {
            let role = recovery_role(
                group,
                requirement,
                requirement.task_ref(),
                assignment.role_id(),
            )?;
            let eligible = role_operations.get(assignment.role_id()).map_or_else(
                || self.node_is_eligible_for_role(state, assignment.node_id(), &role, timestamp),
                |intent| {
                    self.node_is_eligible_for_role_operation(
                        state,
                        assignment.node_id(),
                        &role,
                        intent.operation(),
                        timestamp,
                    )
                },
            );
            if !eligible {
                unavailable.push((assignment.role_id().clone(), assignment.node_id().clone()));
            }
        }

        match unavailable.as_slice() {
            [] => Ok(ReconciliationAssessment::NoAction),
            [(role_id, node_id)] => {
                let need = RoleRecoveryNeed::new(
                    group_id.clone(),
                    requirement.task_ref().clone(),
                    role_id.clone(),
                    node_id.clone(),
                );
                events.append(
                    timestamp,
                    correlation_id,
                    None,
                    EventPayload::ReconciliationRoleRecoveryRequired {
                        group_id: group_id.clone(),
                        task_ref: requirement.task_ref().clone(),
                        role_id: role_id.clone(),
                        node_id: node_id.clone(),
                    },
                );
                Ok(ReconciliationAssessment::RoleRecoveryRequired(need))
            }
            _ => Err(ControlError::InvalidProposal(
                "multiple unavailable assigned roles are outside reconciliation slice v0.1"
                    .to_string(),
            )),
        }
    }

    /// Blocks the assessed Group and partially releases only the affected role binding.
    pub fn begin_role_recovery<E: EventSink>(
        &mut self,
        need: &RoleRecoveryNeed,
        timestamp: TimestampMs,
        correlation_id: &CorrelationId,
        events: &mut E,
    ) -> Result<RecoveryOutcome, ControlError> {
        self.validate_role_recovery_release(need)?;
        let group = self
            .groups
            .get(need.group_id())
            .ok_or_else(|| ControlError::UnknownGroup(need.group_id().clone()))?;
        if !matches!(
            group.lifecycle,
            GroupLifecycle::Bound | GroupLifecycle::Active | GroupLifecycle::Adapted
        ) {
            return Err(ControlError::InvalidLifecycle(group.lifecycle));
        }
        let assignments = group
            .task_execution(need.task_ref())
            .map(|execution| execution.assignments())
            .unwrap_or_else(|| group.assignments.as_slice());
        if (group.task_ref != *need.task_ref() && group.task_execution(need.task_ref()).is_none())
            || !assignments.iter().any(|assignment| {
                assignment.role_id() == need.role_id()
                    && assignment.node_id() == need.current_node_id()
            })
        {
            return Err(ControlError::InvalidProposal(
                "recovery need no longer matches the active group assignment".to_string(),
            ));
        }
        let task_scoped = group.task_execution(need.task_ref()).is_some();

        self.block_group(
            need.group_id(),
            format!(
                "assigned node {} is unavailable for role {}",
                need.current_node_id(),
                need.role_id()
            ),
            timestamp,
            correlation_id,
            events,
        )?;
        if task_scoped {
            self.release_task_role_binding(
                need.group_id(),
                need.task_ref(),
                need.role_id(),
                timestamp,
                correlation_id,
                events,
            )?;
        } else {
            self.release_role_binding(
                need.group_id(),
                need.role_id(),
                timestamp,
                correlation_id,
                events,
            )?;
        }
        Ok(RecoveryOutcome::Pending {
            group_id: need.group_id().clone(),
            task_ref: need.task_ref().clone(),
            role_id: need.role_id().clone(),
        })
    }

    /// Checks exact released-slot ownership and release support before any Group or event mutation.
    ///
    /// This repeats no policy selection: it applies the existing release contract before the
    /// aggregate Blocked transition, including the prohibition on Task-local Context release.
    fn validate_role_recovery_release(&self, need: &RoleRecoveryNeed) -> Result<(), ControlError> {
        let group = self
            .groups
            .get(need.group_id())
            .ok_or_else(|| ControlError::UnknownGroup(need.group_id().clone()))?;
        if !matches!(
            group.lifecycle,
            GroupLifecycle::Bound | GroupLifecycle::Active | GroupLifecycle::Adapted
        ) {
            return Err(ControlError::InvalidLifecycle(group.lifecycle));
        }
        let (assignments, task_scoped) =
            if let Some(execution) = group.task_execution(need.task_ref()) {
                (execution.assignments(), true)
            } else if group.task_executions.is_empty() && group.task_ref == *need.task_ref() {
                (group.assignments.as_slice(), false)
            } else {
                return Err(ControlError::InvalidProposal(
                    "recovery Task is not registered in this Group".into(),
                ));
            };
        let assignment = assignments
            .iter()
            .find(|assignment| {
                assignment.role_id() == need.role_id()
                    && assignment.node_id() == need.current_node_id()
            })
            .ok_or_else(|| {
                ControlError::InvalidProposal(
                    "recovery need no longer matches the active group assignment".into(),
                )
            })?;
        for resource_id in assignment.resource_ids() {
            let reservation = self
                .binding_reservation(
                    resource_id,
                    need.group_id(),
                    need.task_ref(),
                    need.role_id(),
                )
                .ok_or_else(|| {
                    ControlError::InvalidProposal(format!(
                        "recovery binding {resource_id} has no reservation"
                    ))
                })?;
            if reservation.task_ref != *need.task_ref()
                || reservation.role_id != *need.role_id()
                || reservation.group_id.as_ref() != Some(need.group_id())
            {
                return Err(ControlError::InvalidProposal(format!(
                    "recovery does not own reservation {resource_id}"
                )));
            }
            if task_scoped && reservation.scope == domain::ResourceBindingScope::Context {
                return Err(ControlError::InvalidProposal(
                    "Context-scoped role bindings must end with their Context before recovery release".into(),
                ));
            }
        }
        Ok(())
    }

    /// Partially releases the exact binding after the composition proves physical stop or fencing.
    ///
    /// Unlike [`Self::assess_group`], this transition does not infer ambiguity from Node health.
    /// Runtime Unknown or a Cancel receipt is insufficient. The caller must prove actual stop or
    /// physical fencing; Control still verifies current ownership and performs
    /// the only authoritative partial release before returning the durable pending need.
    #[allow(clippy::too_many_arguments)]
    pub fn begin_execution_recovery<E: EventSink>(
        &mut self,
        group_id: &ExecutionGroupId,
        task_ref: &domain::TaskRef,
        role_id: &RoleId,
        current_node_id: &NodeId,
        timestamp: TimestampMs,
        correlation_id: &CorrelationId,
        events: &mut E,
    ) -> Result<RoleRecoveryNeed, ControlError> {
        let need = RoleRecoveryNeed::new(
            group_id.clone(),
            task_ref.clone(),
            role_id.clone(),
            current_node_id.clone(),
        );
        self.validate_role_recovery_release(&need)?;
        events.append(
            timestamp,
            correlation_id,
            None,
            EventPayload::ReconciliationRoleRecoveryRequired {
                group_id: group_id.clone(),
                task_ref: task_ref.clone(),
                role_id: role_id.clone(),
                node_id: current_node_id.clone(),
            },
        );
        self.begin_role_recovery(&need, timestamp, correlation_id, events)?;
        Ok(need)
    }

    /// Matches only the unbound recovery role against current Control eligibility.
    pub fn match_recovery_candidates<S: SharedNodeStateReader, E: EventSink>(
        &self,
        state: &S,
        need: &RoleRecoveryNeed,
        requirement: &TaskRequirement,
        timestamp: TimestampMs,
        correlation_id: &CorrelationId,
        events: &mut E,
    ) -> Result<RecoveryCandidateSet, ControlError> {
        self.match_recovery_candidates_with_operation(
            state,
            need,
            requirement,
            None,
            false,
            None,
            timestamp,
            correlation_id,
            events,
        )
    }

    /// Matches one recovery role against capability facts and its exact semantic operation.
    #[allow(clippy::too_many_arguments)]
    pub fn match_recovery_candidates_for_operation<S: SharedNodeStateReader, E: EventSink>(
        &self,
        state: &S,
        need: &RoleRecoveryNeed,
        requirement: &TaskRequirement,
        operation: &OperationRef,
        timestamp: TimestampMs,
        correlation_id: &CorrelationId,
        events: &mut E,
    ) -> Result<RecoveryCandidateSet, ControlError> {
        self.match_recovery_candidates_with_operation(
            state,
            need,
            requirement,
            Some(operation),
            false,
            None,
            timestamp,
            correlation_id,
            events,
        )
    }

    /// Retains an eligible stopped owner without migrating an Actor or weakening resource checks.
    ///
    /// The application must validate current-attempt physical-stop proof and explicit repeat/time
    /// authorization before calling this API and again before Rebind or dispatch. This method only
    /// computes candidates; it grants neither execution authorization nor a resource commitment.
    #[allow(clippy::too_many_arguments)]
    pub fn match_stopped_recovery_candidates_for_operation<
        S: SharedNodeStateReader,
        E: EventSink,
    >(
        &self,
        state: &S,
        need: &RoleRecoveryNeed,
        requirement: &TaskRequirement,
        operation: &OperationRef,
        timestamp: TimestampMs,
        correlation_id: &CorrelationId,
        events: &mut E,
    ) -> Result<RecoveryCandidateSet, ControlError> {
        self.match_recovery_candidates_with_operation(
            state,
            need,
            requirement,
            Some(operation),
            true,
            None,
            timestamp,
            correlation_id,
            events,
        )
    }

    /// Matches only the explicitly authorized standby entity after confirmed stop.
    #[allow(clippy::too_many_arguments)]
    pub fn match_stopped_actor_takeover_candidates_for_operation<
        S: SharedNodeStateReader,
        E: EventSink,
    >(
        &self,
        state: &S,
        need: &RoleRecoveryNeed,
        requirement: &TaskRequirement,
        operation: &OperationRef,
        authorization: &ActorTakeoverAuthorization,
        timestamp: TimestampMs,
        correlation_id: &CorrelationId,
        events: &mut E,
    ) -> Result<RecoveryCandidateSet, ControlError> {
        self.validate_actor_takeover(need, requirement, authorization)?;
        self.match_recovery_candidates_with_operation(
            state,
            need,
            requirement,
            Some(operation),
            true,
            Some(authorization),
            timestamp,
            correlation_id,
            events,
        )
    }

    /// Applies role-scoped matching with an optional compatibility operation constraint.
    #[allow(clippy::too_many_arguments)]
    fn match_recovery_candidates_with_operation<S: SharedNodeStateReader, E: EventSink>(
        &self,
        state: &S,
        need: &RoleRecoveryNeed,
        requirement: &TaskRequirement,
        operation: Option<&OperationRef>,
        stopped_owner_allowed: bool,
        actor_takeover: Option<&ActorTakeoverAuthorization>,
        timestamp: TimestampMs,
        correlation_id: &CorrelationId,
        events: &mut E,
    ) -> Result<RecoveryCandidateSet, ControlError> {
        let group = self
            .groups
            .get(need.group_id())
            .ok_or_else(|| ControlError::UnknownGroup(need.group_id().clone()))?;
        let role = recovery_role(group, requirement, need.task_ref(), need.role_id())?;
        if group.lifecycle != GroupLifecycle::Blocked {
            return Err(ControlError::InvalidLifecycle(group.lifecycle));
        }
        let previous_node = group
            .recovery_unbound_role(need.task_ref(), need.role_id())
            .map(|binding| binding.previous_node_id.clone())
            .ok_or_else(|| {
                ControlError::InvalidProposal("recovery role is not unbound".to_string())
            })?;
        if previous_node != *need.current_node_id() {
            return Err(ControlError::InvalidProposal(
                "recovery need no longer matches the blocked group role".to_string(),
            ));
        }

        let actor_authority_node = actor_takeover
            .map(|authorization| authorization.replacement_node_id().clone())
            .or_else(|| {
                role.actor_id().and_then(|actor_id| {
                    self.actor_authority_node(requirement.mission_id(), actor_id)
                })
            });
        let actor_candidate_restriction = role.actor_id().and_then(|actor_id| {
            self.actor_candidate_restriction(requirement.mission_id(), actor_id)
        });
        let candidate_node_ids = state
            .nodes()
            .into_iter()
            .filter(|snapshot| {
                self.node_tenant_allowed(requirement.mission_id(), snapshot.node_id())
            })
            .filter(|snapshot| {
                stopped_owner_allowed || snapshot.node_id() != need.current_node_id()
            })
            .filter(|snapshot| {
                actor_authority_node
                    .as_ref()
                    .is_none_or(|node_id| snapshot.node_id() == node_id)
            })
            .filter(|snapshot| {
                actor_candidate_restriction.is_none_or(|restriction| {
                    restriction.allowed_nodes().contains(snapshot.node_id())
                })
            })
            .filter(|snapshot| {
                operation.map_or_else(
                    || self.node_is_eligible_for_role(state, snapshot.node_id(), &role, timestamp),
                    |operation| {
                        self.node_is_eligible_for_role_operation(
                            state,
                            snapshot.node_id(),
                            &role,
                            operation,
                            timestamp,
                        )
                    },
                )
            })
            .filter(|snapshot| {
                !stopped_owner_allowed
                    || operation.is_some_and(|operation| {
                        snapshot
                            .registration()
                            .execution_recovery_support(operation)
                            .is_some_and(|declaration| declaration.support.supports_role_retry())
                    })
            })
            .map(|snapshot| snapshot.node_id().clone())
            .collect::<Vec<_>>();
        let mut candidates = operation.map_or_else(
            || {
                RecoveryCandidateSet::new(
                    need.group_id().clone(),
                    need.task_ref().clone(),
                    need.role_id().clone(),
                    need.current_node_id().clone(),
                    candidate_node_ids.clone(),
                )
            },
            |operation| {
                RecoveryCandidateSet::new_with_operation(
                    need.group_id().clone(),
                    need.task_ref().clone(),
                    need.role_id().clone(),
                    need.current_node_id().clone(),
                    candidate_node_ids.clone(),
                    operation.clone(),
                )
            },
        );
        candidates.stopped_owner_allowed = stopped_owner_allowed;
        candidates.actor_takeover = actor_takeover.cloned();
        events.append(
            timestamp,
            correlation_id,
            None,
            EventPayload::RecoveryCandidatesMatched {
                group_id: need.group_id().clone(),
                task_ref: need.task_ref().clone(),
                role_id: need.role_id().clone(),
                candidate_node_ids,
            },
        );
        Ok(candidates)
    }

    /// Validates an external scheduler choice without reserving resources or binding the Group.
    #[allow(clippy::too_many_arguments)]
    pub fn propose_role_recovery<S: SharedNodeStateReader, E: EventSink>(
        &self,
        state: &S,
        candidates: &RecoveryCandidateSet,
        requirement: &TaskRequirement,
        selected_node_id: NodeId,
        replacement_resource_ids: Vec<ResourceId>,
        timestamp: TimestampMs,
        correlation_id: &CorrelationId,
        events: &mut E,
    ) -> Result<RecoveryAssignmentProposal, ControlError> {
        if !self.node_tenant_allowed(requirement.mission_id(), &selected_node_id) {
            return Err(ControlError::InvalidProposal(
                "recovery candidate belongs to another tenant".into(),
            ));
        }
        let group = self
            .groups
            .get(candidates.group_id())
            .ok_or_else(|| ControlError::UnknownGroup(candidates.group_id().clone()))?;
        let role = recovery_role(
            group,
            requirement,
            candidates.task_ref(),
            candidates.role_id(),
        )?;
        if group.lifecycle != GroupLifecycle::Blocked {
            return Err(ControlError::InvalidLifecycle(group.lifecycle));
        }
        if group
            .recovery_unbound_role(candidates.task_ref(), candidates.role_id())
            .is_none()
        {
            return Err(ControlError::InvalidProposal(
                "recovery candidates do not match the blocked group role".to_string(),
            ));
        }
        if (selected_node_id == *candidates.previous_node_id() && !candidates.stopped_owner_allowed)
            || !candidates.candidate_node_ids().contains(&selected_node_id)
        {
            return Err(ControlError::InvalidProposal(format!(
                "scheduler-selected node {selected_node_id} is not a recovery candidate"
            )));
        }
        let node = state
            .node(&selected_node_id)
            .ok_or_else(|| ControlError::UnknownNode(selected_node_id.clone()))?;
        if let Some(operation) = candidates.operation()
            && !node.registration().supports_operation(operation)
        {
            return Err(ControlError::InvalidProposal(format!(
                "replacement node {selected_node_id} no longer supports operation {operation}"
            )));
        }
        validate_recovery_resources(node, &role, &replacement_resource_ids)?;

        let mut proposal = RecoveryAssignmentProposal::new(
            candidates.group_id().clone(),
            candidates.task_ref().clone(),
            candidates.role_id().clone(),
            candidates.previous_node_id().clone(),
            selected_node_id.clone(),
            replacement_resource_ids.clone(),
            candidates.operation().cloned(),
        );
        proposal.stopped_owner_allowed = candidates.stopped_owner_allowed;
        proposal.actor_takeover = candidates.actor_takeover.clone();
        events.append(
            timestamp,
            correlation_id,
            None,
            EventPayload::RecoveryAssignmentProposed {
                group_id: candidates.group_id().clone(),
                task_ref: candidates.task_ref().clone(),
                role_id: candidates.role_id().clone(),
                replacement_node_id: selected_node_id,
                resource_ids: replacement_resource_ids,
            },
        );
        Ok(proposal)
    }

    /// Revalidates and atomically commits replacement resources to the existing Group.
    pub fn commit_role_recovery<S: SharedNodeStateReader, E: EventSink>(
        &mut self,
        state: &S,
        requirement: &TaskRequirement,
        proposal: &RecoveryAssignmentProposal,
        timestamp: TimestampMs,
        correlation_id: &CorrelationId,
        events: &mut E,
    ) -> Result<CommittedRecoveryAssignment, ControlError> {
        if !self.node_tenant_allowed(requirement.mission_id(), proposal.replacement_node_id()) {
            return Err(ControlError::InvalidProposal(
                "recovery commitment belongs to another tenant".into(),
            ));
        }
        let group = self
            .groups
            .get(proposal.group_id())
            .ok_or_else(|| ControlError::UnknownGroup(proposal.group_id().clone()))?;
        let role = recovery_role(group, requirement, proposal.task_ref(), proposal.role_id())?;
        if group.lifecycle != GroupLifecycle::Blocked {
            return Err(ControlError::InvalidLifecycle(group.lifecycle));
        }
        let previous_node = group
            .recovery_unbound_role(proposal.task_ref(), proposal.role_id())
            .map(|binding| binding.previous_node_id.clone())
            .ok_or_else(|| {
                ControlError::InvalidProposal("recovery role is not unbound".to_string())
            })?;
        if previous_node != *proposal.previous_node_id()
            || (proposal.replacement_node_id() == proposal.previous_node_id()
                && !proposal.stopped_owner_allowed)
        {
            return Err(ControlError::InvalidProposal(
                "recovery proposal no longer matches the blocked group role".to_string(),
            ));
        }
        if let Some(authorization) = proposal.actor_takeover() {
            let need = RoleRecoveryNeed::new(
                proposal.group_id().clone(),
                proposal.task_ref().clone(),
                proposal.role_id().clone(),
                proposal.previous_node_id().clone(),
            );
            self.validate_actor_takeover(&need, requirement, authorization)?;
            if proposal.replacement_node_id() != authorization.replacement_node_id() {
                return Err(ControlError::InvalidProposal(
                    "takeover proposal differs from its authorized standby".into(),
                ));
            }
        } else if let Some(actor_id) = role.actor_id()
            && let Some(authority_node) =
                self.actor_authority_node(requirement.mission_id(), actor_id)
            && proposal.replacement_node_id() != &authority_node
        {
            return Err(ControlError::InvalidProposal(format!(
                "recovery replacement {} violates actor {actor_id} authority on {authority_node}; explicit Actor rebind is required",
                proposal.replacement_node_id()
            )));
        }
        let commitment_key =
            recovery_commitment_key(proposal.group_id(), proposal.task_ref(), proposal.role_id());
        if self
            .pending_recovery_commitments
            .contains_key(&commitment_key)
        {
            return Err(ControlError::PendingRecoveryCommitmentExists {
                group_id: proposal.group_id().clone(),
                role_id: proposal.role_id().clone(),
            });
        }
        let replacement = state
            .node(proposal.replacement_node_id())
            .ok_or_else(|| ControlError::UnknownNode(proposal.replacement_node_id().clone()))?;
        if !self.node_is_eligible_for_role(state, proposal.replacement_node_id(), &role, timestamp)
        {
            return Err(ControlError::InvalidProposal(format!(
                "replacement node {} is no longer eligible for role {}",
                proposal.replacement_node_id(),
                proposal.role_id()
            )));
        }
        if let Some(operation) = proposal.operation()
            && !replacement.registration().supports_operation(operation)
        {
            return Err(ControlError::InvalidProposal(format!(
                "replacement node {} no longer supports operation {operation}",
                proposal.replacement_node_id()
            )));
        }
        if !self.decision_gates_allow(
            state,
            proposal.replacement_node_id(),
            &role,
            proposal.operation(),
            domain::DecisionKind::Rebind,
            timestamp,
        ) {
            return Err(ControlError::AssignmentUnavailable(
                "replacement State policy evidence is unavailable".into(),
            ));
        }
        if proposal.stopped_owner_allowed
            && !proposal.operation().is_some_and(|operation| {
                replacement
                    .registration()
                    .execution_recovery_support(operation)
                    .is_some_and(|declaration| declaration.support.supports_role_retry())
            })
        {
            return Err(ControlError::InvalidProposal(
                "replacement no longer declares isolated stop and context-preserving repetition"
                    .into(),
            ));
        }
        validate_recovery_resources(replacement, &role, proposal.replacement_resource_ids())?;
        for (index, resource_id) in proposal.replacement_resource_ids().iter().enumerate() {
            if role.resource_requirements()[index].allocation_mode()
                == domain::ResourceAllocationMode::Divisible
            {
                continue;
            }
            if let Some(reservation) = self
                .reservations
                .get(resource_id)
                .or_else(|| self.capacity_conflict(resource_id))
            {
                return Err(ControlError::ResourceConflict {
                    resource_id: resource_id.clone(),
                    owner_task_ref: reservation.task_ref.clone(),
                    owner_role_id: reservation.role_id.clone(),
                });
            }
            if let Some((owner_task_ref, owner_role_id)) =
                self.scheduled_resource_conflict(resource_id, proposal.task_ref())
            {
                return Err(ControlError::ResourceConflict {
                    resource_id: resource_id.clone(),
                    owner_task_ref,
                    owner_role_id,
                });
            }
        }

        let recovery_assignment = domain::RoleAssignment::new(
            proposal.role_id().clone(),
            proposal.replacement_node_id().clone(),
            proposal.replacement_resource_ids().to_vec(),
        );
        self.validate_topology_assignments(
            state,
            proposal.task_ref(),
            std::slice::from_ref(&recovery_assignment),
            timestamp,
        )?;
        let quantity = self.capacity_commit_candidate(
            state,
            proposal.group_id(),
            proposal.task_ref(),
            std::slice::from_ref(&recovery_assignment),
            timestamp,
        )?;
        let quota_demands = recovery_quota_demands(&role, proposal.replacement_resource_ids())?;
        self.validate_resource_quotas(requirement.mission_id(), &quota_demands)?;
        if let Some((ledger, quota)) = quantity {
            self.capacity_ledger = ledger;
            self.quota_ledger = quota;
            self.calendar_version = self.calendar_version.saturating_add(1);
        } else {
            self.commit_resource_quotas(requirement.mission_id(), quota_demands)?;
        }

        let mut committed = CommittedRecoveryAssignment::new_with_operation(
            proposal.group_id().clone(),
            proposal.task_ref().clone(),
            proposal.role_id().clone(),
            previous_node,
            proposal.replacement_node_id().clone(),
            proposal.replacement_resource_ids().to_vec(),
            proposal.operation().cloned(),
        );
        committed.stopped_owner_allowed = proposal.stopped_owner_allowed;
        committed.actor_takeover = proposal.actor_takeover.clone();
        for resource_id in proposal.replacement_resource_ids() {
            if self
                .capacity_ledger
                .binding(
                    resource_id,
                    proposal.group_id(),
                    proposal.task_ref(),
                    proposal.role_id(),
                )
                .is_some()
            {
                self.binding_reservation_mut(
                    resource_id,
                    proposal.group_id(),
                    proposal.task_ref(),
                    proposal.role_id(),
                )
                .expect("admitted capacity")
                .group_id = Some(proposal.group_id().clone());
                continue;
            }
            let topology = self.original_topology_reservation(
                resource_id,
                proposal.task_ref(),
                timestamp,
                false,
            );
            self.reservations.insert(
                resource_id.clone(),
                Reservation {
                    topology,
                    task_ref: proposal.task_ref().clone(),
                    role_id: proposal.role_id().clone(),
                    group_id: Some(proposal.group_id().clone()),
                    scope: domain::ResourceBindingScope::Task,
                    owner: domain::AllocationOwner::Task(proposal.task_ref().clone()),
                },
            );
        }
        self.pending_recovery_commitments
            .insert(commitment_key, committed.clone());
        events.append(
            timestamp,
            correlation_id,
            None,
            EventPayload::RecoveryAssignmentCommitted {
                group_id: proposal.group_id().clone(),
                task_ref: proposal.task_ref().clone(),
                role_id: proposal.role_id().clone(),
                replacement_node_id: proposal.replacement_node_id().clone(),
                resource_ids: proposal.replacement_resource_ids().to_vec(),
            },
        );
        Ok(committed)
    }

    /// Aborts one authoritative pending commitment and releases only its resources.
    pub fn abort_role_recovery_commitment<E: EventSink>(
        &mut self,
        committed: &CommittedRecoveryAssignment,
        timestamp: TimestampMs,
        correlation_id: &CorrelationId,
        events: &mut E,
    ) -> Result<(), ControlError> {
        self.validate_pending_recovery_commitment(committed)?;
        let group = self
            .groups
            .get(committed.group_id())
            .ok_or_else(|| ControlError::UnknownGroup(committed.group_id().clone()))?;
        if group.lifecycle != GroupLifecycle::Blocked {
            return Err(ControlError::InvalidLifecycle(group.lifecycle));
        }
        if group
            .recovery_unbound_role(committed.task_ref(), committed.role_id())
            .is_none()
        {
            return Err(ControlError::InvalidProposal(
                "pending recovery commitment does not match the blocked Group".to_string(),
            ));
        }
        self.validate_recovery_commitment_reservations(committed)?;

        for resource_id in committed.committed_resource_ids() {
            self.reservations.remove(resource_id);
            self.release_resource_quota(resource_id);
        }
        self.release_capacity_task(
            committed.group_id(),
            committed.task_ref(),
            Some(committed.role_id()),
        );
        self.pending_recovery_commitments
            .remove(&recovery_commitment_key(
                committed.group_id(),
                committed.task_ref(),
                committed.role_id(),
            ));
        events.append(
            timestamp,
            correlation_id,
            None,
            EventPayload::RecoveryAssignmentAborted {
                group_id: committed.group_id().clone(),
                task_ref: committed.task_ref().clone(),
                role_id: committed.role_id().clone(),
                replacement_node_id: committed.replacement_node_id().clone(),
                resource_ids: committed.committed_resource_ids().to_vec(),
            },
        );
        Ok(())
    }
}

/// Preserves exact original per-resource demand when a blocked Role commits replacement resources.
fn recovery_quota_demands(
    role: &domain::RoleRequirement,
    resource_ids: &[ResourceId],
) -> Result<Vec<(ResourceId, domain::ResourceKind, u32)>, ControlError> {
    if role.resource_requirements().len() != resource_ids.len() {
        return Err(ControlError::InvalidProposal(
            "recovery quota demand differs from the exact Role requirement".into(),
        ));
    }
    Ok(resource_ids
        .iter()
        .cloned()
        .zip(role.resource_requirements().iter())
        .filter(|(_, demand)| demand.allocation_mode() == domain::ResourceAllocationMode::Exclusive)
        .map(|(resource, demand)| (resource, demand.kind(), demand.units()))
        .collect())
}
