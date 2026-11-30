//! Synthetic policy/selection regressions; these create no deployment or device facts.

use super::*;
use domain::{
    ConflictReducer, DecisionEvidencePolicy, DecisionKind, DecisionPolicyRegistry,
    SchedulingCostFailure, SchedulingCostPolicy, SchedulingCostTerm, SchedulingMetric,
    StateObjectClass, StateObjectRef, StateRecord, StateSemantic, StateSource,
};

/// Builds explicit source admission; every test Node name belongs only to the offline test fixture.
fn cost(node: &str, higher: bool) -> SchedulingCostPolicy {
    let mut policy = DecisionEvidencePolicy::new(
        format!("cost-{node}"),
        1,
        StateObjectRef::new(StateObjectClass::Node, "scheduling", node).unwrap(),
        "cost",
        BTreeSet::from([StateSemantic::Observed]),
        BTreeSet::from([StateSource::Node {
            node_id: NodeId::new(node).unwrap(),
            local_system_id: domain::LocalSystemId::new("actual-source").unwrap(),
        }]),
        20,
        None,
        BTreeSet::from([DecisionKind::Schedule]),
        ConflictReducer::RequireEquivalent,
    )
    .unwrap();
    policy.payload_schema = Some(domain::SCHEDULING_METRICS_SCHEMA.into());
    SchedulingCostPolicy {
        tenant_id: "local".into(),
        enabled: true,
        node_id: NodeId::new(node).unwrap(),
        capability_kind: None,
        operation: None,
        policy,
        terms: vec![SchedulingCostTerm {
            metric: if higher {
                SchedulingMetric::GpuMemoryBytes
            } else {
                SchedulingMetric::LoadMillionths
            },
            weight: 1,
            units_per_cost: 1,
            maximum: 10_000_000,
            prefer_higher: higher,
        }],
    }
}

/// Creates one immutable attributed observation at a known virtual receive clock and source epoch.
fn observed(
    policy: &SchedulingCostPolicy,
    load: Option<u64>,
    gpu: Option<u64>,
    epoch: &str,
) -> StateRecord {
    observed_with_distance(policy, load, gpu, epoch, None)
}

/// Extends the same original observation with a measured route metric for multi-role tests.
fn observed_with_distance(
    policy: &SchedulingCostPolicy,
    load: Option<u64>,
    gpu: Option<u64>,
    epoch: &str,
    distance: Option<u64>,
) -> StateRecord {
    StateRecord::new_with_source_epoch(policy.policy.object.clone(), StateSemantic::Observed,
        policy.policy.allowed_sources.iter().next().unwrap().clone(), "cost", domain::SCHEDULING_METRICS_SCHEMA,
        serde_json::json!({"schema_version":domain::SCHEDULING_METRICS_SCHEMA,"queue_delay_ms":null,"travel_distance_um":distance,
            "traffic_delay_ms":null,"load_millionths":load,"gpu_memory_bytes":gpu}), None, TimestampMs::new(10), 20,
        None, Some(epoch.into()), 1).unwrap()
}

/// Installs explicit policies and virtual Node sessions without invoking any provider or device.
fn fixture(
    policies: Vec<SchedulingCostPolicy>,
) -> (ControlPlane, InMemorySharedNodeState, domain::MissionId) {
    let mut control = ControlPlane::new();
    let mut state = InMemorySharedNodeState::new();
    let mission = domain::MissionId::new("cost-unit-mission").unwrap();
    control
        .register_mission_tenant(mission.clone(), "local")
        .unwrap();
    for policy in &policies {
        control
            .register_node(
                &mut state,
                registration(
                    policy.node_id.as_str(),
                    CapabilityKind::Compute,
                    &format!("{}-slot", policy.node_id),
                ),
                NodeStatus::new(NodeHealth::Online, TimestampMs::new(10)),
                TimestampMs::new(10),
                &correlation(),
                &mut RecordingEvents::default(),
            )
            .unwrap();
        control
            .register_node_session(&policy.node_id, "unit-original-session", 15000)
            .unwrap();
    }
    control
        .accept_decision_policy_registry(
            DecisionPolicyRegistry {
                schema_version: "roboguide.decision-policy-registry/v0.2".into(),
                registry_id: "unit-cost-registry".into(),
                revision: 1,
                gates: BTreeMap::new(),
                scheduling_costs: policies
                    .into_iter()
                    .map(|policy| (policy.policy.policy_id.clone(), policy))
                    .collect(),
            },
            0,
        )
        .unwrap();
    (control, state, mission)
}

