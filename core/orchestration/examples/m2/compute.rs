//! Cost-policy receipts and independent time-indexed worker state under load drift.
use super::*;
use control::{BoundedJointScheduler, SchedulingRoleConstraint, TaskSchedulingOutcome};
use state::DecisionStateSnapshot;

const TTL: u64 = 20;
const NAMES: [&str; 2] = ["a", "b"];

fn policy(name: &str, op: &str) -> SchedulingCostPolicy {
    let id = NodeId::new(name).unwrap();
    let mut policy = DecisionEvidencePolicy::new(
        format!("{op}-{name}"),
        1,
        StateObjectRef::new(StateObjectClass::Node, "scheduling", name).unwrap(),
        "cost",
        BTreeSet::from([StateSemantic::Observed]),
        BTreeSet::from([StateSource::Node {
            node_id: id.clone(),
            local_system_id: LocalSystemId::new("default").unwrap(),
        }]),
        TTL,
        None,
        BTreeSet::from([DecisionKind::Schedule]),
        ConflictReducer::RequireEquivalent,
    )
    .unwrap();
    policy.payload_schema = Some(SCHEDULING_METRICS_SCHEMA.into());
    let gpu = op == "infer";
    SchedulingCostPolicy {
        tenant_id: "local".into(),
        enabled: true,
        node_id: id,
        capability_kind: None,
        operation: Some(OperationRef::new("compute", op, "v1").unwrap()),
        policy,
        terms: vec![SchedulingCostTerm {
            metric: if gpu {
                SchedulingMetric::GpuMemoryBytes
            } else {
                SchedulingMetric::LoadMillionths
            },
            weight: 1,
            units_per_cost: 1,
            maximum: 1_000_000,
            prefer_higher: gpu,
        }],
    }
}

/// [CPU load, free GPU bytes]. Sources publish at t=1 and t=10. At t=30 only
/// the second source updates. The independent fixture changes the silent worker too.
fn world(t: u64, lane: usize, round: u64) -> [u64; 2] {
    let noise = round % 31;
    match (t, lane) {
        (1, 0) | (10, 1) => [900 + noise, 900 + noise],
        (1, 1) | (10, 0) => [100 + noise, 100 + noise],
        (30, 0) => [999, 1],
        (30, 1) => [500, 500],
        _ => unreachable!(),
    }
}

fn record(p: &SchedulingCostPolicy, t: u64, values: [u64; 2]) -> StateRecord {
    StateRecord::new_with_source_epoch(p.policy.object.clone(),StateSemantic::Observed,
        p.policy.allowed_sources.first().unwrap().clone(),"cost",SCHEDULING_METRICS_SCHEMA,
        json!({"schema_version":SCHEDULING_METRICS_SCHEMA,"load_millionths":values[0],"gpu_memory_bytes":values[1],
            "queue_delay_ms":null,"travel_distance_um":null,"traffic_delay_ms":null}),Some(ms(t)),ms(t),TTL,None,
        Some("original-session".into()),t).unwrap()
}

