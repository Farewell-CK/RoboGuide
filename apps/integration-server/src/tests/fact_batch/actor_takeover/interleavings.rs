//! Interleavings on the original actor, its standby and unrelated reservations.

use super::*;

/// A normal cancellation owns both live roles even if a standby was already requested.
#[tokio::test]
async fn audit_unknown_cancel_serializes_with_takeover_in_both_orders() {
    for takeover_first in [false, true] {
        let (mut f, id) = running(true, actor_node).await;
        report(&mut f, 0, &id, 2, wire::ExecutionPhase::Unknown, 5).await;
        if takeover_first {
            assert_eq!(
                http(&f, "recovery-admin", "POST", &id, "takeover", &request())
                    .await
                    .0,
                202
            );
        }
        let (code, body) = http(&f, "operator", "POST", &id, "cancel", &json!({})).await;
        assert_eq!(code, 202, "{body}");
        let stops = serde_json::to_value(&f.controller.lock().unwrap().safety_stops).unwrap();
        assert_eq!(stops.as_object().unwrap().len(), 2);
        {
            let live = f.controller.lock().unwrap();
            for attempt in live.bridge.attempt_history() {
                let command = attempt.command();
                let stop = &stops[attempt.execution_id()]["record"];
                let identity = &stop["identity"];
                assert_eq!(identity["execution_id"], attempt.execution_id());
                assert_eq!(identity["group_id"], command.group_id().as_str());
                assert_eq!(identity["role_id"], command.role_id().as_str());
                assert_eq!(
                    identity["task_ref"],
                    serde_json::to_value(command.task_ref()).unwrap()
                );
                assert_eq!(
                    identity["execution_generation"],
                    live.bridge
                        .current_attempt_generation(
                            command.group_id(),
                            command.task_ref(),
                            command.role_id()
                        )
                        .unwrap()
                );
                assert_eq!(stop["deadline"], stops[&id]["record"]["deadline"]);
                assert!(stop["deadline"].as_u64().unwrap() > 5);
            }
        }
        assert_eq!(
            http(&f, "recovery-admin", "POST", &id, "takeover", &request())
                .await
                .0,
            409
        );
        let original_checkpoint = f.events.load_checkpoint().unwrap();
        let original_cursor = f.events.latest_sequence().unwrap();
        let journal_count = f.events.control_command_count().unwrap();
        let replay = http(&f, "operator", "POST", &id, "cancel", &json!({})).await;
        assert_eq!(replay, (202, body.clone()));
        assert_eq!(f.events.control_command_count().unwrap(), journal_count);
        assert_eq!(f.events.latest_sequence().unwrap(), original_cursor);
        assert_eq!(f.events.load_checkpoint().unwrap(), original_checkpoint);
        assert_eq!(
            serde_json::to_value(&f.controller.lock().unwrap().safety_stops).unwrap(),
            stops
        );
        report(&mut f, 0, &id, 3, wire::ExecutionPhase::Cancelled, 6).await;
        held(&f);
        let terminal_checkpoint = f.events.load_checkpoint().unwrap();
        assert_eq!(
            http(&f, "operator", "POST", &id, "cancel", &json!({})).await,
            (202, body)
        );
        assert_eq!(f.events.load_checkpoint().unwrap(), terminal_checkpoint);
        let live = f.controller.lock().unwrap();
        assert!(application::safety_stop::blocks_release(
            &live,
            &domain::MissionId::new("takeover-mission").unwrap()
        ));
        assert_eq!(
            live.bridge
                .control()
                .allocation_snapshot(TimestampMs::new(6))
                .unwrap()
                .allocations()
                .len(),
            2
        );
    }
}

