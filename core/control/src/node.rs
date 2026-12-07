//! Node admission, heartbeat/lease handling, and shared eligibility policy.

use crate::{ControlError, ControlPlane, DEFAULT_NODE_LEASE_TTL_MS, is_fresh_at};
use domain::{
    CorrelationId, EventPayload, LeaseId, NodeHealthObservation, NodeHeartbeat, NodeId, NodeLease,
    NodeLiveness, NodeLivenessObservation, NodeRegistration, NodeStateSnapshot, NodeStatus,
    RoleRequirement, TimestampMs,
};
use ports::{EventSink, SharedNodeStateReader, SharedNodeStateWriter};

/// The first failed Control eligibility check, without exposing an executor identity.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, serde::Serialize)]
#[serde(rename_all = "snake_case")]
pub enum CandidateExclusionReason {
    /// There is no registration in the supplied State view.
    RegistrationMissing,
    /// The durable Node identity is absent, revoked or expired.
    IdentityUnavailable,
    /// Explicit source/freshness/conflict/condition policy did not admit current State evidence.
    DecisionEvidenceUnavailable,
    /// Reported health does not permit scheduling.
    HealthUnschedulable,
    /// Reported health has expired at the decision's receive-relative time.
    StatusStale,
    /// Controller-observed liveness is not reachable.
    LivenessUnreachable,
    /// There is no current Control lease.
    LeaseInactive,
    /// Capability readiness, attributes or declared resource capacity do not satisfy the Role.
    RoleContractUnavailable,
    /// The exact canonical operation is not declared.
    OperationUnsupported,
    /// A deployment-owned Actor constraint excludes this candidate.
    DeploymentRestriction,
    /// This first-use candidate cannot meet the Actor's other capability requirements.
    ActorContractUnavailable,
}

impl ControlPlane {
    /// Registers one node with a generated lease and records its visibility.
    pub fn register_node<S: SharedNodeStateReader + SharedNodeStateWriter, E: EventSink>(
        &mut self,
        state: &mut S,
        registration: NodeRegistration,
        status: NodeStatus,
        timestamp: TimestampMs,
        correlation_id: &CorrelationId,
        events: &mut E,
    ) -> Result<(), ControlError> {
        let lease_id = LeaseId::new(format!("lease-{}", registration.node_id()))
            .map_err(|error| ControlError::InvalidLease(error.to_string()))?;
        let lease = NodeLease::new(
            lease_id,
            registration.node_id().clone(),
            timestamp,
            DEFAULT_NODE_LEASE_TTL_MS,
        )
        .map_err(|error| ControlError::InvalidLease(error.to_string()))?;
        self.register_node_with_lease(
            state,
            registration,
            status,
            lease,
            timestamp,
            correlation_id,
            events,
        )
    }

    /// Registers one node with an explicit lease from the Node Contract.
    #[allow(clippy::too_many_arguments)]
    pub fn register_node_with_lease<
        S: SharedNodeStateReader + SharedNodeStateWriter,
        E: EventSink,
    >(
        &mut self,
        state: &mut S,
        registration: NodeRegistration,
        status: NodeStatus,
        lease: NodeLease,
        timestamp: TimestampMs,
        correlation_id: &CorrelationId,
        events: &mut E,
    ) -> Result<(), ControlError> {
        self.register_node_with_lease_received(
            state,
            registration,
            status,
            lease,
            timestamp,
            timestamp,
            correlation_id,
            events,
        )
    }