/// Real policy use ranks larger available memory lower, while null never becomes free GPU capacity.
#[test]
fn cost_ordering_keeps_unavailable_and_original_evidence() {
    let policies = vec![
        cost("unit-a", true),
        cost("unit-b", true),
        cost("unit-c", true),
    ];
    let (control, nodes, mission) = fixture(policies.clone());
    let records = policies
        .iter()
        .zip([Some(10), Some(100), None])
        .map(|(policy, gpu)| observed(policy, Some(0), gpu, "unit-original-session"))
        .collect();
    let state = state::DecisionStateSnapshot::new(nodes, records);
    let receipts = control.scheduling_cost_assessments(&state, &mission, TimestampMs::new(11));
    assert_eq!(receipts.len(), 3);
    assert_eq!(
        receipts[2].failure,
        Some(SchedulingCostFailure::MetricUnavailable)
    );
    let snapshot = SchedulingSnapshot::empty()
        .with_policy_cost_evidence(receipts.clone())
        .unwrap();
    assert!(
        snapshot.candidate_cost(&policies[1].node_id, TimestampMs::new(11))
            < snapshot.candidate_cost(&policies[0].node_id, TimestampMs::new(11))
    );
    assert_eq!(
        snapshot.candidate_cost(&policies[2].node_id, TimestampMs::new(11)),
        u128::MAX
    );
    assert_eq!(
        snapshot.candidate_cost(&policies[1].node_id, TimestampMs::new(30)),
        u128::MAX
    );
    let mut changed = receipts.clone();
    changed[0].score = Some(0);
    assert!(
        SchedulingSnapshot::empty()
            .with_policy_cost_evidence(changed)
            .is_err()
    );
    let task = requirement_for_mission(
        mission.as_str(),
        "unit-work",
        "worker",
        CapabilityKind::Compute,
    );
    let candidates = control
        .match_capabilities(
            &state,
            &task,
            TimestampMs::new(11),
            &correlation(),
            &mut RecordingEvents::default(),
        )
        .unwrap();
    let outcome = BoundedJointScheduler::new()
        .schedule_task_with_snapshot(
            &state,
            &task,
            &candidates,
            &snapshot,
            TimestampMs::new(11),
            TimestampMs::new(11),
        )
        .unwrap();
    let TaskSchedulingOutcome::SelectedNow(decision) = outcome else {
        panic!("current unit selection expected")
    };
    assert_eq!(decision.selections()[0].node_id(), &policies[1].node_id);
    assert_eq!(decision.policy_cost_evidence(), receipts);
    let original = serde_json::to_value(control.checkpoint()).unwrap();
    control
        .validate_scheduling_cost_history(&mission, &receipts)
        .unwrap();
    assert_eq!(
        serde_json::to_value(control.checkpoint()).unwrap(),
        original
    );
}

/// Stale, old-session, conflicting-source and foreign-tenant observations retain explicit unknown.
#[test]
fn cost_sources_cannot_borrow_sessions_tenants_or_receive_freshness() {
    let policy = cost("unit-a", false);
    let (control, nodes, mission) = fixture(vec![policy.clone()]);
    for (epoch, now) in [("old-session", 11), ("unit-original-session", 30)] {
        let state = state::DecisionStateSnapshot::new(
            nodes.clone(),
            vec![observed(&policy, Some(1), None, epoch)],
        );
        let receipts = control.scheduling_cost_assessments(&state, &mission, TimestampMs::new(now));
        assert_eq!(receipts[0].score, None);
        assert_ne!(
            receipts[0].disposition,
            domain::EvidenceDisposition::Accepted
        );
    }
    let foreign = domain::MissionId::new("unknown-tenant").unwrap();
    assert!(
        control
            .scheduling_cost_assessments(&nodes, &foreign, TimestampMs::new(11))
            .is_empty()
    );
    let mut restored = ControlPlane::restore(control.checkpoint()).unwrap();
    let state = state::DecisionStateSnapshot::new(
        nodes.clone(),
        vec![observed(&policy, Some(1), None, "unit-original-session")],
    );
    assert_eq!(
        restored.scheduling_cost_assessments(&state, &mission, TimestampMs::new(11))[0].score,
        None
    );
    let mut disabled = control.decision_policy_registry().unwrap().clone();
    disabled.revision = 2;
    let policy = disabled.scheduling_costs.values_mut().next().unwrap();
    policy.enabled = false;
    policy.policy.revision = 2;
    restored
        .accept_decision_policy_registry(disabled, 1)
        .unwrap();
    assert!(
        restored
            .scheduling_cost_assessments(&state, &mission, TimestampMs::new(11))
            .is_empty()
    );
}