/// Two independent request streams converge on one original intent and one replacement attempt.
#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn audit_duplicate_takeovers_share_one_stop_and_one_standby() {
    let (mut f, id) = running(true, actor_node).await;
    let command = request();
    let send = || http(&f, "recovery-admin", "POST", &id, "takeover", &command);
    let gate = f.gate.clone();
    let (locked, ready) = std::sync::mpsc::sync_channel(0);
    let blocker = std::thread::spawn(move || {
        let _turn = gate.lock().unwrap();
        locked.send(()).unwrap();
        let deadline = std::time::Instant::now() + Duration::from_secs(5);
        while gate.queued_turns_for_test() < 2 {
            assert!(
                std::time::Instant::now() < deadline,
                "two handlers must reach the actual writer"
            );
            std::thread::yield_now();
        }
    });
    ready.recv().unwrap();
    let runtime = tokio::runtime::Handle::current();
    let (first, second) = std::thread::scope(|scope| {
        let a = scope.spawn(|| runtime.block_on(send()));
        let b = scope.spawn(|| runtime.block_on(send()));
        (a.join().unwrap(), b.join().unwrap())
    });
    blocker.join().unwrap();
    assert_eq!((first.0, second.0), (202, 202));
    assert_eq!(first.1["stop_intent"], second.1["stop_intent"]);
    held(&f);
    report(&mut f, 0, &id, 2, wire::ExecutionPhase::Cancelled, 6).await;
    let standby = next_execute(&mut f, 1).await;
    report(&mut f, 0, &id, 2, wire::ExecutionPhase::Cancelled, 7).await;
    assert_eq!(transfer_count(&f), 1);
    let live = f.controller.lock().unwrap();
    let history = live.bridge.attempt_history();
    let on_standby: Vec<_> = history
        .iter()
        .filter(|a| a.command().node_id().as_str() == "node-b")
        .map(|a| a.execution_id())
        .collect();
    assert_eq!(on_standby, [standby.as_str()]);
}

/// An original stop's exclusive deadline stays fixed across SQLite reopen and reconnect.
#[tokio::test]
async fn audit_takeover_deadline_equality_after_reconnect() {
    for delta in [-1, 0, 1] {
        let (mut f, id) = running(true, actor_node).await;
        report(&mut f, 0, &id, 2, wire::ExecutionPhase::Unknown, 5).await;
        let mut req = request();
        req["timeout_ms"] = 10.into();
        let (code, body) = http(&f, "recovery-admin", "POST", &id, "takeover", &req).await;
        assert_eq!(code, 202);
        let deadline = body["stop_intent"]["deadline_ms"].as_u64().unwrap();
        let mut f = restart(f, actor_node).await;
        let at = deadline.checked_add_signed(delta).unwrap();
        report(&mut f, 0, &id, 3, wire::ExecutionPhase::Cancelled, at).await;
        let (status, view) = http(&f, "viewer", "GET", &id, "recovery", &Value::Null).await;
        assert_eq!(status, 200);
        if delta < 0 {
            let standby = next_execute(&mut f, 1).await;
            assert_ne!(standby, id);
            assert_eq!(transfer_count(&f), 1);
            continue;
        }
        assert_eq!(view["actor_takeover"]["state"], "expired");
        assert_eq!(view["stop_intent"]["deadline_ms"], deadline);
        assert_eq!(view["stop_intent"]["release_authorized"], false);
        held(&f);
    }
}

