//! Standalone initial peer readiness policy and serialized terminal transition.

use crate::*;
use domain::{CoordinationContextId, CoordinationMechanism, TaskExecutionLifecycle};

/// Accepts only decimal milliseconds in the bounded deployment range.
pub(crate) fn parse(value: Option<&std::ffi::OsStr>) -> Result<Option<u64>, String> {
    value
        .map(|raw| {
            raw.to_str()
                .filter(|s| s.bytes().all(|b| b.is_ascii_digit()))
                .and_then(|s| s.parse::<u64>().ok())
                .filter(|ms| (1..=86_400_000).contains(ms))
                .ok_or_else(|| {
                    "ROBOGUIDE_PEER_CHANNEL_READY_TIMEOUT_MS must be 1..86400000".to_string()
                })
        })
        .transpose()
}

/// Runs inside the timer candidate before dispatch. No stop or Unknown is inferred from a deadline.
pub(super) fn expire(
    controller: &mut ControllerState,
    now: domain::TimestampMs,
    correlation: &domain::CorrelationId,
    events: &mut state::SqliteEventLog,
) -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
    let mut expired = BTreeMap::<_, BTreeSet<CoordinationContextId>>::new();
    for (group, context) in controller.bridge.expired_peer_channels(now) {
        expired.entry(group).or_default().insert(context);
    }
    for (id, contexts) in expired {
        let Some(group) = controller.bridge.control().group(&id) else {
            continue;
        };
        let mission = group.mission_id().clone();
        if !matches!(
            group.lifecycle(),
            control::GroupLifecycle::Bound
                | control::GroupLifecycle::Active
                | control::GroupLifecycle::Adapted
        ) || !controller
            .orchestrator
            .execution(&mission)
            .is_some_and(|execution| {
                execution.group_id() == &id
                    && execution.isolation().is_none()
                    && execution.lifecycle() == orchestration::MissionExecutionLifecycle::Running
            })
            || !group.task_executions().any(|task| {
                task.lifecycle() == TaskExecutionLifecycle::Ready
                    && contexts.contains(task.context_id())
                    && task
                        .coupling_mode()
                        .requires(CoordinationMechanism::DirectPeerChannel)
            })
            || !controller.bridge.group_attempts_terminal(&id)
            || super::safety_stop::blocks_release(controller, &mission)
            || super::memory_use::blocks_release(controller, &mission)
            || super::plan_revision::blocks_mission(controller, &mission)
        {
            continue;
        }
        for context in &contexts {
            controller.bridge.fence_peer_channel(&id, context)?;
        }
        controller.orchestrator.fail_peer_waiters(
            &mission,
            &contexts,
            controller.bridge.control_mut(),
            now,
            correlation,
            events,
        )?;
        super::plan_revision::close_terminal(controller, &mission);
    }
    Ok(())
}

/// Disabled is distinct from empty, signed, overflowing or out-of-policy input.
#[test]
fn peer_ready_timeout_requires_bounded_decimal_milliseconds() {
    assert_eq!(parse(None), Ok(None));
    for ms in [1, 86_400_000] {
        assert_eq!(parse(Some(ms.to_string().as_ref())), Ok(Some(ms)));
    }
    for raw in [
        "",
        "0",
        "-1",
        "+1",
        " 1",
        "1s",
        "86400001",
        "18446744073709551616",
    ] {
        assert!(parse(Some(raw.as_ref())).is_err());
    }
}