/// Shared registry updates retain original authority and reject downgrade, duplicate candidates and reinterpretation.
#[test]
fn cost_policy_versions_and_numeric_bounds_are_closed() {
    let (control, _, _) = fixture(vec![cost("unit-a", false)]);
    let original = control.decision_policy_registry().unwrap().clone();
    let mut next = original.clone();
    next.schema_version = "roboguide.decision-policy-registry/v0.1".into();
    next.revision = 2;
    next.scheduling_costs.clear();
    assert!(original.validates_successor(&next).is_err());
    next = original.clone();
    next.revision = 2;
    next.scheduling_costs.values_mut().next().unwrap().terms[0].prefer_higher = true;
    assert!(original.validates_successor(&next).is_err());
    let mut duplicate = cost("unit-a", false);
    duplicate.policy.policy_id = "different-id".into();
    next.scheduling_costs
        .insert("different-id".into(), duplicate);
    assert!(next.validate().is_err());
    let mut invalid = cost("unit-a", false);
    invalid.terms[0].maximum = 1 << 50;
    invalid.terms[0].weight = 1_000_000;
    assert!(invalid.validate().is_err());
    let mut legacy = original.clone();
    legacy.schema_version = "roboguide.decision-policy-registry/v0.1".into();
    legacy.scheduling_costs.clear();
    assert!(
        serde_json::to_value(&legacy)
            .unwrap()
            .get("scheduling_costs")
            .is_none()
    );
}

/// Every actual selection audit preserves source receive time and exact original normalization history.
#[test]
fn cost_audit_is_durable_original_evidence_without_resource_claims() {
    let policy = cost("unit-a", false);
    let (control, nodes, mission) = fixture(vec![policy.clone()]);
    let state = state::DecisionStateSnapshot::new(
        nodes,
        vec![observed(&policy, Some(100), None, "unit-original-session")],
    );
    let evidence = control.scheduling_cost_assessments(&state, &mission, TimestampMs::new(11));
    let task = TaskRef::new(mission.clone(), domain::TaskId::new("unit-task").unwrap());
    let mut events = RecordingEvents::default();
    control
        .audit_scheduling_costs(
            &task,
            &evidence,
            TimestampMs::new(11),
            &correlation(),
            &mut events,
        )
        .unwrap();
    assert_eq!(events.records.len(), 1);
    assert!(
        matches!(&events.records[0].1,EventPayload::StatePolicyDecision{receipts,..} if receipts[0].decision==DecisionKind::Schedule && receipts[0].record.as_ref().unwrap().received_at()==TimestampMs::new(10))
    );
    assert!(
        control
            .allocation_snapshot(TimestampMs::new(11))
            .unwrap()
            .allocations()
            .is_empty()
    );
    let mut corrupt = evidence.clone();
    corrupt[0].registry_digest = "sha256:".to_string() + &"0".repeat(64);
    assert!(
        control
            .audit_scheduling_costs(
                &task,
                &corrupt,
                TimestampMs::new(11),
                &correlation(),
                &mut events
            )
            .is_err()
    );
    assert_eq!(events.records.len(), 1);
}

/// Both candidate Nodes advertise the same two capabilities and exact independent operations.
fn dual_registration(node: &NodeId, ops: &[domain::OperationRef; 2]) -> NodeRegistration {
    let owner = domain::LocalSystemId::new("actual-source").unwrap();
    let contracts = ops.each_ref().map(|op| op.as_legacy_contract().clone());
    NodeRegistration::new_with_local_systems_and_readiness(
        node.clone(),
        vec![domain::LocalSystemDescriptor::new(
            owner.clone(),
            domain::LocalRuntime::new("unit", "1").unwrap(),
            BTreeMap::new(),
        )],
        domain::NodeContractVersion::v0_6(),
        vec![
            Capability::new(CapabilityKind::Mobility, true),
            Capability::new(CapabilityKind::Compute, true),
        ],
        contracts
            .iter()
            .map(|c| (c.clone(), owner.clone()))
            .collect(),
        contracts
            .iter()
            .cloned()
            .zip([CapabilityKind::Mobility, CapabilityKind::Compute])
            .collect(),
        contracts.into_iter().map(|c| (c, true)).collect(),
        Vec::new(),
        Vec::new(),
        BTreeMap::new(),
    )
    .unwrap()
    .with_operation_support(
        ops.iter()
            .map(|op| domain::OperationSupport::new(op.clone(), owner.clone()))
            .collect(),
    )
    .unwrap()
}