/// Reserve the remaining CPU for a different Mission before its activation window opens.
fn reserve_future(f: &Fixture) -> domain::TaskRef {
    let contract = json!({"namespace":"compute","name":"work","version":"v1"});
    let plan = decode_mission_plan(&json!({
        "schema_version":"roboguide.mission-plan/v0.6",
        "mission":{"id":"future-mission","objective":"scheduled work"},
        "contexts":[{"id":"ctx","roles":[{"id":"worker","actor":"worker"}],"relations":[]}],
        "tasks":[{"id":"later","description":"later","context_id":"ctx","depends_on":[],
            "timing":{"earliest_start_offset_ms":100,"latest_start_offset_ms":200,
                "completion_deadline_offset_ms":300,"estimated_duration_ms":50},
            "satisfaction":{"basis":"execution-report"},
            "roles":[{"id":"worker","actor":"worker","capability":"compute","contract":contract,
                "context_role":"worker","resource_scope":"task","resources":[{"kind":"compute","units":1}],
                "execution":{"capability_contract":contract,"parameters":{}}}]}]
    }).to_string()).unwrap();
    let task = plan.task_graph().tasks()[0]
        .requirement()
        .task_ref()
        .clone();
    let mut live = f.controller.lock().unwrap();
    let ControllerState {
        orchestrator,
        bridge,
        ..
    } = &mut *live;
    let trace = domain::CorrelationId::new("future-calendar").unwrap();
    let now = TimestampMs::new(4);
    f.events.begin_batch().unwrap();
    orchestrator
        .submit(
            plan,
            domain::ExecutionGroupId::new("future-group").unwrap(),
            bridge.control_mut(),
            now,
            &trace,
            &mut f.events.clone(),
        )
        .unwrap();
    orchestrator
        .prepare_task(
            task.mission_id(),
            &task,
            &bridge.decision_state(),
            bridge.control_mut(),
            now,
            &trace,
            &mut f.events.clone(),
        )
        .unwrap();
    f.events
        .save_checkpoint(
            SERVER_CHECKPOINT_SCHEMA,
            &server_checkpoint_json(&live).unwrap(),
        )
        .unwrap();
    f.events.commit_batch().unwrap();
    task
}

/// Open the same SQLite checkpoint with an unresolved stop and a different Mission's future claim.
#[tokio::test]
async fn audit_cold_stop_unknown_and_future_share_one_checkpoint() {
    /// Declares a stop-evidence source on the original worker so its stop stays in flight.
    fn with_stop_source(index: usize) -> wire::NodeRegistration {
        let mut node = actor_node(index);
        if index == 0 {
            let safety = no_effects_registration(index);
            node.node_contract_version = safety.node_contract_version;
            node.local_systems[0]
                .metadata
                .extend(safety.local_systems[0].metadata.clone());
            node.state_exports = safety.state_exports;
            node.state_exports[0].object_id = node.node_id.clone();
        }
        node
    }
    let (mut f, original) = running(true, with_stop_source).await;
    let future = reserve_future(&f);
    report(&mut f, 0, &original, 2, wire::ExecutionPhase::Unknown, 5).await;
    assert_eq!(
        http(&f, "operator", "POST", &original, "cancel", &json!({}))
            .await
            .0,
        202
    );
    let snapshot = |f: &Fixture| {
        let live = f.controller.lock().unwrap();
        let control = live.bridge.control();
        let mission = domain::MissionId::new("takeover-mission").unwrap();
        assert!(application::safety_stop::blocks_release(&live, &mission));
        let command = live.bridge.execution_command(&original).unwrap();
        assert!(live.bridge.current_unknown_attempts().contains(command));
        assert_eq!(live.bridge.attempt_history().len(), 2);
        live.orchestrator
            .validate_control_authority(control)
            .unwrap();
        let reservation = control.scheduled_task(&future).unwrap();
        assert_eq!(reservation.decision().starts_at(), TimestampMs::new(104));
        let allocations = control.allocation_snapshot(TimestampMs::new(8)).unwrap();
        assert_eq!(allocations.allocations().len(), 2);
        let stops = serde_json::to_value(&live.safety_stops).unwrap();
        assert_eq!(stops[&original]["record"]["phase"], "stop_requested");
        (
            serde_json::to_value(reservation).unwrap(),
            allocations,
            stops,
        )
    };
    let before = snapshot(&f);
    let original_events = f.events.decoded_events().unwrap();
    let f = restart(f, with_stop_source).await;
    assert_eq!(before, snapshot(&f));
    assert!(
        f.events
            .decoded_events()
            .unwrap()
            .starts_with(&original_events)
    );
    held(&f);
}
