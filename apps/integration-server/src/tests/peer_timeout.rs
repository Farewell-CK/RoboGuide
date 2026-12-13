//! Loopback Mission reads and real SQL timer transitions with synthetic compute peers.

use super::*;
use domain::{CorrelationId, MissionId, TimestampMs};
use integration::grpc::v0_4::{
    ExecutionPhase, NodeMessage, PeerChannelReadiness, node_message::Message,
};
use serde_json::json;

/// Real terminal facts retain the exact Node string separately from the Group policy.
#[tokio::test]
async fn mission_reads_committed_task_and_group_reasons() {
    for reason in [
        "recovery_budget_exhausted",
        "checkpoint_generation_stale",
        "compatible_backup_unavailable",
        " 原因\nα  ",
        "",
    ] {
        let mut fixture = stop_recovery::Fixture::new();
        fixture.fact_with_reason(2, ExecutionPhase::Failed, reason, 5);
        let controller = Arc::new(Mutex::new(fixture.controller));
        tick(&controller, &fixture.events, 6);
        let path = "/v1/missions/mission-recovery-driver";
        let (status, view) =
            admission::request(&controller, &fixture.events, "GET", path, b"").await;
        assert!(status.contains("200"), "{view}");
        assert_eq!(view["status"], "Failed", "{view}");
        assert_eq!(view["tasks"][0]["failure_reason"], reason, "{view}");
        assert_eq!(
            view["failure_reason"],
            "Mission execution policy declared final failure"
        );
        assert!(view["failure_state"].is_null());
    }
}

/// Runs one deterministic production timer transaction.
fn tick(controller: &Arc<Mutex<ControllerState>>, log: &state::SqliteEventLog, now: u64) {
    application::drive_application_timer(
        controller,
        log,
        &Arc::new(application::ApplicationWriter::default()),
        TimestampMs::new(now),
        None,
    )
    .unwrap();
}

/// Admits two resource-bearing tasks through HTTP and returns their actual creation time.
async fn submit(
    log: &state::SqliteEventLog,
    timeout: Option<u64>,
) -> (Arc<Mutex<ControllerState>>, u64) {
    let controller = worker_isolation::controller(log);
    let mut control = control::ControlPlane::new();
    let mut state = state::InMemorySharedNodeState::new();
    let now = runtime::SystemMonotonicClock::new().now();
    for name in ["left", "right"] {
        control
            .register_node(
                &mut state,
                recovery_driver_node(name, &format!("cpu-{name}")),
                domain::NodeStatus::new(domain::NodeHealth::Online, now),
                now,
                &CorrelationId::new("nodes").unwrap(),
                &mut log.clone(),
            )
            .unwrap();
    }
    let mut bridge = IntegrationRuntimeBridge::new(
        control,
        state,
        log.clone(),
        integration::GrpcNodeRouter::default(),
    );
    bridge.set_peer_ready_timeout_ms(timeout);
    controller.lock().unwrap().bridge = bridge;
    let operation = json!({"namespace":"compute","name":"work","version":"v1"});
    let tasks = ["a","b"].map(|id| json!({"id":id, "description":"work","depends_on":[], "context_id":"pair",
        "roles":[{"id":id,"actor":id,"context_role":id,"resource_scope":"task","capability":"compute",
        "contract":operation,"resource_kind":"compute","execution":{"capability_contract":operation,"parameters":{}}}]}));
    let body = json!({
        "schema_version":"roboguide.mission-plan/v0.4",
        "mission":{"id":"peer-test","objective":"paired work"},
        "contexts":[{"id":"pair","roles":[{"id":"a","actor":"a"},{"id":"b","actor":"b"}],
            "coupling_mode":"tightly-coupled-cooperation",
            "shared_view":{"bindings":[{"context_role_id":"a","field":"execution"}],"include_freshness":false},
            "peer_channel":{"profile_id":"pair","message_schema":"pair/v1"},
            "relations":[{"id":"guard","kind":"requires-active","source":{"task_id":"a","role_id":"a"},"target":{"task_id":"b","role_id":"b"}}]}],
        "tasks":tasks
    });
    let (status, result) = admission::request(
        &controller,
        log,
        "POST",
        "/v1/missions",
        body.to_string().as_bytes(),
    )
    .await;
    assert!(status.contains("202"), "{status} {result}");
    let accepted = {
        let live = controller.lock().unwrap();
        let execution = live
            .orchestrator
            .execution(&MissionId::new("peer-test").unwrap())
            .unwrap();
        assert_eq!(
            live.bridge.coordination_readiness(
                execution.group_id(),
                execution.plan().contexts()[0].context_id()
            ),
            Some(runtime::CoordinationReadiness::WaitingForPeerChannel)
        );
        assert_eq!(
            live.bridge
                .control()
                .allocation_snapshot(now)
                .unwrap()
                .allocations()
                .len(),
            2
        );
        assert!(live.bridge.attempt_history().is_empty());
        execution.accepted_at().as_millis()
    };
    (controller, accepted)
}