/// Uses a real accepted plan so the matcher, rather than a test-only setter, supplies each operation.
fn dual_plan(
    mission: &domain::MissionId,
    ops: &[domain::OperationRef; 2],
) -> (MissionPlan, TaskRequirement) {
    let roles = ops
        .iter()
        .zip([CapabilityKind::Mobility, CapabilityKind::Compute])
        .map(|(op, kind)| {
            RoleRequirement::new_scheduled(
                RoleId::new(op.name()).unwrap(),
                None,
                kind,
                Some(op.as_legacy_contract().clone()),
                Vec::new(),
            )
            .unwrap()
        })
        .collect();
    let requirement =
        TaskRequirement::new(mission.clone(), TaskId::new("dual").unwrap(), roles).unwrap();
    let context = domain::CoordinationContextId::new("costs").unwrap();
    let task = PlannedTask::new(
        "compare independent costs",
        requirement.clone(),
        ops.iter()
            .map(|op| {
                (
                    RoleId::new(op.name()).unwrap(),
                    ExecutionIntent::new_semantic(op.clone(), "unit selection", BTreeMap::new())
                        .unwrap(),
                )
            })
            .collect(),
        Vec::new(),
        domain::TaskContinuity::new(context.clone(), BTreeMap::new(), BTreeMap::new()),
    )
    .unwrap();
    (
        MissionPlan::new(
            MissionGoal::new(mission.clone(), "compare costs").unwrap(),
            TaskGraph::new(mission.clone(), vec![task]).unwrap(),
            vec![domain::CoordinationContext::new(context, Vec::new()).unwrap()],
        )
        .unwrap(),
        requirement,
    )
}

/// One joint decision uses distance for navigation and available memory for inference, even on the same Nodes.
#[test]
fn scoped_ordering_selects_per_role_and_preserves_original_evidence() {
    let nodes = [cost("node-a", false), cost("node-b", false)];
    let ops = [
        domain::OperationRef::new("mobility", "navigate", "v1").unwrap(),
        domain::OperationRef::new("compute", "infer", "v1").unwrap(),
    ];
    let (mut control, mut state, mission) = fixture(nodes.to_vec());
    let (plan, requirement) = dual_plan(&mission, &ops);
    let mut registry = control.decision_policy_registry().unwrap().clone();
    registry.revision = 2;
    registry.schema_version = "roboguide.decision-policy-registry/v0.4".into();
    for global in &nodes {
        replace_operation_registration(&mut state, dual_registration(&global.node_id, &ops));
        for (name, operation, capability, metric, higher) in [
            (
                "nav",
                Some(ops[0].clone()),
                None,
                SchedulingMetric::TravelDistanceUm,
                false,
            ),
            (
                "compute",
                None,
                Some(CapabilityKind::Compute),
                SchedulingMetric::GpuMemoryBytes,
                true,
            ),
            (
                "mobility",
                None,
                Some(CapabilityKind::Mobility),
                SchedulingMetric::LoadMillionths,
                false,
            ),
        ] {
            let mut policy = global.clone();
            policy.policy.policy_id = format!("{name}-{}", global.node_id);
            policy.operation = operation;
            policy.capability_kind = capability;
            policy.terms[0].metric = metric;
            policy.terms[0].prefer_higher = higher;
            registry
                .scheduling_costs
                .insert(policy.policy.policy_id.clone(), policy);
        }
    }
    control
        .accept_decision_policy_registry(registry.clone(), 1)
        .unwrap();
    let now = TimestampMs::new(11);
    let mut events = RecordingEvents::default();
    for (second_distance, navigator) in [(Some(1), "node-b"), (None, "node-a")] {
        let projected = state::DecisionStateSnapshot::new(
            state.clone(),
            vec![
                observed_with_distance(
                    &nodes[0],
                    Some(1000),
                    Some(1000),
                    "unit-original-session",
                    Some(30),
                ),
                observed_with_distance(
                    &nodes[1],
                    Some(0),
                    Some(1),
                    "unit-original-session",
                    second_distance,
                ),
            ],
        );
        let candidates = control
            .match_capabilities_for_mission(
                &projected,
                &plan,
                &requirement,
                now,
                &correlation(),
                &mut events,
            )
            .unwrap();
        let snapshot = SchedulingSnapshot::empty()
            .with_policy_cost_evidence(
                control.scheduling_cost_assessments(&projected, &mission, now),
            )
            .unwrap();
        let TaskSchedulingOutcome::SelectedNow(decision) = BoundedJointScheduler::new()
            .schedule_task_with_snapshot(&projected, &requirement, &candidates, &snapshot, now, now)
            .unwrap()
        else {
            panic!("expected both roles")
        };
        let selected: BTreeMap<_, _> = decision
            .selections()
            .iter()
            .map(|s| (s.role_id().as_str(), s.node_id().as_str()))
            .collect();
        assert_eq!(selected["navigate"], navigator);
        assert_eq!(selected["infer"], "node-a");
        let receipts = decision.policy_cost_evidence();
        assert_eq!(receipts.len(), 4);
        assert!(receipts.iter().all(|r| r.policy.operation.is_some()
            || r.policy.capability_kind == Some(CapabilityKind::Compute)));
        control
            .audit_scheduling_costs(
                requirement.task_ref(),
                receipts,
                now,
                &correlation(),
                &mut events,
            )
            .unwrap();
        let encoded = serde_json::to_vec(&control.checkpoint()).unwrap();
        let restored = ControlPlane::restore(serde_json::from_slice(&encoded).unwrap()).unwrap();
        restored
            .validate_scheduling_cost_history(&mission, receipts)
            .unwrap();
        assert_eq!(restored.decision_policy_registry(), Some(&registry));
    }
}