pub(super) fn run(round: u64) -> Vec<Value> {
    let mut rig = Rig::new(&NAMES, ResourceKind::Compute);
    let policies: Vec<_> = NAMES
        .iter()
        .flat_map(|n| ["work", "infer"].map(|op| policy(n, op)))
        .collect();
    let registry = DecisionPolicyRegistry {
        schema_version: "roboguide.decision-policy-registry/v0.4".into(),
        registry_id: "m2-cost".into(),
        revision: 1,
        gates: BTreeMap::new(),
        scheduling_costs: policies
            .iter()
            .map(|p| (p.policy.policy_id.clone(), p.clone()))
            .collect(),
    };
    let digest = registry.digest().unwrap();
    rig.control
        .accept_decision_policy_registry(registry, 0)
        .unwrap();
    let mut rows = Vec::new();
    for (phase, time) in [1, 10, 30].into_iter().enumerate() {
        let lane = |i: usize| i ^ (round as usize % 2);
        let received = [0, 1].map(|i| if time == 30 && lane(i) == 0 { 10 } else { time });
        let truth = [0, 1].map(|i| world(time, lane(i), round));
        let samples = [0, 1].map(|i| world(received[i], lane(i), round));
        let records = [0, 1].map(|i| record(&policies[2 * i], received[i], samples[i]));
        let state = DecisionStateSnapshot::new(rig.state.clone(), records.to_vec());
        for op in ["work", "infer"] {
            let plan = plan(&format!("{op}-{time}"), op, "compute", None);
            let req = plan.task_graph().tasks()[0].requirement();
            let task = rig.submit(plan.clone(), time);
            rig.control
                .register_mission_tenant(task.mission_id().clone(), "local")
                .unwrap();
            let role = &req.roles()[0];
            let cost = |v: [u64; 2]| if op == "work" { v[0] } else { 1_000_000 - v[1] };
            let oracle = (0..2).min_by_key(|i| cost(truth[*i])).unwrap();
            let mut arms = ["scoped_ttl", "ignore_ttl", "lexical"];
            arms.rotate_left((round as usize + phase) % 3);
            for arm in arms {
                let mut events = InMemoryEventLog::new();
                let start = Instant::now();
                let candidates = rig
                    .control
                    .match_capabilities_for_mission(
                        &state,
                        &plan,
                        req,
                        ms(time),
                        &rig.trace,
                        &mut events,
                    )
                    .unwrap();
                let mut snapshot = rig.control.scheduling_snapshot(ms(time));
                if arm == "scoped_ttl" {
                    let assessments = rig.control.scoped_scheduling_cost_assessments(
                        &state,
                        task.mission_id(),
                        ms(time),
                        &[(
                            role.capability(),
                            candidates.operation_for_role(role.role_id()),
                        )],
                    );
                    snapshot = snapshot.with_policy_cost_evidence(assessments).unwrap();
                } else if arm == "ignore_ttl" {
                    // Both candidates have one free local slot. Rank the last reported raw metric, even at expiry.
                    let best = candidates
                        .for_role(role.role_id())
                        .unwrap()
                        .node_ids()
                        .iter()
                        .min_by_key(|id| {
                            let i = NAMES.iter().position(|s| *s == id.as_str()).unwrap();
                            cost(samples[i])
                        })
                        .unwrap();
                    snapshot = snapshot.with_role_constraints([SchedulingRoleConstraint::new(
                        role.role_id().clone(),
                        best.clone(),
                        vec![ResourceId::new(format!("slot-{best}")).unwrap()],
                    )]);
                }
                let TaskSchedulingOutcome::SelectedNow(decision) = BoundedJointScheduler::new()
                    .schedule_task_with_snapshot(
                        &state,
                        req,
                        &candidates,
                        &snapshot,
                        ms(time),
                        ms(time),
                    )
                    .unwrap()
                else {
                    panic!("expected a free slot")
                };
                let selected = decision.selections()[0].node_id();
                let elapsed = start.elapsed().as_nanos() as u64;
                rig.control
                    .audit_scheduling_costs(
                        &task,
                        decision.policy_cost_evidence(),
                        ms(time),
                        &rig.trace,
                        &mut events,
                    )
                    .unwrap();
                let receipts: Vec<_> = events
                    .records()
                    .iter()
                    .filter_map(|event| match event.payload() {
                        EventPayload::StatePolicyDecision { task_ref, receipts }
                            if task_ref == &task =>
                        {
                            Some(receipts.as_slice())
                        }
                        _ => None,
                    })
                    .flatten()
                    .collect();
                let complete = receipts.len() == 2
                    && (0..2).all(|i| {
                        let fresh = time - received[i] < TTL;
                        receipts.iter().any(|r| {
                            r.registry_digest == digest
                                && r.node_id.as_str() == NAMES[i]
                                && r.policy_id == format!("{op}-{}", NAMES[i])
                                && r.policy_revision == 1
                                && r.decision == DecisionKind::Schedule
                                && r.decided_at == ms(time)
                                && r.condition_passed == fresh
                                && if fresh {
                                    r.disposition == EvidenceDisposition::Accepted
                                        && r.record.as_ref() == Some(&records[i])
                                } else {
                                    r.disposition == EvidenceDisposition::Stale
                                        && r.record.is_none()
                                }
                        })
                    });
                rows.push(json!({"suite":"compute","arm":arm,"round":round,"phase":phase,"role":op,"time_ms":time,
                    "nodes":NAMES,"truth_load_gpu":truth,"sources":records,"oracle":NAMES[oracle],"selected":selected,
                    "correct":selected.as_str()==NAMES[oracle],"audit_complete":complete,"registry_digest":digest,
                    "audit_events":events.records().iter().filter(|e|matches!(e.payload(),EventPayload::StatePolicyDecision{..})).collect::<Vec<_>>(),
                    "scheduling_ns":elapsed}));
            }
        }
    }
    rows
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn fresh_drift_and_exact_ttl_boundary_are_audited_for_both_roles() {
        for round in 0..2 {
            let rows = run(round);
            assert!(
                rows.iter()
                    .filter(|r| r["arm"] == "scoped_ttl")
                    .all(|r| r["correct"] == true && r["audit_complete"] == true)
            );
            assert!(
                rows.iter()
                    .any(|r| r["arm"] == "ignore_ttl" && r["phase"] == 2 && r["correct"] == false)
            );
        }
    }
}
