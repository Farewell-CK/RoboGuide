//! Explicit recovery-administrator intent for one current, repeatable physical attempt.

use crate::*;
use runtime::{ActorTakeoverPhase, RecoveryStopDisposition};

/// Reads the retained intent alongside Runtime's original stop proof and exclusive deadline.
pub(crate) fn view(
    controller: &ControllerState,
    id: &str,
    now: domain::TimestampMs,
) -> Option<serde_json::Value> {
    let intent = controller.bridge.actor_takeover(id)?;
    let disposition = controller.bridge.execution_recovery_disposition(id, now);
    let state = match intent.phase {
        ActorTakeoverPhase::Consumed => "consumed",
        ActorTakeoverPhase::Invalidated => "invalidated",
        ActorTakeoverPhase::Pending => match disposition {
            RecoveryStopDisposition::Aborted => "aborted",
            RecoveryStopDisposition::OriginalTerminal | RecoveryStopDisposition::Superseded => {
                "invalidated"
            }
            _ if now.as_millis() >= intent.deadline_ms => "expired",
            RecoveryStopDisposition::AwaitingStop => "awaiting_stop",
            _ => "awaiting_standby",
        },
    };
    Some(serde_json::json!({
        "execution_id":id, "target":intent.target, "requested_at_ms":intent.requested_at_ms,
        "deadline_ms":intent.deadline_ms, "state":state, "consumed":intent.phase == ActorTakeoverPhase::Consumed,
    }))
}

/// Admits the exact original stop and standby together. With an existing released stop, drives the
/// same recovery pipeline immediately inside the enclosing application writer transaction.
pub(crate) fn request(
    controller: &mut ControllerState,
    id: &str,
    request: &controller_http::ActorTakeoverCommand,
    now: domain::TimestampMs,
    events: &mut state::SqliteEventLog,
) -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
    let original = controller
        .bridge
        .execution_command(id)
        .ok_or("unknown takeover execution")?
        .clone();
    let mission = controller
        .orchestrator
        .execution(original.mission_id())
        .ok_or("missing Mission")?;
    if mission.lifecycle() != orchestration::MissionExecutionLifecycle::Running
        || mission.isolation().is_some()
        || mission.is_crash_loop_quarantined()
        || super::plan_revision::blocks_mission(controller, original.mission_id())
        || controller
            .bridge
            .group_recovery_holds_dispatch(original.group_id(), now)
        || controller.safety_stops.contains_key(id)
        || mission.group_id() != original.group_id()
        || original.node_id().as_str() != request.expected_node_id
        || controller.bridge.current_task_attempt_id(
            original.group_id(),
            original.task_ref(),
            original.role_id(),
        ) != Some(id)
    {
        return Err(
            "takeover requires the current original owner in an available running Mission".into(),
        );
    }
    let stop = controller.bridge.execution_recovery_stop(id);
    if let Some(stop) = stop {
        if stop.max_replacements != request.max_replacements
            || !matches!(
                controller.bridge.execution_recovery_disposition(id, now),
                RecoveryStopDisposition::AwaitingStop
                    | RecoveryStopDisposition::StopConfirmed
                    | RecoveryStopDisposition::ReplacementPending
            )
        {
            return Err(
                "original stop is no longer available or its fixed replacement ceiling differs"
                    .into(),
            );
        }
        if let Some(scope) = controller.bridge.actor_takeover(id) {
            if scope.phase == ActorTakeoverPhase::Pending
                && now.as_millis() < scope.deadline_ms
                && scope.target.previous_entity_id.as_str() == request.previous_entity_id
                && scope.target.replacement_entity_id.as_str() == request.replacement_entity_id
                && scope.target.evidence_digest == request.evidence_digest
                && scope.timeout_ms == request.timeout_ms
            {
                return Ok(());
            }
            return Err(
                "takeover already recorded for this attempt with a closed or conflicting purpose"
                    .into(),
            );
        }
    } else if controller.bridge.attempt_cancellation_pending(id) {
        return Err("original attempt already has another cancellation purpose".into());
    }
    let task = mission
        .plan()
        .task_graph()
        .task(original.task_ref().task_id())
        .ok_or("missing original Task")?;
    let role = task
        .requirement()
        .roles()
        .iter()
        .find(|role| role.role_id() == original.role_id())
        .ok_or("missing original Role")?;
    let operation = task
        .execution_intent(original.role_id())
        .ok_or("missing accepted operation")?
        .operation();
    if operation != original.intent().operation()
        || !controller.bridge.execution_recovery_supported(&original)
    {
        return Err("original operation lacks its unchanged stop and repeat declaration".into());
    }
    let control = controller.bridge.control();
    let target = control.preview_actor_takeover(
        original.group_id(),
        task.requirement(),
        role.role_id(),
        original.node_id(),
        domain::PhysicalEntityId::new(&request.previous_entity_id)?,
        domain::PhysicalEntityId::new(&request.replacement_entity_id)?,
        request.evidence_digest.clone(),
    )?;
    if !control.actor_takeover_standby_ready(
        &controller.bridge.decision_state(),
        &target,
        role,
        operation,
        now,
    ) {
        return Err("standby does not satisfy current Role, operation, resources or execution-recovery declaration".into());
    }
    let released = stop.is_some_and(|stop| stop.release_authorized);
    let need = if released {
        let need = control
            .pending_role_recoveries()
            .into_iter()
            .find(|need| {
                need.group_id() == original.group_id()
                    && need.task_ref() == original.task_ref()
                    && need.role_id() == original.role_id()
                    && need.current_node_id() == original.node_id()
            })
            .ok_or("the stopped original Role is no longer unbound")?;
        if !controller.bridge.recovery_release_permitted(&need, now) {
            return Err("original Role lacks current unexpired physical-stop proof".into());
        }
        Some(need)
    } else {
        controller.bridge.request_execution_recovery(
            id,
            original.node_id(),
            now,
            stop.map_or(request.timeout_ms, |s| s.timeout_ms),
            request.max_replacements,
        )?;
        None
    };
    controller
        .bridge
        .attach_actor_takeover(id, target, now, request.timeout_ms)?;
    if let Some(need) = need {
        super::recovery::resume_role_recovery(
            controller,
            &need,
            now,
            original.correlation_id(),
            events,
        )?;
        super::drive_rebound_attempts(controller, now, original.correlation_id())?;
        if let Some(error) = events.take_error()? {
            return Err(format!("takeover event write failed: {error}").into());
        }
    }
    Ok(())
}