    /// Registers a fresh lease at decision time while preserving the original reported-health receive time.
    #[allow(clippy::too_many_arguments)]
    pub fn register_node_with_lease_received<
        S: SharedNodeStateReader + SharedNodeStateWriter,
        E: EventSink,
    >(
        &mut self,
        state: &mut S,
        registration: NodeRegistration,
        status: NodeStatus,
        lease: NodeLease,
        received_at: TimestampMs,
        timestamp: TimestampMs,
        correlation_id: &CorrelationId,
        events: &mut E,
    ) -> Result<(), ControlError> {
        if received_at > timestamp {
            return Err(ControlError::InvalidLease(
                "registration receive time is after decision time".into(),
            ));
        }
        if lease.node_id() != registration.node_id() {
            return Err(ControlError::InvalidLease(
                "lease node does not match registration node".to_string(),
            ));
        }
        if !self.identity_registration_allowed(registration.node_id(), timestamp) {
            return Err(ControlError::InvalidLease(
                "Node identity is absent, revoked or expired".into(),
            ));
        }
        if !lease.is_active_at(timestamp) {
            return Err(ControlError::LeaseExpired {
                node_id: registration.node_id().clone(),
                lease_id: lease.lease_id().clone(),
            });
        }
        self.ensure_resource_identities_available(state, &registration)?;
        self.ensure_declared_capacity_covers_commitments(&registration)?;
        if let Some(current) = state.node(registration.node_id()) {
            self.ensure_committed_resources_remain_declared(current, &registration)?;
        }
        let node_id = registration.node_id().clone();
        let lease_id = lease.lease_id().clone();
        state
            .record_node(NodeStateSnapshot::new(
                registration,
                status,
                received_at,
                NodeLivenessObservation::new(NodeLiveness::Reachable, timestamp),
            ))
            .map_err(ControlError::SharedState)?;
        self.leases.insert(node_id.clone(), lease);
        self.node_sessions.remove(&node_id);
        events.append(
            timestamp,
            correlation_id,
            None,
            EventPayload::NodeRegistered { node_id, lease_id },
        );
        Ok(())
    }

    /// Replaces declarations for a current node while preserving health, liveness, and lease time.
    pub fn update_node_registration<
        S: SharedNodeStateReader + SharedNodeStateWriter,
        E: EventSink,
    >(
        &mut self,
        state: &mut S,
        registration: NodeRegistration,
        timestamp: TimestampMs,
        correlation_id: &CorrelationId,
        events: &mut E,
    ) -> Result<(), ControlError> {
        let node_id = registration.node_id().clone();
        let current = state
            .node(&node_id)
            .cloned()
            .ok_or_else(|| ControlError::UnknownNode(node_id.clone()))?;
        if !self.identity_is_eligible(&node_id, timestamp) {
            return Err(ControlError::InvalidLease(
                "Node identity is absent, revoked or expired".into(),
            ));
        }
        let lease = self
            .leases
            .get(&node_id)
            .ok_or_else(|| ControlError::UnknownNode(node_id.clone()))?;
        if !lease.is_active_at(timestamp) {
            return Err(ControlError::LeaseExpired {
                node_id,
                lease_id: lease.lease_id().clone(),
            });
        }
        self.ensure_resource_identities_available(state, &registration)?;
        self.ensure_committed_resources_remain_declared(&current, &registration)?;
        self.ensure_declared_capacity_covers_commitments(&registration)?;
        let lease_id = lease.lease_id().clone();
        state
            .record_node(NodeStateSnapshot::new(
                registration,
                current.reported_status(),
                current.reported_status_received_at(),
                current.liveness(),
            ))
            .map_err(ControlError::SharedState)?;
        events.append(
            timestamp,
            correlation_id,
            None,
            EventPayload::NodeRegistered { node_id, lease_id },
        );
        Ok(())
    }