/// Reads only the public Mission view.
async fn view(
    controller: &Arc<Mutex<ControllerState>>,
    log: &state::SqliteEventLog,
) -> serde_json::Value {
    let (status, view) =
        admission::request(controller, log, "GET", "/v1/missions/peer-test", b"").await;
    assert!(status.contains("200"), "{view}");
    view
}

/// Unconfigured channels still wait without dispatch or synthetic reasons.
#[tokio::test]
async fn disabled_preserves_planned_channel() {
    let dir = tempfile::tempdir().unwrap();
    let log = state::SqliteEventLog::open(dir.path().join("events")).unwrap();
    let (controller, start) = submit(&log, None).await;
    tick(&controller, &log, start + 5000);
    let result = view(&controller, &log).await;
    assert_eq!(result["status"], "Running");
    assert_eq!(result["peer_channels"][0]["lifecycle"], "Planned");
    assert!(result.get("failure_reason").is_none());
    assert!(
        controller
            .lock()
            .unwrap()
            .bridge
            .attempt_history()
            .is_empty()
    );
}

/// Reopens the actual stored wrapper without applying any new admission policy.
fn restore(log: &state::SqliteEventLog, now: u64) -> Arc<Mutex<ControllerState>> {
    let saved = log.load_checkpoint().unwrap().unwrap();
    Arc::new(Mutex::new(
        restore_application_wrapper(
            serde_json::from_str(&saved.checkpoint_json).unwrap(),
            log,
            integration::GrpcNodeRouter::default(),
            TimestampMs::new(now),
            Default::default(),
            None,
            None,
        )
        .unwrap(),
    ))
}

/// A restart just before expiry cannot renew the wait. A terminal restart cannot repeat failure.
#[tokio::test]
async fn original_deadline_fences_and_releases_once() {
    for restart in [false, true] {
        let dir = tempfile::tempdir().unwrap();
        let log = state::SqliteEventLog::open(dir.path().join("events")).unwrap();
        let (mut controller, start) = submit(&log, Some(1000)).await;
        if restart {
            controller = restore(&log, start + 998);
        }
        tick(&controller, &log, start + 999);
        assert_eq!(view(&controller, &log).await["status"], "Running");
        tick(&controller, &log, start + 1000);
        for current in [&controller, &restore(&log, start + 1001)] {
            tick(current, &log, start + 1002);
            let result = view(current, &log).await;
            assert_eq!(result["status"], "Failed", "{result}");
            assert_eq!(result["failure_reason"], "peer_channel_not_ready");
            assert_eq!(result["peer_channels"][0]["lifecycle"], "Fenced");
            assert!(
                result["tasks"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .all(|task| task["status"] == "Failed"
                        && task["failure_reason"] == "peer_channel_not_ready")
            );
            let live = current.lock().unwrap();
            assert!(
                live.bridge
                    .control()
                    .allocation_snapshot(TimestampMs::new(start + 1002))
                    .unwrap()
                    .allocations()
                    .is_empty()
            );
            assert!(live.bridge.attempt_history().is_empty());
            assert!(live.bridge.current_unknown_attempts().is_empty());
        }
        let records = log.decoded_events().unwrap();
        let mut failures = (0, 0);
        for event in records {
            match event.payload() {
                domain::EventPayload::ExecutionGroupFailed { reason, .. } => {
                    assert_eq!(reason, "peer_channel_not_ready");
                    failures.0 += 1;
                }
                domain::EventPayload::TaskExecutionFailed { reason, .. } => {
                    assert_eq!(reason.as_deref(), Some("peer_channel_not_ready"));
                    failures.1 += 1;
                }
                _ => {}
            }
        }
        assert_eq!(failures, (1, 2));
    }
}

/// Applies the second acknowledgement at the supplied writer decision time.
fn confirm_pair(
    controller: &Arc<Mutex<ControllerState>>,
    received: u64,
    decision: u64,
) -> Result<(), orchestration::IntegrationRuntimeError> {
    {
        let mut live = controller.lock().unwrap();
        let group = live
            .orchestrator
            .execution(&MissionId::new("peer-test").unwrap())
            .unwrap()
            .group_id()
            .clone();
        let bindings = live
            .bridge
            .control()
            .group(&group)
            .unwrap()
            .task_executions()
            .map(|task| {
                (
                    task.assignments()[0].node_id().to_string(),
                    task.task_ref().task_id().to_string(),
                )
            })
            .collect::<Vec<_>>();
        for (index, (node_id, role)) in bindings.into_iter().enumerate() {
            live.bridge.consume_received(
                integration::GrpcNodeEvent::NodeMessage {
                    node_id,
                    session_id: "session".into(),
                    message: NodeMessage {
                        message: Some(Message::PeerChannelReadiness(PeerChannelReadiness {
                            session_id: "session".into(),
                            sequence: 1,
                            group_id: group.to_string(),
                            context_id: "pair".into(),
                            context_role_id: role,
                            channel_instance_id: "instance".into(),
                            profile_id: "pair".into(),
                            message_schema: "pair/v1".into(),
                            ready: true,
                            valid_for_ms: 60_000,
                            local_system_id: "fixture-runtime".into(),
                        })),
                    },
                },
                TimestampMs::new(received),
                TimestampMs::new(if index == 0 { received } else { decision }),
                &CorrelationId::new("ready").unwrap(),
            )?;
        }
    }
    Ok(())
}

/// A queued confirmation cannot establish readiness at expiry or break the shared writer.
#[tokio::test]
async fn late_pair_is_rejected_and_cold_overdue_wait_expires() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("events");
    let log = state::SqliteEventLog::open(&path).unwrap();
    let (controller, start) = submit(&log, Some(1000)).await;
    assert!(matches!(
        confirm_pair(&controller, start + 999, start + 1000),
        Err(orchestration::IntegrationRuntimeError::FactRejected(_))
    ));
    tick(&controller, &log, start + 999);
    drop(controller);
    drop(log);
    let log = state::SqliteEventLog::open(&path).unwrap();
    let cold = restore(&log, start + 1200);
    cold.lock()
        .unwrap()
        .bridge
        .set_peer_ready_timeout_ms(Some(60_000));
    tick(&cold, &log, start + 1200);
    let result = view(&cold, &log).await;
    assert_eq!(result["failure_reason"], "peer_channel_not_ready");
    assert_eq!(result["peer_channels"][0]["lifecycle"], "Fenced");
    assert!(cold.lock().unwrap().bridge.attempt_history().is_empty());
}

