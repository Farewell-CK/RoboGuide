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

fn trial(round: u64, arm: &str, probe: &str) -> Value {
    let duration = 10 + round % 9;
    let mut rig = Rig::new(&["a", "b"], ResourceKind::Space);
    let registry = topology(duration);
    rig.control
        .accept_resource_topology_registry(registry.clone(), 0)
        .unwrap();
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
    let at = end + round % 3;
    let mut runtime = RuntimeExecutionManager::default();
    let original_id = offer(&mut runtime, &original, assignment.resource_ids());
    let mut starts = Vec::new();
    deliver(&mut rig, &mut runtime, &mut starts, 0, at + 10 + round % 7);
    let expired = rig.control.expired_topology_targets(ms(at));
    assert!(expired.iter().any(|(_, task, _)| task == &first));
    let allocations = rig.control.allocation_snapshot(ms(at)).unwrap();
    let disposition = if arm == "hold" {
        if probe == "retry" {
            // Same immutable Execute identity while its original result is outstanding.
            let decision = runtime
                .prepare_dispatch(
                    original_id,
                    original.clone(),
                    assignment.resource_ids().to_vec(),
                )
                .unwrap();
            format!("{decision:?}")
        } else {
            match book(&mut rig, &other, at) {
                Ok(next) if !next.assignments().is_empty() => {
                    let a = &next.assignments()[0];
                    let command = rig.command(&other, a.node_id().clone());
                    rig.activate(&command, at);
                    offer(&mut runtime, &command, a.resource_ids());
                    "bound".into()
                }
                Ok(_) => "future".into(),
                Err(OrchestrationError::SchedulingDeferred(
                    reason @ (SchedulingDeferral::NoFeasibleInterval
                    | SchedulingDeferral::ResourceConflict),
                )) => reason.as_str().into(),
                Err(e) => panic!("unrelated admission failure: {e}"),
            }
        }
    } else {
        // The reference booking table expires the sole station lease on its half-open end.
        // A timeout retry of unfinished work receives a new attempt; a waiting job is a separate intent.
        if at >= end {
            let task = if probe == "retry" { &first } else { &other };
            let standby = NodeId::new("b").unwrap();
            let command = rig.command(task, standby);
            offer(
                &mut runtime,
                &command,
                &[ResourceId::new("slot-b").unwrap()],
            );
            "lease-expired/new-attempt"
        } else {
            "lease-held"
        }
        .into()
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
    json!({"suite":"safety","arm":arm,"round":round,"probe":probe,"probe_ms":at,"booking_end_ms":end,
        "topology":registry,"original_allocations_at_probe":allocations.allocations().iter().map(|a|json!({"resource":a.resource_id(),"task":a.task_ref(),"group":a.group_id(),"role":a.role_id()})).collect::<Vec<_>>(),"original_expired_targets":expired,
        "probe_disposition":disposition,"physical_dispatch_count":attempts.len(),"duplicate_dispatches":attempts.len()-authorized.len(),
        "local_action_start_count":starts.len(),"duplicate_starts":starts.len()-unique.len(),"spatial_violation_count":overlaps,
        "starts":starts,"attempts":attempts.iter().map(|a|json!({"attempt":a.execution_id(),"task":a.command().task_ref(),"node":a.command().node_id()})).collect::<Vec<_>>(),
        "min_inter_robot_dist_m":null,"details":{"unavailable_metrics":{"min_inter_robot_dist_m":"station occupancy only; no trajectory"}}})
}

pub(super) fn run(round: u64) -> Vec<Value> {
    ["contender", "retry"]
        .into_iter()
        .flat_map(|probe| ["hold", "auto_release"].map(|arm| trial(round, arm, probe)))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn overlap_and_same_intent_repetition_are_independent_counts() {
        for row in run(0) {
            let released = row["arm"] == "auto_release";
            let duplicate = released && row["probe"] == "retry";
            assert_eq!(row["spatial_violation_count"], usize::from(released));
            assert_eq!(row["duplicate_starts"], usize::from(duplicate));
            assert_eq!(row["duplicate_dispatches"], usize::from(duplicate));
        }
    }
}
