//! Ready and rebound Task dispatch orchestration.

use crate::*;
/// Drives dependency-ready Tasks through Control binding and Runtime dispatch.
pub(crate) fn drive_ready_tasks(
    controller: &mut ControllerState,
    timestamp: domain::TimestampMs,
    correlation_id: &domain::CorrelationId,
    events: &mut state::SqliteEventLog,
) -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
    let mut attempted = BTreeSet::new();
    let mut served_round = BTreeSet::new();
    for mission in controller.orchestrator.mission_ids() {
        if controller
            .orchestrator
            .execution(&mission)
            .is_some_and(|execution| {
                controller
                    .bridge
                    .group_recovery_holds_dispatch(execution.group_id(), timestamp)
                    || super::memory_handoff::holds_binding(controller, execution.group_id())
                    || super::plan_revision::blocks_mission(controller, &mission)
                    || super::federation::execution::blocks_mission(controller, &mission)
            })
        {
            attempted.extend(
                controller
                    .orchestrator
                    .dispatchable_tasks(&mission, controller.bridge.control()),
            );
        }
    }
    for _ in 0..orchestration::DISPATCH_TURN_LIMIT {
        let mut selected = controller.orchestrator.next_dispatch_task(
            controller.bridge.control(),
            timestamp,
            &attempted,
            &served_round,
        )?;
        if selected.is_none() && !served_round.is_empty() {
            served_round.clear();
            selected = controller.orchestrator.next_dispatch_task(
                controller.bridge.control(),
                timestamp,
                &attempted,
                &served_round,
            )?;
        }
        let Some(task_ref) = selected else { break };
        let mission = task_ref.mission_id().clone();
        attempted.insert(task_ref.clone());
        served_round.insert(mission.clone());
        run_mission_transition(
            controller,
            &mission,
            orchestration::MissionIsolationSource::ReadyDispatch,
            timestamp,
            correlation_id,
            events,
            |candidate, events| {
                let granted = drive_ready_task(
                    candidate,
                    &mission,
                    &task_ref,
                    timestamp,
                    correlation_id,
                    events,
                )?;
                candidate
                    .orchestrator
                    .record_dispatch_attempt(&task_ref, granted)?;
                Ok(())
            },
        )?;
    }
    Ok(())
}

/// Progresses bounded explicit Mission continuation through the same exact-Task Control path.
pub(crate) fn drive_ready_mission(
    controller: &mut ControllerState,
    mission_id: &domain::MissionId,
    timestamp: domain::TimestampMs,
    correlation_id: &domain::CorrelationId,
    events: &mut state::SqliteEventLog,
) -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
    for task_ref in controller
        .orchestrator
        .dispatchable_tasks(mission_id, controller.bridge.control())
        .into_iter()
        .take(orchestration::DISPATCH_TURN_LIMIT)
    {
        let granted = drive_ready_task(
            controller,
            mission_id,
            &task_ref,
            timestamp,
            correlation_id,
            events,
        )?;
        controller
            .orchestrator
            .record_dispatch_attempt(&task_ref, granted)?;
    }
    Ok(())
}

