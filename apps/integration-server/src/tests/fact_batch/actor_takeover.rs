//! Explicit Actor takeover through the HTTP writer, durable SQLite and three real Node sessions.

mod interleavings;

use super::*;
use domain::TimestampMs;
use serde_json::{Value, json};
use tokio::io::{AsyncReadExt, AsyncWriteExt};

/// Declares two interchangeable workers and a third active observer with its own operation.
fn actor_node(index: usize) -> wire::NodeRegistration {
    let mut node = registration(index);
    node.node_id = ["node-a", "node-b", "node-c"][index].into();
    let mut operations = vec!["work"];
    if index == 2 {
        operations.push("watch");
        let mut profile = node.capability_profiles[0].clone();
        profile.contract = "compute.watch@v1".into();
        node.capability_profiles.push(profile);
        let mut support = node.operation_support[0].clone();
        support.operation.as_mut().unwrap().name = "watch".into();
        node.operation_support.push(support);
    }
    node.local_systems[0].metadata.insert(
        domain::EXECUTION_RECOVERY_METADATA_KEY.into(),
        json!({"schema_version":domain::EXECUTION_RECOVERY_PROFILE_SCHEMA,
            "operations":operations.iter().map(|name| json!({
                "operation":{"namespace":"compute","name":name,"version":"v1"},
                "stop_scope":"execution","continuation":"repeat-after-stop"})).collect::<Vec<_>>()
        })
        .to_string(),
    );
    node
}

/// Keeps the same transport and capabilities while omitting the standby recovery declaration.
fn undeclared(index: usize) -> wire::NodeRegistration {
    let mut node = actor_node(index);
    if index == 1 {
        node.local_systems[0].metadata.clear();
    }
    node
}

/// Supplies the original or a later deployment-owned topology to the real Control plane.
fn registry(revision: u64) -> domain::PhysicalEntityRegistrySnapshot {
    domain::PhysicalEntityRegistrySnapshot::new(
        domain::PhysicalEntityRegistryId::new("fleet").unwrap(),
        revision,
        domain::PhysicalEntityRoutingProfile::OneRoutableEntityPerNode,
        ["a", "b", "c"]
            .into_iter()
            .map(|id| {
                domain::PhysicalEntityRegistration::new(
                    domain::PhysicalEntityId::new(format!("entity-{id}")).unwrap(),
                    domain::NodeId::new(format!("node-{id}")).unwrap(),
                )
            })
            .collect(),
    )
    .unwrap()
}

/// Builds a resource-bearing workflow whose downstream Task reuses the worker Actor.
fn plan() -> domain::MissionPlan {
    let task = |id: &str, actor: &str, operation: &str, deps: &[&str]| {
        let contract = json!({"namespace":"compute","name":operation,"version":"v1"});
        json!({"id":id,"description":id,"context_id":"ctx","depends_on":deps,
            "roles":[{"id":actor,"actor":actor,"capability":"compute","contract":contract,
                "context_role":actor,"resource_scope":"task","resource_kind":"compute",
                "execution":{"capability_contract":contract,"parameters":{}}}]})
    };
    decode_mission_plan(&json!({"schema_version":"roboguide.mission-plan/v0.3",
        "mission":{"id":"takeover-mission","objective":"complete two worker tasks"},
        "contexts":[{"id":"ctx","roles":[{"id":"worker","actor":"worker"},{"id":"observer","actor":"observer"}],"relations":[]}],
        "tasks":[task("work","worker","work",&[]), task("other","observer","watch",&[]), task("next","worker","work",&["work"])]
    }).to_string()).unwrap()
}

/// Reads the next execution command that really reached a peer over gRPC.
async fn next_execute(f: &mut Fixture, index: usize) -> String {
    tokio::time::timeout(Duration::from_secs(3), async {
        loop {
            let msg = f.peers[index].incoming.message().await.unwrap().unwrap();
            if let Some(ServerPayload::Execute(command)) = msg.message {
                return command.execution_id;
            }
        }
    })
    .await
    .unwrap_or_else(|_| {
        panic!(
            "missing Execute at peer {index}, attempts {:?}, events {:?}",
            f.controller
                .lock()
                .unwrap()
                .bridge
                .attempt_history()
                .iter()
                .map(|a| (
                    a.command().task_ref().to_string(),
                    a.command().node_id().to_string()
                ))
                .collect::<Vec<_>>(),
            f.events
                .decoded_events()
                .unwrap()
                .iter()
                .rev()
                .take(5)
                .map(|e| e.payload())
                .collect::<Vec<_>>()
        )
    })
}