/// Sends actual ownership-qualified peer observations for the bound compute nodes.
#[tokio::test]
async fn bilateral_ready_before_deadline_allows_dispatch() {
    let dir = tempfile::tempdir().unwrap();
    let log = state::SqliteEventLog::open(dir.path().join("events")).unwrap();
    let (controller, start) = submit(&log, Some(1000)).await;
    confirm_pair(&controller, start + 999, start + 999).unwrap();
    tick(&controller, &log, start + 1000);
    let result = view(&controller, &log).await;
    assert_eq!(result["status"], "Running", "{result}");
    assert_eq!(result["peer_channels"][0]["lifecycle"], "Ready");
    assert!(
        !controller
            .lock()
            .unwrap()
            .bridge
            .attempt_history()
            .is_empty()
    );
}

/// Both encoders fence old readers only while Runtime actually retains an initial deadline.
#[tokio::test]
async fn peer_deadline_requires_an_aware_inner_checkpoint() {
    for timeout in [None, Some(1000)] {
        let dir = tempfile::tempdir().unwrap();
        let log = state::SqliteEventLog::open(dir.path().join("events")).unwrap();
        let (controller, start) = submit(&log, timeout).await;
        let wrapper: ServerCheckpoint =
            serde_json::from_str(&log.load_checkpoint().unwrap().unwrap().checkpoint_json).unwrap();
        assert_eq!(wrapper.schema, SERVER_CHECKPOINT_SCHEMA);
        let mut inner: serde_json::Value = serde_json::from_str(&wrapper.integration_json).unwrap();
        let timed = "roboguide.controller-checkpoint/v24";
        let (expected, wrong) = if timeout.is_some() {
            (timed, INTEGRATION_CHECKPOINT_SCHEMA)
        } else {
            (INTEGRATION_CHECKPOINT_SCHEMA, timed)
        };
        assert_eq!(inner["schema"], expected);
        {
            let live = controller.lock().unwrap();
            assert_eq!(
                live.bridge.checkpoint_json().unwrap(),
                wrapper.integration_json
            );
            assert!(live.bridge.checkpoint_json_for_schema(wrong).is_err());
            let mut out = String::new();
            assert!(
                live.bridge
                    .write_checkpoint_json_escaped(wrong, &mut out)
                    .is_err()
            );
            assert!(out.is_empty());
        }
        inner["schema"] = json!(wrong);
        assert!(matches!(
            IntegrationRuntimeBridge::restore_from_checkpoint(
                &inner.to_string(), log.clone(), integration::GrpcNodeRouter::default(),
                TimestampMs::new(start + 1),
            ),
            Err(orchestration::IntegrationRuntimeError::Checkpoint(message))
                if message.contains("peer readiness deadlines")
        ));
        confirm_pair(&controller, start + 2, start + 2).unwrap();
        assert_eq!(
            controller
                .lock()
                .unwrap()
                .bridge
                .checkpoint_schema()
                .unwrap(),
            INTEGRATION_CHECKPOINT_SCHEMA
        );
    }
}
