//! Two separate timeout probes against the same unresolved, bounded Space booking.
use super::*;
use orchestration::{OrchestrationError, SchedulingDeferral};
use runtime::{DispatchDecision, RuntimeExecutionManager};
use serde::Serialize;

fn topology(duration: u64) -> ResourceTopologyRegistry {
    ResourceTopologyRegistry {
        schema: "roboguide.resource-topology/v0.1".into(),
        registry_id: "bench".into(),
        revision: 1,
        clock: "controller_receive_time".into(),
        stop_timeout_ms: 100,
        booking_duration_ms: duration,
        booking_max_age_ms: 1000,
        resources: ["a", "b"]
            .map(|name| ResourceTopologyEntry {
                node_id: NodeId::new(name).unwrap(),
                resource_id: ResourceId::new(format!("slot-{name}")).unwrap(),
                kind: ResourceKind::Space,
                space: Some(ResourceSpaceFootprint {
                    conflict_domain: "station".into(),
                    frame: "bench".into(),
                    anchor_revision: "1".into(),
                    lower_mm: [0; 3],
                    upper_mm: [100; 3],
                    clearance_mm: 0,
                }),
                time_domain: None,
                windows: vec![],
            })
            .to_vec(),
    }
}

fn book(rig: &mut Rig, task: &TaskRef, at: u64) -> Result<TaskExecution, OrchestrationError> {
    let registry = rig.control.resource_topology_registry().unwrap();
    let estimate = TaskDurationEstimate::new(
        task.clone(),
        registry.booking_duration_ms,
        StateSource::RoboGuide {
            component: format!(
                "resource-topology-booking/{}/{}",
                registry.registry_id, registry.revision
            ),
        },
        rig.missions
            .execution(task.mission_id())
            .unwrap()
            .accepted_at(),
        registry.booking_max_age_ms,
    )
    .unwrap();
    rig.missions.prepare_task_with_duration_estimate(
        task.mission_id(),
        task,
        &rig.state,
        &mut rig.control,
        ms(at),
        &rig.trace,
        &mut rig.events,
        &estimate,
    )
}

#[derive(Serialize)]
struct LocalStart {
    intent: TaskRef,
    node: NodeId,
    attempt: String,
    station: &'static str,
    entered_ms: u64,
    exits_ms: u64,
}

/// Feed a real runtime outbox into the FakeNode. Its local command journal opens a timed
/// occupancy in the simulated station. Settlement is withheld until after the observation window.
fn deliver(
    rig: &mut Rig,
    runtime: &mut RuntimeExecutionManager,
    starts: &mut Vec<LocalStart>,
    at: u64,
    end: u64,
) {
    for outgoing in runtime.pending_dispatch_intents() {
        let node = rig.nodes.get_mut(outgoing.command.node_id()).unwrap();
        node.execute(&outgoing.command).unwrap();
        let local = node.executed_commands().last().unwrap();
        starts.push(LocalStart {
            intent: local.task_ref().clone(),
            node: node.registration().node_id().clone(),
            attempt: outgoing.execution_id.clone(),
            station: "station",
            entered_ms: at,
            exits_ms: end,
        });
        runtime
            .mark_dispatch_delivered(&outgoing.execution_id)
            .unwrap();
    }
}

fn offer(
    runtime: &mut RuntimeExecutionManager,
    command: &ExecutionCommand,
    resources: &[ResourceId],
) -> String {
    let id = runtime
        .allocate_attempt_id(command.group_id(), command.task_ref(), command.role_id())
        .unwrap();
    assert_eq!(
        runtime
            .prepare_dispatch(id.clone(), command.clone(), resources.to_vec())
            .unwrap(),
        DispatchDecision::Route
    );
    id
}