    /// Accepts a heartbeat, refreshes its health snapshot, and renews its lease.
    pub fn accept_heartbeat<S: SharedNodeStateReader + SharedNodeStateWriter, E: EventSink>(
        &mut self,
        state: &mut S,
        heartbeat: NodeHeartbeat,
        received_at: TimestampMs,
        lease_duration_ms: u64,
        correlation_id: &CorrelationId,
        events: &mut E,
    ) -> Result<(), ControlError> {
        let lease = self
            .leases
            .get_mut(heartbeat.node_id())
            .ok_or_else(|| ControlError::UnknownNode(heartbeat.node_id().clone()))?;
        if lease.lease_id() != heartbeat.lease_id() {
            return Err(ControlError::UnknownLease {
                node_id: heartbeat.node_id().clone(),
                lease_id: heartbeat.lease_id().clone(),
            });
        }
        let renewed_lease =
            lease
                .renew(received_at, lease_duration_ms)
                .map_err(|error| match error {
                    domain::DomainError::LeaseExpired { .. } => ControlError::LeaseExpired {
                        node_id: heartbeat.node_id().clone(),
                        lease_id: heartbeat.lease_id().clone(),
                    },
                    other => ControlError::InvalidLease(other.to_string()),
                })?;
        let transition = state.node(heartbeat.node_id()).is_some_and(|node| {
            node.reported_status().health() != heartbeat.status().health()
                || node.liveness().liveness() != NodeLiveness::Reachable
        });
        state
            .record_node_health(NodeHealthObservation::new(
                heartbeat.node_id().clone(),
                heartbeat.status(),
                received_at,
            ))
            .map_err(ControlError::SharedState)?;
        *lease = renewed_lease;
        if transition {
            events.append(
                received_at,
                correlation_id,
                None,
                EventPayload::NodeHeartbeatAccepted {
                    node_id: heartbeat.node_id().clone(),
                    lease_id: heartbeat.lease_id().clone(),
                },
            );
        }
        Ok(())
    }

    /// Returns whether any reachable node lease has expired at `now`.
    pub fn has_expired_leases<S: SharedNodeStateReader>(
        &self,
        state: &S,
        now: TimestampMs,
    ) -> bool {
        self.leases.iter().any(|(node_id, lease)| {
            !lease.is_active_at(now)
                && state
                    .node(node_id)
                    .is_some_and(|snapshot| snapshot.liveness().liveness() == NodeLiveness::Reachable)
        })
    }

    /// Expires leases and records affected nodes as unreachable without changing reported health.
    pub fn expire_leases<S: SharedNodeStateReader + SharedNodeStateWriter, E: EventSink>(
        &mut self,
        state: &mut S,
        now: TimestampMs,
        correlation_id: &CorrelationId,
        events: &mut E,
    ) -> Result<Vec<NodeId>, ControlError> {
        let expired = self
            .leases
            .iter()
            .filter(|(node_id, lease)| {
                !lease.is_active_at(now)
                    && state.node(node_id).is_some_and(|snapshot| {
                        snapshot.liveness().liveness() == NodeLiveness::Reachable
                    })
            })
            .map(|(node_id, lease)| (node_id.clone(), lease.lease_id().clone()))
            .collect::<Vec<_>>();
        for (node_id, lease_id) in &expired {
            self.fence_node_session(node_id);
            state
                .record_node_liveness(
                    node_id,
                    NodeLivenessObservation::new(NodeLiveness::Unreachable, now),
                )
                .map_err(ControlError::SharedState)?;
            events.append(
                now,
                correlation_id,
                None,
                EventPayload::NodeLeaseExpired {
                    node_id: node_id.clone(),
                    lease_id: lease_id.clone(),
                },
            );
        }
        Ok(expired.into_iter().map(|(node_id, _)| node_id).collect())
    }

    /// Revalidates retained Mission bindings using the same current eligibility policy as Matching.
    ///
    /// This read-only check grants no retry, release or continuation permission and cannot select
    /// another Node. It preserves this Control instance's configured health TTL.
    pub fn validate_bound_mission_nodes<S: SharedNodeStateReader>(
        &self,
        state: &S,
        mission: &domain::MissionPlan,
        group_id: &domain::ExecutionGroupId,
        timestamp: TimestampMs,
    ) -> Result<(), ControlError> {
        self.validate_mission_group_plan(group_id, mission)?;
        let group = self
            .groups
            .get(group_id)
            .ok_or_else(|| ControlError::UnknownGroup(group_id.clone()))?;
        for task in group.task_executions() {
            let planned = mission
                .task_graph()
                .tasks()
                .iter()
                .find(|planned| planned.requirement().task_ref() == task.task_ref())
                .ok_or_else(|| {
                    ControlError::InvalidProposal("retained Task absent from plan".into())
                })?;
            for assignment in task.assignments() {
                let role = planned
                    .requirement()
                    .roles()
                    .iter()
                    .find(|role| role.role_id() == assignment.role_id())
                    .ok_or_else(|| {
                        ControlError::InvalidProposal("retained Role absent from plan".into())
                    })?;
                let intent = planned
                    .execution_intent(assignment.role_id())
                    .ok_or_else(|| {
                        ControlError::InvalidProposal("retained Role intent absent".into())
                    })?;
                if !self.node_is_eligible_for_role_operation(
                    state,
                    assignment.node_id(),
                    role,
                    intent.operation(),
                    timestamp,
                ) {
                    return Err(ControlError::InvalidProposal(
                        "retained bound Node is not currently eligible".into(),
                    ));
                }
            }
        }
        Ok(())
    }