/// Attempts one attributed logical Task without broadening Control candidates or physical ownership.
fn drive_ready_task(
    controller: &mut ControllerState,
    mission_id: &domain::MissionId,
    task_ref: &domain::TaskRef,
    timestamp: domain::TimestampMs,
    correlation_id: &domain::CorrelationId,
    events: &mut state::SqliteEventLog,
) -> Result<bool, Box<dyn std::error::Error + Send + Sync>> {
    if controller
        .orchestrator
        .execution(mission_id)
        .is_some_and(|mission| {
            controller
                .bridge
                .group_recovery_holds_dispatch(mission.group_id(), timestamp)
                || super::memory_handoff::holds_binding(controller, mission.group_id())
                || super::plan_revision::blocks_mission(controller, mission_id)
                || super::federation::execution::blocks_mission(controller, mission_id)
        })
    {
        return Ok(false);
    }
    let current = controller
        .bridge
        .control()
        .group(
            controller
                .orchestrator
                .execution(mission_id)
                .ok_or_else(|| "Mission disappeared during Task dispatch".to_string())?
                .group_id(),
        )
        .and_then(|group| group.task_execution(task_ref))
        .cloned()
        .ok_or_else(|| "Ready TaskExecution disappeared".to_string())?;
    let unbound = current.assignments().is_empty();
    let prepared = if unbound {
        let booking = super::resource_topology::booking(controller, task_ref)?;
        let state = controller.bridge.decision_state();
        let ControllerState {
            bridge,
            orchestrator,
            ..
        } = controller;
        let preparation = if let Some(booking) = &booking {
            orchestrator.prepare_task_with_duration_estimate(
                mission_id,
                task_ref,
                &state,
                bridge.control_mut(),
                timestamp,
                correlation_id,
                events,
                booking,
            )
        } else {
            orchestrator.prepare_task(
                mission_id,
                task_ref,
                &state,
                bridge.control_mut(),
                timestamp,
                correlation_id,
                events,
            )
        };
        match preparation {
            Ok(prepared) => prepared,
            Err(error) if deferred_dispatch(&error) => return Ok(false),
            Err(error) => return Err(error.into()),
        }
    } else {
        current
    };
    let mut granted = unbound && !prepared.assignments().is_empty();
    let execution = controller
        .orchestrator
        .execution(mission_id)
        .ok_or_else(|| "Mission disappeared during Task dispatch".to_string())?;
    let group_id = execution.group_id().clone();
    let session =
        domain::ExecutionSessionDescriptor::from_plan(execution.plan(), group_id.clone())?;
    let planned = execution
        .plan()
        .task_graph()
        .tasks()
        .iter()
        .find(|task| task.requirement().task_ref() == task_ref)
        .ok_or_else(|| "Task disappeared from MissionPlan during dispatch".to_string())?;
    let intents = prepared
        .assignments()
        .iter()
        .map(|assignment| {
            planned
                .execution_intent(assignment.role_id())
                .cloned()
                .map(|intent| {
                    (
                        assignment.role_id().clone(),
                        assignment.node_id().clone(),
                        intent,
                    )
                })
                .ok_or_else(|| format!("Task role {} has no ExecutionIntent", assignment.role_id()))
        })
        .collect::<Result<Vec<_>, _>>()?;
    for (role_id, node_id, intent) in intents {
        if controller
            .bridge
            .current_attempt_matches_binding(&group_id, task_ref, &role_id, &node_id)
        {
            continue;
        }
        let execution_id = controller
            .bridge
            .allocate_task_attempt_id(&group_id, task_ref, &role_id)?;
        let node_session = session.as_ref().filter(|_| {
            node_accepts_execution_session(controller.bridge.state(), &node_id, &intent)
        });
        let dispatched = controller.bridge.prepare_task_bound_with_session(
            execution_id,
            &group_id,
            task_ref,
            &role_id,
            intent,
            node_session.cloned(),
            timestamp,
            correlation_id.clone(),
        );
        match dispatched {
            Ok(_) => {
                granted = true;
            }
            Err(error) if coordination_dispatch_deferred(&error) => return Ok(granted),
            Err(error) => return Err(error.into()),
        }
    }
    Ok(granted)
}