/// Drives an original owner fact with a deterministic Controller receive clock.
async fn report(
    f: &mut Fixture,
    index: usize,
    id: &str,
    seq: u64,
    phase: wire::ExecutionPhase,
    now: u64,
) {
    let fact = f.execution(index, id, seq, phase, now).await;
    f.run(vec![fact]).unwrap();
}

/// Installs three independent sessions and starts the original Tasks using production scheduling.
async fn running(
    physical: bool,
    registration: fn(usize) -> wire::NodeRegistration,
) -> (Fixture, String) {
    let mut f = Fixture::with_peers(3, registration).await;
    {
        let mut live = f.controller.lock().unwrap();
        f.events.begin_batch().unwrap();
        let ControllerState {
            bridge,
            orchestrator,
            ..
        } = &mut *live;
        if physical {
            bridge
                .control_mut()
                .install_physical_entity_registry(registry(1))
                .unwrap();
        }
        orchestrator
            .submit(
                plan(),
                domain::ExecutionGroupId::new("group-takeover").unwrap(),
                bridge.control_mut(),
                TimestampMs::new(1),
                &domain::CorrelationId::new("admit-takeover").unwrap(),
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
    }
    let mut heartbeats = Vec::new();
    for index in 0..3 {
        heartbeats.push(f.heartbeat(index, 1, 3).await);
    }
    f.run(heartbeats).unwrap();
    let original = next_execute(&mut f, 0).await;
    let observer = next_execute(&mut f, 2).await;
    report(&mut f, 0, &original, 1, wire::ExecutionPhase::Started, 4).await;
    report(&mut f, 2, &observer, 1, wire::ExecutionPhase::Started, 4).await;
    (f, original)
}

/// Exercises the real HTTP parser, principal authorization, SQLite writer and commit-before-flush.
async fn http(
    f: &Fixture,
    role: &str,
    method: &str,
    id: &str,
    action: &str,
    body: &Value,
) -> (u16, Value) {
    let (mut client, mut server) = tokio::io::duplex(64 * 1024);
    let body = if method == "GET" {
        String::new()
    } else {
        body.to_string()
    };
    let request = format!(
        "{method} /v1/executions/{id}/{action} HTTP/1.1\r\nHost: localhost\r\nContent-Length: {}\r\n\r\n{body}",
        body.len()
    );
    let serve = async {
        controller_http::handle_role_test_connection(
            &mut server,
            &f.controller,
            &f.events,
            &f.gate,
            f.clock.as_ref(),
            None,
            None,
            role,
        )
        .await
        .unwrap();
        drop(server);
    };
    let read = async {
        client.write_all(request.as_bytes()).await.unwrap();
        let mut reply = String::new();
        client.read_to_string(&mut reply).await.unwrap();
        let (head, body) = reply.split_once("\r\n\r\n").unwrap();
        (
            head.split_whitespace().nth(1).unwrap().parse().unwrap(),
            serde_json::from_str(body).unwrap(),
        )
    };
    tokio::join!(serve, read).1
}

/// Builds one exact closed command for a fixed source, target and replacement budget.
fn request() -> Value {
    json!({"schema_version":"roboguide.actor-takeover-command/v0.1","expected_node_id":"node-a",
        "previous_entity_id":"entity-a","replacement_entity_id":"entity-b","evidence_digest":format!("sha256:{}","a".repeat(64)),
        "repeat_authorized":true,"timeout_ms":1000,"max_replacements":2})
}

/// Checks the current authoritative Actor and original entity together.
fn owner(f: &Fixture, node: &str) {
    let live = f.controller.lock().unwrap();
    let binding = live
        .bridge
        .control()
        .actor_binding(
            &domain::MissionId::new("takeover-mission").unwrap(),
            &domain::ActorId::new("worker").unwrap(),
        )
        .unwrap();
    assert_eq!(binding.node_id().as_str(), node);
    if let Some(entity) = binding.physical_entity_id() {
        assert_eq!(entity.as_str(), node.replace("node-", "entity-"));
    }
}

/// Verifies original candidate/event attribution and that only one Actor transfer ever committed.
fn transfer_count(f: &Fixture) -> usize {
    f.events
        .decoded_events()
        .unwrap()
        .iter()
        .filter(|event| {
            matches!(
                event.payload(),
                domain::EventPayload::MissionActorTakenOver { .. }
            )
        })
        .count()
}

/// Asserts absence of any standby attempt and preserved original authority before a valid stop.
fn held(f: &Fixture) {
    owner(f, "node-a");
    assert_eq!(transfer_count(f), 0);
    assert!(
        f.controller
            .lock()
            .unwrap()
            .bridge
            .attempt_history()
            .iter()
            .all(|a| a.command().node_id().as_str() != "node-b")
    );
}

/// Restores the actual saved wrapper into a fresh server, SQLite handle, process clock and router.
async fn restart(mut old: Fixture, registration: fn(usize) -> wire::NodeRegistration) -> Fixture {
    let mut fresh = Fixture::with_peers(0, actor_node).await;
    std::mem::swap(&mut old.directory, &mut fresh.directory);
    drop(old);
    fresh.events =
        state::SqliteEventLog::open(fresh.directory.path().join("events.sqlite3")).unwrap();
    let saved: ServerCheckpoint = serde_json::from_str(
        &fresh
            .events
            .load_checkpoint()
            .unwrap()
            .unwrap()
            .checkpoint_json,
    )
    .unwrap();
    validate_isolation_checkpoint_schema(&saved).unwrap();
    fresh.clock.0.store(7, Ordering::Relaxed);
    {
        let mut live = fresh.controller.lock().unwrap();
        *live = restore_application_wrapper(
            saved,
            &fresh.events,
            fresh.router.clone(),
            TimestampMs::new(7),
            ports::NodeLeasePolicy::default(),
            None,
            None,
        )
        .unwrap();
        assert!(!application::safety_stop::validate_restored(&live).unwrap());
        live.bridge
            .control_mut()
            .install_physical_entity_registry(registry(1))
            .unwrap();
        live.bridge
            .control()
            .validate_physical_entity_registry_on_restore()
            .unwrap();
    }
    fresh.enroll(3, registration).await;
    let mut beats = Vec::new();
    for index in 0..3 {
        beats.push(fresh.heartbeat(index, 1, 8).await);
    }
    fresh.run(beats).unwrap();
    fresh
}

/// The running original cannot lose ownership until Cancelled, including across cold restoration.
#[tokio::test]
async fn controlled_takeover_survives_restart_and_routes_downstream() {
    for cold in [false, true] {
        let (mut f, id) = running(true, actor_node).await;
        let (status, accepted) =
            http(&f, "recovery-admin", "POST", &id, "takeover", &request()).await;
        assert_eq!(status, 202, "{accepted}");
        assert_eq!(accepted["command_receipt_is_stop_proof"], false);
        assert_eq!(accepted["actor_takeover"]["state"], "awaiting_stop");
        assert_eq!(accepted["stop_intent"]["release_authorized"], false);
        held(&f);
        if cold {
            f = restart(f, actor_node).await;
        }
        let retry = http(&f, "recovery-admin", "POST", &id, "takeover", &request()).await;
        assert_eq!(retry.0, 202, "{}", retry.1);
        assert_eq!(
            retry.1["stop_intent"]["deadline_ms"],
            accepted["stop_intent"]["deadline_ms"]
        );
        held(&f);
        report(&mut f, 0, &id, 2, wire::ExecutionPhase::Cancelled, 10).await;
        let next = next_execute(&mut f, 1).await;
        assert_ne!(next, id);
        owner(&f, "node-b");
        assert_eq!(transfer_count(&f), 1);
        let matches: Vec<_> = f
            .events
            .decoded_events()
            .unwrap()
            .into_iter()
            .filter_map(|ev| match ev.payload() {
                domain::EventPayload::RecoveryCandidatesMatched {
                    candidate_node_ids, ..
                } => Some(candidate_node_ids.clone()),
                _ => None,
            })
            .collect();
        assert_eq!(matches, vec![vec![domain::NodeId::new("node-b").unwrap()]]);
        assert_eq!(
            http(&f, "viewer", "GET", &id, "recovery", &Value::Null)
                .await
                .1["actor_takeover"]["consumed"],
            true
        );
        assert_eq!(
            http(&f, "recovery-admin", "POST", &id, "takeover", &request())
                .await
                .0,
            409
        );
        report(&mut f, 1, &next, 1, wire::ExecutionPhase::Started, 12).await;
        report(&mut f, 0, &id, 2, wire::ExecutionPhase::Cancelled, 13).await;
        owner(&f, "node-b");
        assert_eq!(transfer_count(&f), 1);
        report(&mut f, 1, &next, 2, wire::ExecutionPhase::Completed, 14).await;
        let successor = next_execute(&mut f, 1).await;
        assert_eq!(
            f.controller
                .lock()
                .unwrap()
                .bridge
                .execution_command(&successor)
                .unwrap()
                .task_ref()
                .task_id()
                .as_str(),
            "next"
        );
    }
}

/// A prior ordinary stop can be attached after release without extending it or issuing a second Cancel.
#[tokio::test]
async fn blocked_original_can_transfer_in_the_http_transaction() {
    let (mut f, id) = running(true, actor_node).await;
    let original = json!({"schema_version":"roboguide.execution-recovery-command/v0.1","expected_node_id":"node-a",
        "repeat_authorized":true,"timeout_ms":1000,"max_replacements":2});
    let (status, stop) = http(&f, "recovery-admin", "POST", &id, "recover", &original).await;
    assert_eq!(status, 202, "{stop}");
    let offline = f.heartbeat_with_health(0, 2, 5, "offline").await;
    f.run(vec![offline]).unwrap();
    report(&mut f, 0, &id, 2, wire::ExecutionPhase::Cancelled, 6).await;
    held(&f);
    let (status, result) = http(&f, "recovery-admin", "POST", &id, "takeover", &request()).await;
    assert_eq!(status, 202, "{result}");
    assert_eq!(
        stop["stop_intent"]["deadline_ms"],
        result["stop_intent"]["deadline_ms"]
    );
    assert_eq!(result["actor_takeover"]["consumed"], true);
    let next = next_execute(&mut f, 1).await;
    assert_ne!(next, id);
    owner(&f, "node-b");
}

/// The real writer rejects malformed commands and conflicts without a stop or a durable mutation.
#[tokio::test]
async fn roles_routes_and_source_evidence_are_fenced() {
    for (physical, declared) in [(false, true), (true, false), (true, true)] {
        let (f, id) = running(physical, if declared { actor_node } else { undeclared }).await;
        let before = server_checkpoint_json(&f.controller.lock().unwrap()).unwrap();
        let mut cases = vec![("viewer", request(), 403), ("operator", request(), 403)];
        if !physical || !declared {
            cases.push(("recovery-admin", request(), 409));
        }
        for (field, value, status) in [
            ("replacement_entity_id", "entity-c", 409),
            ("replacement_entity_id", "entity-a", 400),
            ("evidence_digest", "opaque", 400),
            ("expected_node_id", "node-b", 409),
        ] {
            let mut req = request();
            req[field] = value.into();
            cases.push(("recovery-admin", req, status));
        }
        for (role, req, expected) in cases {
            let (status, body) = http(&f, role, "POST", &id, "takeover", &req).await;
            assert_eq!(status, expected, "{body}");
            assert_eq!(
                server_checkpoint_json(&f.controller.lock().unwrap()).unwrap(),
                before
            );
            held(&f);
        }
    }
}

/// Unknown and expiry retain the original Actor and prevent a late stop from reviving the intent.
#[tokio::test]
async fn unknown_without_cancelled_never_transfers_and_expiry_is_final() {
    let (mut f, id) = running(true, actor_node).await;
    report(&mut f, 0, &id, 2, wire::ExecutionPhase::Unknown, 5).await;
    let mut req = request();
    req["timeout_ms"] = 10.into();
    let (status, decision) = http(&f, "recovery-admin", "POST", &id, "takeover", &req).await;
    assert_eq!(status, 202, "{decision}");
    held(&f);
    report(&mut f, 0, &id, 3, wire::ExecutionPhase::Cancelled, 16).await;
    held(&f);
    let view = http(&f, "viewer", "GET", &id, "recovery", &Value::Null)
        .await
        .1;
    assert_eq!(view["actor_takeover"]["state"], "expired");
    assert_eq!(view["stop_intent"]["release_authorized"], false);
    assert_eq!(
        http(&f, "recovery-admin", "POST", &id, "takeover", &req)
            .await
            .0,
        409
    );
}

/// Temporary standby unavailability after admission must never move work back to the healthy source.
#[tokio::test]
async fn stopped_role_waits_only_for_the_requested_standby() {
    let (mut f, id) = running(true, actor_node).await;
    assert_eq!(
        http(&f, "recovery-admin", "POST", &id, "takeover", &request())
            .await
            .0,
        202
    );
    let offline = f.heartbeat_with_health(1, 2, 5, "offline").await;
    f.run(vec![offline]).unwrap();
    report(&mut f, 0, &id, 2, wire::ExecutionPhase::Cancelled, 6).await;
    held(&f);
    assert_eq!(
        f.controller.lock().unwrap().bridge.attempt_history().len(),
        2
    );
    let available = f.heartbeat(1, 3, 7).await;
    f.run(vec![available]).unwrap();
    let _replacement = next_execute(&mut f, 1).await;
    owner(&f, "node-b");
    assert_eq!(transfer_count(&f), 1);
}

/// A persisted Cancel receipt and a disconnected original cannot supply Runtime stop evidence.
#[tokio::test]
async fn cancel_receipt_and_registry_revision_do_not_authorize_transfer() {
    let (mut f, id) = running(true, actor_node).await;
    let allocations = || {
        f.controller
            .lock()
            .unwrap()
            .bridge
            .control()
            .allocation_snapshot(TimestampMs::new(4))
            .unwrap()
    };
    let original = allocations();
    let (status, body) = http(&f, "recovery-admin", "POST", &id, "takeover", &request()).await;
    assert_eq!(status, 202, "{body}");
    assert_eq!(original, allocations());
    let peer = &f.peers[0];
    peer.sender
        .send(wire::NodeMessage {
            message: Some(NodePayload::CommandReceipt(wire::CommandReceipt {
                session_id: peer.session.clone(),
                command_id: format!("cancel-{id}"),
                execution_id: id.clone(),
                kind: wire::CommandKind::CommandCancel as i32,
                sequence: 2,
                status: wire::CommandReceiptStatus::CommandPersisted as i32,
                reason: String::new(),
            })),
        })
        .unwrap();
    let receipt = f.next().await;
    f.run(vec![receipt]).unwrap();
    held(&f);
    let state = http(&f, "viewer", "GET", &id, "recovery", &Value::Null)
        .await
        .1;
    assert!(state["stop_intent"]["confirmed_at_ms"].is_null());
    f.controller
        .lock()
        .unwrap()
        .bridge
        .control_mut()
        .install_physical_entity_registry(registry(2))
        .unwrap();
    report(&mut f, 0, &id, 2, wire::ExecutionPhase::Cancelled, 8).await;
    held(&f);
    assert_eq!(
        http(&f, "viewer", "GET", &id, "recovery", &Value::Null)
            .await
            .1["actor_takeover"]["state"],
        "invalidated"
    );
}

/// Removing required scope evidence cannot reinterpret a new scoped checkpoint as a legacy stop.
#[tokio::test]
async fn corrupt_scoped_stop_is_rejected_while_legacy_wrapper_bytes_are_preserved() {
    let (f, id) = running(true, actor_node).await;
    assert_eq!(
        http(&f, "recovery-admin", "POST", &id, "takeover", &request())
            .await
            .0,
        202
    );
    let saved: ServerCheckpoint =
        serde_json::from_str(&f.events.load_checkpoint().unwrap().unwrap().checkpoint_json)
            .unwrap();
    let before: Value = serde_json::from_str(&saved.integration_json).unwrap();
    let row = &before["runtime"]["recovery_stops"][&id];
    assert!(serde_json::from_value::<runtime::RecoveryStopIntent>(row.clone()).is_err());
    for field in ["actor_takeover", "stop"] {
        let mut corrupted = before.clone();
        corrupted["runtime"]["recovery_stops"][&id]
            .as_object_mut()
            .unwrap()
            .remove(field);
        assert!(
            IntegrationRuntimeBridge::restore_from_checkpoint(
                &corrupted.to_string(),
                f.events.clone(),
                f.router.clone(),
                TimestampMs::new(9)
            )
            .is_err()
        );
    }
}

/// Attempt-scoped cancellation must preserve the new owner's entire running cohort.
#[tokio::test]
async fn audit_cancel_preserves_replacement_after_original_attempt_closed() {
    let (mut f, original) = running(true, actor_node).await;
    let accepted = http(
        &f,
        "recovery-admin",
        "POST",
        &original,
        "takeover",
        &request(),
    )
    .await;
    assert_eq!(accepted.0, 202);
    report(&mut f, 0, &original, 2, wire::ExecutionPhase::Cancelled, 6).await;
    let replacement = next_execute(&mut f, 1).await;
    report(&mut f, 1, &replacement, 1, wire::ExecutionPhase::Started, 7).await;
    let checkpoint = f.events.load_checkpoint().unwrap();
    let pending = |live: &ControllerState| {
        live.bridge
            .attempt_history()
            .into_iter()
            .filter(|a| live.bridge.attempt_cancellation_pending(a.execution_id()))
            .map(|a| a.execution_id().to_owned())
            .collect::<BTreeSet<_>>()
    };
    let original_pending = pending(&f.controller.lock().unwrap());
    let cursor = f.events.latest_sequence().unwrap();
    let response = http(&f, "operator", "POST", &original, "cancel", &json!({})).await;
    assert_eq!(response.0, 409);
    assert_eq!(response.1["code"], "execution_superseded");
    assert_eq!(f.events.latest_sequence().unwrap(), cursor);
    assert_eq!(f.events.load_checkpoint().unwrap(), checkpoint);
    let live = f.controller.lock().unwrap();
    assert!(live.bridge.execution_command(&original).is_some());
    assert_eq!(pending(&live), original_pending);
    assert!(live.safety_stops.is_empty());
    assert!(!live.bridge.attempt_cancellation_pending(&replacement));
}

/// An actual SQLite save failure rolls back the cancellation receipt, stops and event suffix.
#[tokio::test]
async fn cancel_storage_failure_is_retryable_and_atomic() {
    let (f, id) = running(true, actor_node).await;
    let sql = rusqlite::Connection::open(f.directory.path().join("events.sqlite3")).unwrap();
    let table: String = sql
        .query_row(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE '%checkpoint%'",
            [],
            |row| row.get(0),
        )
        .unwrap();
    sql.execute_batch(&format!("CREATE TRIGGER reject_cancel_save BEFORE INSERT ON {table} BEGIN SELECT RAISE(FAIL,'fixture save failure'); END;")).unwrap();
    let before = f.events.load_checkpoint().unwrap();
    let cursor = f.events.latest_sequence().unwrap();
    let journal = f.events.control_command_count().unwrap();
    let (status, body) = http(&f, "operator", "POST", &id, "cancel", &json!({})).await;
    assert_eq!(status, 503, "{body}");
    assert_eq!(body["code"], "execution_storage_unavailable");
    assert_eq!(before, f.events.load_checkpoint().unwrap());
    assert_eq!(cursor, f.events.latest_sequence().unwrap());
    assert_eq!(journal, f.events.control_command_count().unwrap());
    assert!(f.controller.lock().unwrap().safety_stops.is_empty());
    sql.execute_batch("DROP TRIGGER reject_cancel_save")
        .unwrap();
    assert_eq!(
        http(&f, "operator", "POST", &id, "cancel", &json!({}))
            .await
            .0,
        202
    );
}