    /// Returns whether one node currently satisfies Control execution eligibility for a role.
    pub(crate) fn node_is_eligible_for_role<S: SharedNodeStateReader>(
        &self,
        state: &S,
        node_id: &NodeId,
        role: &RoleRequirement,
        timestamp: TimestampMs,
    ) -> bool {
        self.node_role_exclusion(state, node_id, role, timestamp)
            .is_none()
    }

    /// Explains the same predicate used by Matching, Commit and reconciliation, without mutation.
    pub(crate) fn node_role_exclusion<S: SharedNodeStateReader>(
        &self,
        state: &S,
        node_id: &NodeId,
        role: &RoleRequirement,
        timestamp: TimestampMs,
    ) -> Option<CandidateExclusionReason> {
        let Some(snapshot) = state.node(node_id) else {
            return Some(CandidateExclusionReason::RegistrationMissing);
        };
        if !self.identity_is_eligible(node_id, timestamp) {
            Some(CandidateExclusionReason::IdentityUnavailable)
        } else if !snapshot.reported_status().health().is_schedulable() {
            Some(CandidateExclusionReason::HealthUnschedulable)
        } else if !is_fresh_at(
            snapshot.reported_status_received_at(),
            timestamp,
            self.max_status_age_ms,
        ) {
            Some(CandidateExclusionReason::StatusStale)
        } else if snapshot.liveness().liveness() != NodeLiveness::Reachable {
            Some(CandidateExclusionReason::LivenessUnreachable)
        } else if !self
            .leases
            .get(node_id)
            .is_some_and(|lease| lease.is_active_at(timestamp))
        {
            Some(CandidateExclusionReason::LeaseInactive)
        } else if self
            .validate_topology_registration(snapshot.registration())
            .is_err()
            || !snapshot.registration().supports_role(role)
        {
            Some(CandidateExclusionReason::RoleContractUnavailable)
        } else if !self.decision_gates_allow(
            state,
            node_id,
            role,
            None,
            domain::DecisionKind::Match,
            timestamp,
        ) {
            Some(CandidateExclusionReason::DecisionEvidenceUnavailable)
        } else {
            None
        }
    }

    /// Applies the shared role policy plus exact canonical operation support.
    pub(crate) fn node_is_eligible_for_role_operation<S: SharedNodeStateReader>(
        &self,
        state: &S,
        node_id: &NodeId,
        role: &RoleRequirement,
        operation: &domain::OperationRef,
        timestamp: TimestampMs,
    ) -> bool {
        self.node_is_eligible_for_role(state, node_id, role, timestamp)
            && self.decision_gates_allow(
                state,
                node_id,
                role,
                Some(operation),
                domain::DecisionKind::Match,
                timestamp,
            )
            && state.node(node_id).is_some_and(|snapshot| {
                let registration = snapshot.registration();
                registration.supports_operation(operation)
                    && role.memories().iter().all(|requirement| {
                        registration
                            .operation_owner(operation)
                            .is_some_and(|owner| {
                                registration.memory_providers().iter().any(|provider| {
                                    provider.supports_use_lease()
                                        && provider.local_system_id() == owner
                                        && requirement.matches_provider(provider)
                                })
                            })
                    })
            })
    }