/// Historical wire shapes and digests omit absent scopes, while new scoped identities cannot be recycled.
#[test]
fn scoped_registry_preserves_legacy_bytes_and_immutable_attribution() {
    let (control, _, _) = fixture(vec![cost("node-a", false)]);
    let old = control.decision_policy_registry().unwrap();
    let key = "cost-node-a";
    let op = domain::OperationRef::new("compute", "infer", "v1").unwrap();
    for version in [2, 3] {
        let mut registry = old.clone();
        registry.schema_version = format!("roboguide.decision-policy-registry/v0.{version}");
        let mut wire = serde_json::to_value(&registry).unwrap();
        let cost = wire["scheduling_costs"][key].as_object_mut().unwrap();
        assert!(!cost.contains_key("operation") && !cost.contains_key("capability_kind"));
        let original = serde_json::to_vec(&registry).unwrap();
        let digest = registry.digest().unwrap();
        cost.insert("operation".into(), serde_json::Value::Null);
        cost.insert("capability_kind".into(), serde_json::Value::Null);
        let decoded: DecisionPolicyRegistry = serde_json::from_value(wire).unwrap();
        assert_eq!(serde_json::to_vec(&decoded).unwrap(), original);
        assert_eq!(decoded.digest().unwrap(), digest);
        registry.scheduling_costs.get_mut(key).unwrap().operation = Some(op.clone());
        assert!(registry.validate().is_err());
        let p = registry.scheduling_costs.get_mut(key).unwrap();
        p.operation = None;
        p.capability_kind = Some(CapabilityKind::Compute);
        p.enabled = false;
        assert!(registry.validate().is_err());
    }
    let mut current = old.clone();
    current.schema_version = "roboguide.decision-policy-registry/v0.4".into();
    current.revision = 2;
    assert!(old.validates_successor(&current).is_ok());
    for version in 1..4 {
        let mut next = current.clone();
        next.revision += 1;
        next.schema_version = format!("roboguide.decision-policy-registry/v0.{version}");
        assert!(current.validates_successor(&next).is_err());
    }
    let mut next = current.clone();
    next.revision += 1;
    let policy = next.scheduling_costs.get_mut(key).unwrap();
    policy.policy.revision += 1;
    policy.operation = Some(op.clone());
    assert!(current.validates_successor(&next).is_err());
    let policy = next.scheduling_costs.get_mut(key).unwrap();
    policy.operation = None;
    policy.capability_kind = Some(CapabilityKind::Compute);
    assert!(current.validates_successor(&next).is_err());
    let mut scoped = next.scheduling_costs[key].clone();
    scoped.operation = Some(op.clone());
    assert_eq!(
        scoped.scope_rank(Some(CapabilityKind::Compute), Some(&op)),
        Some((true, true))
    );
    assert_eq!(
        scoped.scope_rank(Some(CapabilityKind::Mobility), Some(&op)),
        None
    );
    assert_eq!(scoped.scope_rank(Some(CapabilityKind::Compute), None), None);
}