/// The second admission uses the same scheduler for every combination. Only the
/// reference calendar's treatment of an expired, unproven reservation changes.
fn trial(round: u64, arm: &str, probe: &str, identity: &str, trace: &str) -> Value {
    let duration = 10 + round % 9;
    let registry = topology(duration);
    let make_rig = || {
        let mut rig = Rig::new(&["a", "b"], ResourceKind::Space);
        rig.control
            .accept_resource_topology_registry(registry.clone(), 0)
            .unwrap();
        rig
    };
    let mut rig = make_rig();
    let first = rig.submit(plan("original", "work", "space", None), 0);
    let other = rig.submit(plan("contender", "work", "space", None), 0);
    let bound = book(&mut rig, &first, 0).unwrap();
    let assignment = &bound.assignments()[0];
    let original = rig.command(&first, assignment.node_id().clone());
    rig.activate(&original, 0);
    let end = rig
        .control
        .scheduled_task(&first)
        .unwrap()
        .decision()
        .ends_at()
        .unwrap()
        .as_millis();
    let at = end + 3;
    let (exit, proof) = match trace {
        "early_completion" => (end - 1, Some(end - 1)),
        "late_proof" => (end + 1, Some(end + 2)),
        "overrun" => (at + 10 + round % 7, None),
        _ => unreachable!(),
    };
    let mut runtime = RuntimeExecutionManager::default();
    let original_id = offer(&mut runtime, &original, assignment.resource_ids());
    let mut starts = Vec::new();
    deliver(&mut rig, &mut runtime, &mut starts, 0, exit);
    if let Some(observed) = proof {
        rig.settle(&first, observed);
    }
    let allocations = rig.control.allocation_snapshot(ms(at)).unwrap();
    let expired = rig.control.expired_topology_targets(ms(at));
    // Build the availability view independently from ground truth and original Runtime history.
    let mut calendar = make_rig();
    if proof.is_none() && arm == "hold" {
        let reservation = calendar.submit(plan("original", "work", "space", None), 0);
        let held = book(&mut calendar, &reservation, 0).unwrap();
        let command = calendar.command(&reservation, held.assignments()[0].node_id().clone());
        calendar.activate(&command, 0);
    }
    let demand = calendar.submit(plan("second-admission", "work", "space", None), 0);
    // Retry addresses the original worker. A contender addresses the other worker
    // whose Space footprint intersects it. Both lease arms see the identical restriction.
    let target = if probe == "retry" {
        original.node_id().clone()
    } else {
        NodeId::new("b").unwrap()
    };
    calendar
        .control
        .set_actor_candidate_restriction(
            demand.mission_id().clone(),
            ActorId::new("actor").unwrap(),
            BTreeSet::from([target.clone()]),
            format!("sha256:{}", "a".repeat(64)),
        )
        .unwrap();
    let (disposition, admitted) = match book(&mut calendar, &demand, at) {
        Ok(next) if !next.assignments().is_empty() => {
            let a = &next.assignments()[0];
            assert_eq!(a.node_id(), &target);
            let task = if probe == "retry" { &first } else { &other };
            let command = rig.command(task, a.node_id().clone());
            let decision = if probe == "retry" && identity == "same" {
                format!(
                    "{:?}",
                    runtime
                        .prepare_dispatch(original_id.clone(), command, a.resource_ids().to_vec())
                        .unwrap()
                )
            } else {
                offer(&mut runtime, &command, a.resource_ids());
                "Route".into()
            };
            (decision, true)
        }
        Ok(_) => ("future".into(), false),
        Err(OrchestrationError::SchedulingDeferred(
            reason
            @ (SchedulingDeferral::NoFeasibleInterval | SchedulingDeferral::ResourceConflict),
        )) => (reason.as_str().into(), false),
        Err(e) => panic!("unexpected second admission: {e}"),
    };
    deliver(&mut rig, &mut runtime, &mut starts, at, at + 8);
    let attempts = runtime.attempt_history();
    let unique: BTreeSet<_> = starts.iter().map(|s| &s.intent).collect();
    let authorized: BTreeSet<_> = attempts.iter().map(|a| a.command().task_ref()).collect();
    let overlaps = starts
        .iter()
        .enumerate()
        .map(|(i, s)| {
            starts[..i]
                .iter()
                .filter(|p| {
                    p.station == s.station
                        && p.node != s.node
                        && p.entered_ms < s.exits_ms
                        && s.entered_ms < p.exits_ms
                })
                .count()
        })
        .sum::<usize>();
    json!({"suite":"safety","arm":arm,"round":round,"probe":probe,"identity":identity,"trace":trace,
        "probe_ms":at,"booking_end_ms":end,"original_attempt":original_id,"original_node":original.node_id(),
        "original_task":first,"proof_ms":proof,"second_admission":admitted,"wait_lower_bound_ms":if admitted {0}else{exit.saturating_sub(at)},
        "topology":registry,"original_allocations_at_probe":allocations.allocations().iter().map(|a|json!({"resource":a.resource_id(),"task":a.task_ref(),"group":a.group_id(),"role":a.role_id()})).collect::<Vec<_>>(),"original_expired_targets":expired,
        "probe_disposition":disposition,"runtime_attempt_count":attempts.len(),"duplicate_attempts":attempts.len()-authorized.len(),
        "simulated_start_count":starts.len(),"duplicate_starts":starts.len()-unique.len(),"spatial_violation_count":overlaps,
        "starts":starts,"attempts":attempts.iter().map(|a|json!({"attempt":a.execution_id(),"task":a.command().task_ref(),"node":a.command().node_id()})).collect::<Vec<_>>(),
        "min_inter_robot_dist_m":null})
}

pub(super) fn run(round: u64) -> Vec<Value> {
    let mut rows = Vec::new();
    for trace in ["early_completion", "overrun", "late_proof"] {
        for (probe, identity) in [
            ("contender", "distinct_intent"),
            ("retry", "same"),
            ("retry", "new"),
        ] {
            for arm in ["hold", "auto_release"] {
                rows.push(trial(round, arm, probe, identity, trace));
            }
        }
    }
    rows
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn lease_and_retry_identity_vary_independently_on_three_traces() {
        for r in run(0) {
            let admit = r["trace"] != "overrun" || r["arm"] == "auto_release";
            assert_eq!(r["second_admission"], admit);
            assert_eq!(
                r["simulated_start_count"],
                1 + usize::from(admit && r["identity"] != "same")
            );
            assert_eq!(
                r["duplicate_starts"],
                usize::from(admit && r["identity"] == "new")
            );
            assert_eq!(
                r["spatial_violation_count"],
                usize::from(admit && r["trace"] == "overrun" && r["probe"] == "contender")
            );
        }
    }
}