    /// Rejects resource identities already advertised by a different node.
    fn ensure_resource_identities_available<S: SharedNodeStateReader>(
        &self,
        state: &S,
        registration: &NodeRegistration,
    ) -> Result<(), ControlError> {
        for snapshot in state.nodes() {
            if snapshot.node_id() == registration.node_id() {
                continue;
            }
            for resource in registration.resources() {
                if snapshot.registration().owns_resource(resource.id(), None) {
                    return Err(ControlError::RegistrationRejected(format!(
                        "resource identity {} is already advertised by node {}, not node {}",
                        resource.id(),
                        snapshot.node_id(),
                        registration.node_id()
                    )));
                }
            }
        }
        Ok(())
    }

    /// Rechecks retained original demand even when process-local Node observations were cleared by restore.
    fn ensure_declared_capacity_covers_commitments(
        &self,
        registration: &NodeRegistration,
    ) -> Result<(), ControlError> {
        self.validate_topology_registration(registration)
            .map_err(ControlError::RegistrationRejected)?;
        for record in self
            .capacity_ledger
            .allocations
            .values()
            .filter(|record| &record.original.node_id == registration.node_id())
        {
            if !registration
                .resources()
                .iter()
                .any(|resource| resource.id() == &record.original.resource_id)
            {
                return Err(ControlError::RegistrationRejected(
                    "registration removed an original quantitatively allocated resource".into(),
                ));
            }
        }
        for resource in registration.resources() {
            let shared = self.capacity_ledger.committed_units(resource.id());
            if shared > 0
                && (resource.allocation_mode() != domain::ResourceAllocationMode::Divisible
                    || resource.kind() != domain::ResourceKind::Compute
                    || shared > u64::from(resource.capacity())
                    || self.capacity_ledger.allocations.values().any(|record| {
                        record.original.resource_id == *resource.id()
                            && (record.original.node_id != *registration.node_id()
                                || Some(record.original.resource_class.as_str())
                                    != resource.resource_class())
                    }))
            {
                return Err(ControlError::RegistrationRejected(
                    "registration cannot replace or understate original quantitative ownership"
                        .into(),
                ));
            }
            if resource.allocation_mode() == domain::ResourceAllocationMode::Divisible
                && (!registration
                    .contract_version()
                    .supports_quantitative_resources()
                    || resource.kind() != domain::ResourceKind::Compute
                    || resource.resource_class().is_none())
            {
                return Err(ControlError::RegistrationRejected(
                    "quantitative resources require explicit Node Contract v0.13 and unit class"
                        .into(),
                ));
            }
            if self.reservations.contains_key(resource.id())
                && self.quota_ledger.claims().iter().any(|claim| {
                    claim.resource_id.as_ref() == Some(resource.id())
                        && (claim.kind != resource.kind()
                            || claim.units > u64::from(resource.capacity()))
                })
            {
                return Err(ControlError::RegistrationRejected(format!(
                    "resource {} cannot cover its original committed demand",
                    resource.id()
                )));
            }
        }
        Ok(())
    }

    /// Prevents a registration update from invalidating an authoritative reservation.
    fn ensure_committed_resources_remain_declared(
        &self,
        current: &NodeStateSnapshot,
        replacement: &NodeRegistration,
    ) -> Result<(), ControlError> {
        for resource in current.registration().resources() {
            let required_units = self
                .quota_ledger
                .claims()
                .iter()
                .find(|claim| claim.resource_id.as_ref() == Some(resource.id()))
                .map_or(u64::from(resource.capacity()), |claim| claim.units);
            let shared = self.capacity_ledger.committed_units(resource.id());
            let required_units = if shared > 0 { shared } else { required_units };
            if (self.reservations.contains_key(resource.id()) || shared > 0)
                && !replacement.resources().iter().any(|next| {
                    next.id() == resource.id()
                        && next.kind() == resource.kind()
                        && next.allocation_mode() == resource.allocation_mode()
                        && next.resource_class() == resource.resource_class()
                        && u64::from(next.capacity()) >= required_units
                })
            {
                return Err(ControlError::RegistrationRejected(format!(
                    "registration update changes committed resource {}",
                    resource.id()
                )));
            }
        }
        Ok(())
    }
}