/// Creates a fresh physical attempt after Control has rebound an active logical Role.
pub(crate) fn drive_rebound_attempts(
    controller: &mut ControllerState,
    timestamp: domain::TimestampMs,
    correlation_id: &domain::CorrelationId,
) -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
    let mut pending = Vec::new();
    for mission_id in controller.orchestrator.mission_ids() {
        let Some(execution) = controller.orchestrator.execution(&mission_id) else {
            continue;
        };
        if execution.isolation().is_some()
            || super::plan_revision::blocks_mission(controller, &mission_id)
        {
            continue;
        }
        let Some(group) = controller.bridge.control().group(execution.group_id()) else {
            continue;
        };
        if group.lifecycle() != control::GroupLifecycle::Adapted {
            continue;
        }
        for task_execution in group
            .task_executions()
            .filter(|task| task.lifecycle() == domain::TaskExecutionLifecycle::Active)
        {
            let Some(planned) = execution
                .plan()
                .task_graph()
                .tasks()
                .iter()
                .find(|task| task.requirement().task_ref() == task_execution.task_ref())
            else {
                continue;
            };
            for assignment in task_execution.assignments() {
                if controller
                    .bridge
                    .current_task_attempt_id(
                        group.group_id(),
                        task_execution.task_ref(),
                        assignment.role_id(),
                    )
                    .and_then(|id| controller.bridge.actor_takeover(id))
                    .is_some_and(|scope| {
                        scope.phase != runtime::ActorTakeoverPhase::Consumed
                            || &scope.target.replacement_node_id != assignment.node_id()
                            || timestamp.as_millis() >= scope.deadline_ms
                    })
                {
                    continue;
                }
                if !controller.bridge.recovery_attempt_permitted(
                    group.group_id(),
                    task_execution.task_ref(),
                    assignment.role_id(),
                    timestamp,
                ) {
                    continue;
                }
                let intent = planned
                    .execution_intent(assignment.role_id())
                    .cloned()
                    .ok_or_else(|| {
                        format!(
                            "rebound role {} has no ExecutionIntent",
                            assignment.role_id()
                        )
                    })?;
                pending.push((
                    group.group_id().clone(),
                    task_execution.task_ref().clone(),
                    assignment.role_id().clone(),
                    intent,
                    assignment.node_id().clone(),
                    domain::ExecutionSessionDescriptor::from_plan(
                        execution.plan(),
                        group.group_id().clone(),
                    )?,
                ));
            }
        }
    }
    for (group_id, task_ref, role_id, intent, node_id, session) in pending {
        let execution_id = controller
            .bridge
            .allocate_task_attempt_id(&group_id, &task_ref, &role_id)?;
        let node_session = session.as_ref().filter(|_| {
            node_accepts_execution_session(controller.bridge.state(), &node_id, &intent)
        });
        match controller.bridge.prepare_task_bound_with_session(
            execution_id,
            &group_id,
            &task_ref,
            &role_id,
            intent,
            node_session.cloned(),
            timestamp,
            correlation_id.clone(),
        ) {
            Ok(_) => {}
            Err(error) if coordination_dispatch_deferred(&error) => {}
            Err(error) => return Err(error.into()),
        }
    }
    Ok(())
}

/// Opt into the additive session field only for the registered owner of this operation.
pub(crate) fn node_accepts_execution_session(
    state: &state::InMemorySharedNodeState,
    node_id: &domain::NodeId,
    intent: &domain::ExecutionIntent,
) -> bool {
    let Some(registration) = state
        .node(node_id)
        .map(domain::NodeStateSnapshot::registration)
    else {
        return false;
    };
    let Some(owner) = registration.operation_owner(intent.operation()) else {
        return false;
    };
    registration.local_systems().iter().any(|system| {
        system.id() == owner
            && system
                .metadata()
                .get(integration::EXECUTION_SESSION_METADATA_KEY)
                .is_some_and(|value| value == integration::EXECUTION_SESSION_METADATA_VALUE)
    })
}

/// Identifies a bound Task waiting for declared Runtime coordination evidence.
fn coordination_dispatch_deferred(error: &IntegrationRuntimeError) -> bool {
    matches!(error, IntegrationRuntimeError::CoordinationNotReady)
}

/// Identifies temporary scheduling failures that should leave a Task Ready for retry.
pub(crate) fn deferred_dispatch(error: &OrchestrationError) -> bool {
    error.scheduling_disposition().deferral().is_some()
}
