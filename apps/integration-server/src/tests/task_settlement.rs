//! Actual Control allocations and public HTTP closure with synthetic task-owned observations.

use super::safety_stop::{admit, fixture_with_schema, observe, receipt};
use super::*;
use crate::application::safety_stop;
use integration::grpc::v0_4::ExecutionPhase;

/// Produces fixture-only native identities and original scope, without a hardware claim.
fn observation(fixture: &stop_recovery::Fixture) -> serde_json::Value {
    serde_json::json!({"execution_id":fixture.attempt.execution_id(),"execution_generation":1,
        "command_id":format!("cancel-{}",fixture.attempt.execution_id()),"terminal_state":"CANCELLED",
        "safe_state":true,"assurance":"no-effects","task_effects":{
            "native_session_id":"fixture-session","native_task_id":"fixture-task",
            "disposition":"no-effects","evidence_digest":format!("sha256:{}","a".repeat(64))}})
}

/// Builds an explicit command from the immutable recorded purpose, not a renewed stop window.
fn reconciliation(fixture: &stop_recovery::Fixture) -> serde_json::Value {
    serde_json::json!({"schema_version":"roboguide.stop-reconciliation/v0.1",
        "command_id":"operator-no-effects-1","execution_generation":1,"confirmed":true,
        "expected_record_digest":fixture.controller.safety_stops[fixture.attempt.execution_id()].record_digest().unwrap(),
        "disposition":"no-effects","attestation":"Fixture administrator independently checked original task dispatch history.",
        "evidence":{"native_task":"fixture-task","dispatches":0}})
}

/// Uses the same Mission cancellation transition that normal HTTP uses after admitting the stop.
fn request_cancel(fixture: &mut stop_recovery::Fixture) {
    let ControllerState {
        bridge,
        orchestrator,
        ..
    } = &mut fixture.controller;
    orchestrator
        .request_cancel(
            fixture.attempt.command().mission_id(),
            bridge.control_mut(),
            domain::TimestampMs::new(8),
            &fixture.correlation,
            &mut fixture.events.clone(),
        )
        .unwrap();
}

/// Checks the public Task projection by identity, independent of display ordering.
fn assert_two_task_states(mission: &serde_json::Value, successor: &str) {
    let tasks = mission["tasks"].as_array().unwrap();
    assert_eq!(tasks.len(), 2);
    for (id, expected) in [("prepare", "Completed"), ("work", successor)] {
        assert_eq!(
            tasks.iter().find(|t| t["task_id"] == id).unwrap()["status"],
            expected
        );
    }
}

/// Exercises cancel, terminal Node report and authenticated settlement on the same two-step Mission.
#[tokio::test]
async fn missing_safety_declaration_retains_cancel_until_manual_settlement() {
    use super::admission::request;
    let mut fixture = stop_recovery::Fixture::with_predecessor_and_support(None);
    let command = fixture.attempt.command().clone();
    let id = fixture.attempt.execution_id().to_owned();
    let mission = format!("/v1/missions/{}", command.mission_id());
    let controller = Arc::new(Mutex::new(fixture.controller.clone()));
    let log = fixture.events.clone();

    let (status, initial) = request(&controller, &log, "GET", &mission, &[]).await;
    assert!(status.contains("200"), "{status}");
    assert_two_task_states(&initial, "Active");
    assert_eq!(initial["safety_stops"], serde_json::json!([]));
    let (status, cancel) =
        request(&controller, &log, "POST", &format!("{mission}/cancel"), &[]).await;
    assert!(status.contains("202"), "{status}: {cancel}");
    assert_eq!(cancel["status"], "Cancelling");
    let stops = cancel["safety_stops"].as_array().unwrap();
    assert_eq!(stops.len(), 1);
    let stop = &stops[0];
    assert_eq!(stop["execution_id"], id);
    assert_eq!(stop["node_id"], command.node_id().as_str());
    assert_eq!(stop["task_id"], "work");
    assert_eq!(stop["phase"], "ManualEscalation");
    assert!(stop["reason"].as_str().is_some_and(|r| !r.is_empty()));
    assert_eq!(stop["requires_manual_reconcile"], true);
    assert_eq!(stop["settled"], false);
    let (status, held) = request(&controller, &log, "GET", &mission, &[]).await;
    assert!(status.contains("200"));
    assert_eq!(held["safety_stops"], cancel["safety_stops"]);
    assert_two_task_states(&held, "Active");
    let audit_count =
        || {
            log.decoded_events().unwrap().iter().filter(|e| matches!(e.payload(),
            domain::EventPayload::SafetyStopManualEscalation { identity, node_id, reason }
            if identity.execution_id == id && &identity.task_ref == command.task_ref()
                && node_id == command.node_id() && stop["reason"] == reason.as_str()
        )).count()
        };
    assert_eq!(audit_count(), 1);

    fixture.controller = controller.lock().unwrap().clone();
    let now = runtime::SystemMonotonicClock::new().now();
    fixture.fact_with_reason(2, ExecutionPhase::Cancelled, "", now.as_millis());
    safety_stop::tick(&mut fixture.controller, now).unwrap();
    application::apply_runtime_outcomes(
        &mut fixture.controller,
        now,
        &fixture.correlation,
        &mut log.clone(),
    )
    .unwrap();
    application::apply_pending_cancellations(
        &mut fixture.controller,
        now,
        &fixture.correlation,
        &mut log.clone(),
    )
    .unwrap();
    assert!(!fixture.allocations().allocations().is_empty());
    assert_eq!(audit_count(), 1);
    let events = log.decoded_events().unwrap();
    assert_eq!(events.iter().filter(|e| matches!(e.payload(),
        domain::EventPayload::NodeObservation(domain::NodeEvent::TaskCancelled { execution_id, reason, task_ref, .. })
        if execution_id == &id && reason.is_empty() && task_ref == command.task_ref()
    )).count(), 1);
    assert!(!events.iter().any(|e| matches!(
        e.payload(),
        domain::EventPayload::NodeObservation(domain::NodeEvent::TaskFailed { .. })
    )));
    *controller.lock().unwrap() = fixture.controller.clone();
    let (_, held) = request(&controller, &log, "GET", &mission, &[]).await;
    assert_eq!(held["status"], "Cancelling");
    assert_eq!(held["safety_stops"], cancel["safety_stops"]);
    assert_two_task_states(&held, "Active");

    let body = serde_json::to_vec(&reconciliation(&fixture)).unwrap();
    let (status, result) = request(
        &controller,
        &log,
        "POST",
        &format!("/v1/executions/{id}/safety-stop/reconcile"),
        &body,
    )
    .await;
    assert!(status.contains("200"), "{status}: {result}");
    let (_, final_view) = request(&controller, &log, "GET", &mission, &[]).await;
    assert_eq!(final_view["status"], "Cancelled");
    assert_two_task_states(&final_view, "Cancelled");
    let settled = &final_view["safety_stops"][0];
    assert_eq!(settled["phase"], "ManualEscalation");
    assert_eq!(settled["settled"], true);
    assert_eq!(settled["requires_manual_reconcile"], false);
    assert_eq!(settled["stop_confirmed"], false);
    fixture.controller = controller.lock().unwrap().clone();
    assert!(fixture.allocations().allocations().is_empty());
    assert_eq!(audit_count(), 1);
}

/// Failed facts still reach the original Node failure family with their original diagnostic.
#[test]
fn failed_node_fact_retains_failure_evidence() {
    let mut fixture = stop_recovery::Fixture::new();
    fixture.fact_with_reason(2, ExecutionPhase::Failed, "device fault", 9);
    let events = fixture.events.decoded_events().unwrap();
    assert_eq!(events.iter().filter(|e| matches!(e.payload(),
        domain::EventPayload::NodeObservation(domain::NodeEvent::TaskFailed { reason,task_ref,.. })
        if reason == "device fault" && task_ref == fixture.attempt.command().task_ref()
    )).count(), 1);
    assert!(!events.iter().any(|e| matches!(
        e.payload(),
        domain::EventPayload::NodeObservation(domain::NodeEvent::TaskCancelled { .. })
    )));
}

/// Original no-effects proof releases actual allocations without manufacturing device confirmation.
#[test]
fn original_no_effects_settles_cancellation_without_physical_confirmation() {
    let mut fixture = fixture_with_schema(domain::TASK_EFFECT_OBSERVATION_SCHEMA, "no-effects");
    admit(&mut fixture);
    receipt(&mut fixture);
    request_cancel(&mut fixture);
    fixture.fact(2, ExecutionPhase::Cancelled, 9);
    let payload = observation(&fixture);
    observe(
        &mut fixture,
        "s1",
        10,
        serde_json::json!({"observations":[payload]}),
        None,
    );
    safety_stop::tick(&mut fixture.controller, domain::TimestampMs::new(11)).unwrap();
    let mission = fixture.attempt.command().mission_id();
    assert!(!safety_stop::blocks_cancellation_release(
        &fixture.controller,
        mission
    ));
    assert!(safety_stop::blocks_release(&fixture.controller, mission));
    assert!(!safety_stop::attempt_confirmed(
        &fixture.controller,
        fixture.attempt.execution_id()
    ));
    application::apply_pending_cancellations(
        &mut fixture.controller,
        domain::TimestampMs::new(11),
        &fixture.correlation,
        &mut fixture.events.clone(),
    )
    .unwrap();
    assert_eq!(
        fixture
            .controller
            .orchestrator
            .execution(mission)
            .unwrap()
            .lifecycle(),
        orchestration::MissionExecutionLifecycle::Cancelled
    );
    assert!(fixture.allocations().allocations().is_empty());
    assert!(!safety_stop::validate_restored(&fixture.controller).unwrap());
    let saved = serde_json::to_value(&fixture.controller.safety_stops).unwrap();
    assert_eq!(
        saved[fixture.attempt.execution_id()]["record"]["confirmed_at"],
        serde_json::Value::Null
    );
    let mut corrupt = saved.clone();
    corrupt[fixture.attempt.execution_id()]["settlement"]["basis"]["proof"]["observation"]["execution_generation"] =
        serde_json::json!(2);
    fixture.controller.safety_stops = serde_json::from_value(corrupt).unwrap();
    assert!(safety_stop::validate_restored(&fixture.controller).is_err());
    fixture.controller.safety_stops = serde_json::from_value(saved).unwrap();
    assert!(safety_stop::validate_restored(&fixture.controller).is_ok());
}

/// No-effects evidence cannot automatically settle Failed or Completed, or restore them as Cancelled-only proofs.
#[test]
fn automatic_no_effects_settlement_still_requires_cancelled_attempt() {
    let mut original = fixture_with_schema(domain::TASK_EFFECT_OBSERVATION_SCHEMA, "no-effects");
    admit(&mut original);
    receipt(&mut original);
    request_cancel(&mut original);
    original.fact(2, ExecutionPhase::Cancelled, 9);
    let payload = observation(&original);
    observe(
        &mut original,
        "s1",
        10,
        serde_json::json!({"observations":[payload]}),
        None,
    );
    safety_stop::tick(&mut original.controller, domain::TimestampMs::new(11)).unwrap();
    for terminal in [ExecutionPhase::Failed, ExecutionPhase::Completed] {
        let mut other = fixture_with_schema(domain::TASK_EFFECT_OBSERVATION_SCHEMA, "no-effects");
        admit(&mut other);
        receipt(&mut other);
        request_cancel(&mut other);
        other.fact(2, terminal, 9);
        let payload = observation(&other);
        observe(
            &mut other,
            "s1",
            10,
            serde_json::json!({"observations":[payload]}),
            None,
        );
        safety_stop::tick(&mut other.controller, domain::TimestampMs::new(11)).unwrap();
        let mission = other.attempt.command().mission_id();
        assert!(safety_stop::blocks_cancellation_release(
            &other.controller,
            mission
        ));
        assert!(!other.allocations().allocations().is_empty());
        assert!(!safety_stop::blocks_cancellation_release(
            &original.controller,
            mission
        ));
        other.controller.safety_stops = original.controller.safety_stops.clone();
        assert!(safety_stop::validate_restored(&other.controller).is_err());
    }
}

/// Incomplete, unrelated, late or device-labelled observations retain the original resource hold.
#[test]
fn no_effects_requires_complete_timely_original_evidence() {
    for case in [
        "generation",
        "command",
        "missing-witness",
        "device",
        "digest",
        "session",
        "late",
    ] {
        let mut fixture = fixture_with_schema(domain::TASK_EFFECT_OBSERVATION_SCHEMA, "no-effects");
        admit(&mut fixture);
        receipt(&mut fixture);
        request_cancel(&mut fixture);
        fixture.fact(2, ExecutionPhase::Cancelled, 9);
        let mut payload = observation(&fixture);
        match case {
            "generation" => payload["execution_generation"] = serde_json::json!(2),
            "command" => payload["command_id"] = serde_json::json!("other"),
            "missing-witness" => {
                payload.as_object_mut().unwrap().remove("task_effects");
            }
            "device" => payload["assurance"] = serde_json::json!("device-observation"),
            "digest" => payload["task_effects"]["evidence_digest"] = serde_json::json!("invalid"),
            _ => {}
        }
        let received = if case == "late" { 107 } else { 10 };
        observe(
            &mut fixture,
            if case == "session" { "old" } else { "s1" },
            received,
            serde_json::json!({"observations":[payload]}),
            None,
        );
        safety_stop::tick(
            &mut fixture.controller,
            domain::TimestampMs::new(received + 1),
        )
        .unwrap();
        assert!(
            safety_stop::blocks_release(
                &fixture.controller,
                fixture.attempt.command().mission_id()
            ),
            "{case}"
        );
        assert!(!fixture.allocations().allocations().is_empty(), "{case}");
    }
}

/// Only terminal ingress before the exclusive deadline may settle, even when reduction is later.
#[test]
fn no_effects_terminal_receive_time_preserves_exclusive_deadline() {
    for (terminal_at, may_settle) in [(105, true), (106, false), (107, false)] {
        let mut fixture = fixture_with_schema(domain::TASK_EFFECT_OBSERVATION_SCHEMA, "no-effects");
        admit(&mut fixture);
        receipt(&mut fixture);
        request_cancel(&mut fixture);
        let payload = observation(&fixture);
        observe(
            &mut fixture,
            "s1",
            105,
            serde_json::json!({"observations":[payload]}),
            None,
        );
        fixture.fact(2, ExecutionPhase::Cancelled, terminal_at);
        safety_stop::tick(&mut fixture.controller, domain::TimestampMs::new(108))
            .expect("late terminal is an ordinary retained outcome");
        let id = fixture.attempt.execution_id();
        let purpose = serde_json::to_value(&fixture.controller.safety_stops).unwrap()[id].clone();
        assert_eq!(purpose["record"]["requested_at"], 6);
        assert_eq!(purpose["record"]["deadline"], 106);
        assert_eq!(purpose["record"]["confirmed_at"], serde_json::Value::Null);
        assert_eq!(
            purpose.get("settlement").is_some(),
            may_settle,
            "{terminal_at}"
        );
        assert_eq!(
            safety_stop::blocks_cancellation_release(
                &fixture.controller,
                fixture.attempt.command().mission_id()
            ),
            !may_settle,
            "{terminal_at}"
        );
        // A second timer pass must neither add an event nor refresh the first escalation time.
        safety_stop::tick(&mut fixture.controller, domain::TimestampMs::new(109)).unwrap();
        if may_settle {
            super::safety_stop::assert_manual_audit(&fixture, &[]);
        } else {
            super::safety_stop::assert_manual_audit(
                &fixture,
                &[(
                    108,
                    "no-effects settlement deadline expired; ownership retained",
                )],
            );
            assert_eq!(purpose["record"]["phase"], "manual_escalation");
            assert!(!fixture.allocations().allocations().is_empty());
        }
        assert_eq!(
            fixture.controller.bridge.terminal_received_at(id),
            Some(domain::TimestampMs::new(terminal_at))
        );
    }
}

/// The production timer persists the original late result and hold without disabling global writes.
#[test]
fn no_effects_late_terminal_keeps_controller_writes_available() {
    let mut fixture = fixture_with_schema(domain::TASK_EFFECT_OBSERVATION_SCHEMA, "no-effects");
    admit(&mut fixture);
    receipt(&mut fixture);
    request_cancel(&mut fixture);
    let payload = observation(&fixture);
    observe(
        &mut fixture,
        "s1",
        105,
        serde_json::json!({"observations":[payload]}),
        None,
    );
    fixture.fact(2, ExecutionPhase::Cancelled, 106);
    fixture.events = fixture
        .events
        .clone()
        .with_write_failure_fence("late-cancel-controller")
        .unwrap();
    let controller = Arc::new(Mutex::new(fixture.controller.clone()));
    let gate = Arc::new(application::ApplicationWriter::default());
    application::drive_application_timer(
        &controller,
        &fixture.events,
        &gate,
        domain::TimestampMs::new(107),
        None,
    )
    .expect("normal deadline expiry must not isolate the shared Controller");
    let status = fixture.events.write_status().unwrap();
    assert!(status.write_enabled, "{status:?}");
    assert!(status.failure.is_none());
    fixture.controller = controller.lock().unwrap().clone();
    assert!(!fixture.allocations().allocations().is_empty());
    assert!(safety_stop::validate_restored(&fixture.controller).is_ok());
    let saved: serde_json::Value = serde_json::from_str(
        &fixture
            .events
            .load_checkpoint()
            .unwrap()
            .unwrap()
            .checkpoint_json,
    )
    .unwrap();
    let purpose = &saved["safety_stops"][fixture.attempt.execution_id()];
    assert_eq!(purpose["record"]["phase"], "manual_escalation");
    assert_eq!(purpose["record"]["deadline"], 106);
    assert!(purpose.get("settlement").is_none());
}

/// An authenticated manual decision preserves expired physical history and is exact-command idempotent.
#[test]
fn manual_settlement_preserves_original_record_and_refuses_conflicts() {
    check_manual_settlement(ExecutionPhase::Cancelled);
}

/// A failed current attempt can close cancellation without rewriting its original terminal outcome.
#[test]
fn manual_settlement_of_failed_attempt_releases_cancellation_and_survives_restore() {
    check_manual_settlement(ExecutionPhase::Failed);
}

/// A concurrently completed current attempt can close cancellation without rewriting its terminal outcome.
#[test]
fn manual_settlement_of_completed_attempt_releases_cancellation_and_survives_restore() {
    check_manual_settlement(ExecutionPhase::Completed);
}

/// Reopens the real Runtime and Mission checkpoints without refreshing any stop evidence.
fn restore_settlement_fixture(fixture: &mut stop_recovery::Fixture, restored_at: u64) {
    let mut saved: ServerCheckpoint =
        serde_json::from_str(&server_checkpoint_json(&fixture.controller).unwrap()).unwrap();
    let original_schema = saved.schema.clone();
    saved.schema = PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA.into();
    assert!(application::validate_isolation_checkpoint_schema(&saved).is_err());
    saved.schema = original_schema;
    fixture.controller.bridge = IntegrationRuntimeBridge::restore_from_checkpoint(
        &saved.integration_json,
        fixture.events.clone(),
        integration::GrpcNodeRouter::default(),
        domain::TimestampMs::new(restored_at),
    )
    .unwrap();
    fixture.controller.orchestrator =
        MissionOrchestrator::restore_json(&saved.orchestration_json).unwrap();
    fixture.controller.safety_stops = std::mem::take(&mut saved.safety_stops);
    assert!(safety_stop::validate_restored(&fixture.controller).is_ok());
}

/// Exercises retained ownership, exact administrator settlement and cold recovery for each terminal.
fn check_manual_settlement(phase: ExecutionPhase) {
    let mut fixture = stop_recovery::Fixture::new();
    admit(&mut fixture);
    request_cancel(&mut fixture);
    fixture.fact(2, phase, 9);
    let id = fixture.attempt.execution_id().to_owned();
    let mission = fixture.attempt.command().mission_id().clone();
    let expected_status = match phase {
        ExecutionPhase::Failed => orchestration::RemoteExecutionStatus::Failed,
        ExecutionPhase::Completed => orchestration::RemoteExecutionStatus::Completed,
        _ => orchestration::RemoteExecutionStatus::Cancelled,
    };
    application::apply_runtime_outcomes(
        &mut fixture.controller,
        domain::TimestampMs::new(10),
        &fixture.correlation,
        &mut fixture.events.clone(),
    )
    .unwrap();
    application::apply_pending_cancellations(
        &mut fixture.controller,
        domain::TimestampMs::new(10),
        &fixture.correlation,
        &mut fixture.events.clone(),
    )
    .unwrap();
    assert_eq!(
        fixture
            .controller
            .orchestrator
            .execution(&mission)
            .unwrap()
            .lifecycle(),
        orchestration::MissionExecutionLifecycle::Cancelling
    );
    assert!(!fixture.allocations().allocations().is_empty());
    let purpose = serde_json::to_value(&fixture.controller.safety_stops).unwrap()[&id].clone();
    assert_eq!(purpose["record"]["phase"], "manual_escalation");
    assert!(purpose["support"].is_null());
    assert!(purpose["policy"].is_null());
    let original =
        serde_json::to_value(&fixture.controller.safety_stops).unwrap()[&id]["record"].clone();
    let command = reconciliation(&fixture);
    let parsed =
        || safety_stop::ReconciliationRequest::parse(command.to_string().as_bytes()).unwrap();
    let first = safety_stop::reconcile_manual(
        &mut fixture.controller,
        &id,
        parsed(),
        "admin:fixture",
        domain::TimestampMs::new(1000),
    )
    .unwrap();
    assert_eq!(
        first,
        safety_stop::reconcile_manual(
            &mut fixture.controller,
            &id,
            parsed(),
            "admin:fixture",
            domain::TimestampMs::new(2000)
        )
        .unwrap()
    );
    assert!(
        safety_stop::reconcile_manual(
            &mut fixture.controller,
            &id,
            parsed(),
            "admin:other",
            domain::TimestampMs::new(2000)
        )
        .is_err()
    );
    assert_eq!(
        serde_json::to_value(&fixture.controller.safety_stops).unwrap()[&id]["record"],
        original
    );
    assert!(!safety_stop::attempt_confirmed(&fixture.controller, &id));
    restore_settlement_fixture(&mut fixture, 1000);
    assert!(!fixture.allocations().allocations().is_empty());
    assert!(safety_stop::blocks_release(&fixture.controller, &mission));
    assert!(!safety_stop::blocks_cancellation_release(
        &fixture.controller,
        &mission
    ));
    application::apply_pending_cancellations(
        &mut fixture.controller,
        domain::TimestampMs::new(1001),
        &fixture.correlation,
        &mut fixture.events.clone(),
    )
    .unwrap();
    assert!(fixture.allocations().allocations().is_empty());
    restore_settlement_fixture(&mut fixture, 3000);
    assert!(fixture.allocations().allocations().is_empty());
    assert_eq!(
        fixture
            .controller
            .orchestrator
            .execution(&mission)
            .unwrap()
            .lifecycle(),
        orchestration::MissionExecutionLifecycle::Cancelled
    );
    assert_eq!(
        fixture.controller.bridge.execution_status(&id),
        Some(expected_status)
    );
    assert_eq!(
        serde_json::to_value(&fixture.controller.safety_stops).unwrap()[&id]["record"],
        original
    );
    let mut corrupt = serde_json::to_value(&fixture.controller.safety_stops).unwrap();
    corrupt[&id].as_object_mut().unwrap().remove("settlement");
    fixture.controller.safety_stops = serde_json::from_value(corrupt).unwrap();
    assert!(safety_stop::validate_restored(&fixture.controller).is_err());
}

/// Existing viewer/operator roles cannot gain reconciliation authority from a request header.
#[tokio::test]
async fn manual_settlement_public_route_is_authenticated_and_durable() {
    check_manual_settlement_public_route(ExecutionPhase::Cancelled).await;
}

/// Failed terminals retain the public route's administrator, tenant and durable rollback fences.
#[tokio::test]
async fn failed_manual_settlement_public_route_is_authenticated_and_durable() {
    check_manual_settlement_public_route(ExecutionPhase::Failed).await;
}

/// Completed terminals retain the public route's administrator, tenant and durable rollback fences.
#[tokio::test]
async fn completed_manual_settlement_public_route_is_authenticated_and_durable() {
    check_manual_settlement_public_route(ExecutionPhase::Completed).await;
}

/// Drives the production HTTP handler and actual SQLite commits for the original terminal outcome.
async fn check_manual_settlement_public_route(phase: ExecutionPhase) {
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    let mut fixture = stop_recovery::Fixture::new();
    admit(&mut fixture);
    request_cancel(&mut fixture);
    fixture.fact(2, phase, 9);
    let id = fixture.attempt.execution_id().to_owned();
    let body = reconciliation(&fixture).to_string();
    let controller = Arc::new(Mutex::new(fixture.controller.clone()));
    let gate = Arc::new(application::ApplicationWriter::default());
    let clock = runtime::FixedClock::new(domain::TimestampMs::new(1000));
    let before = server_checkpoint_json(&controller.lock().unwrap()).unwrap();
    fixture.events.begin_batch().unwrap();
    save_controller_checkpoint(&fixture.events, &before).unwrap();
    fixture.events.commit_batch().unwrap();
    let durable_before = fixture.events.load_checkpoint().unwrap();
    for case in ["operator", "tenant", "sql", "admin", "replay"] {
        let admin = case != "operator";
        if case == "sql" || case == "replay" {
            rusqlite::Connection::open(fixture.event_path()).unwrap().execute_batch("CREATE TRIGGER reject_settlement BEFORE INSERT ON controller_checkpoint BEGIN SELECT RAISE(ABORT,'injected settlement checkpoint failure'); END").unwrap();
        }
        let replay_checkpoint = if case == "replay" {
            fixture.events.load_checkpoint().unwrap()
        } else {
            None
        };
        let (mut server, mut client) = tokio::io::duplex(16384);
        let tenant_header = if case == "tenant" {
            "X-RoboGuide-Tenant: other-tenant\r\n"
        } else {
            ""
        };
        let request = format!(
            "POST /v1/executions/{id}/safety-stop/reconcile HTTP/1.1\r\nHost: localhost\r\nContent-Length: {}\r\n{tenant_header}\r\n{body}",
            body.len()
        );
        let serve = async {
            let outcome = if admin {
                controller_http::handle_recovery_admin_test_connection(
                    &mut server,
                    &controller,
                    &fixture.events,
                    &gate,
                    &clock,
                    None,
                    None,
                )
                .await
            } else {
                controller_http::handle_http_connection(
                    &mut server,
                    &controller,
                    &fixture.events,
                    &gate,
                    &clock,
                    None,
                    None,
                )
                .await
            };
            if case == "sql" {
                assert!(outcome.is_err());
            } else {
                outcome.unwrap();
            }
            drop(server);
        };
        let exchange = async {
            client.write_all(request.as_bytes()).await.unwrap();
            let mut result = String::new();
            client.read_to_string(&mut result).await.unwrap();
            result
        };
        let result = tokio::time::timeout(Duration::from_secs(5), async {
            tokio::join!(serve, exchange).1
        })
        .await
        .unwrap();
        if case == "sql" {
            assert_eq!(
                server_checkpoint_json(&controller.lock().unwrap()).unwrap(),
                before
            );
            assert_eq!(fixture.events.load_checkpoint().unwrap(), durable_before);
            rusqlite::Connection::open(fixture.event_path())
                .unwrap()
                .execute_batch("DROP TRIGGER reject_settlement")
                .unwrap();
            continue;
        }
        assert!(
            result.starts_with(if case == "admin" || case == "replay" {
                "HTTP/1.1 200"
            } else {
                "HTTP/1.1 403"
            }),
            "{result}"
        );
        if case == "operator" || case == "tenant" {
            assert_eq!(
                server_checkpoint_json(&controller.lock().unwrap()).unwrap(),
                before
            );
            assert!(!fixture.allocations().allocations().is_empty());
        }
        if case == "replay" {
            assert_eq!(fixture.events.load_checkpoint().unwrap(), replay_checkpoint);
        }
    }
    fixture.controller = controller.lock().unwrap().clone();
    assert!(fixture.allocations().allocations().is_empty());
    let saved = fixture.events.load_checkpoint().unwrap().unwrap();
    assert!(saved.checkpoint_json.contains("test:recovery-admin"));
    assert!(
        saved
            .checkpoint_json
            .contains("roboguide.stop-settlement/v0.1")
    );
}

/// A task-local cancellation cannot clear a running Mission's physical continuation fence.
#[test]
fn no_effects_never_authorizes_running_mission_continuation() {
    let mut fixture = fixture_with_schema(domain::TASK_EFFECT_OBSERVATION_SCHEMA, "no-effects");
    admit(&mut fixture);
    receipt(&mut fixture);
    fixture.fact(2, ExecutionPhase::Cancelled, 9);
    let payload = observation(&fixture);
    observe(
        &mut fixture,
        "s1",
        10,
        serde_json::json!({"observations":[payload]}),
        None,
    );
    safety_stop::tick(&mut fixture.controller, domain::TimestampMs::new(11)).unwrap();
    let mission = fixture.attempt.command().mission_id();
    assert!(safety_stop::blocks_release(&fixture.controller, mission));
    assert!(safety_stop::blocks_cancellation_release(
        &fixture.controller,
        mission
    ));
    assert!(!fixture.allocations().allocations().is_empty());
}

/// Wrong scope, missing operator confirmation or forged identity fields cannot create a settlement.
#[test]
fn manual_settlement_refuses_incomplete_or_conflicting_original_evidence() {
    check_manual_settlement_refusals(ExecutionPhase::Cancelled);
    check_manual_settlement_refusals(ExecutionPhase::Failed);
    check_manual_settlement_refusals(ExecutionPhase::Completed);
}

/// Checks the same original-scope and Mission fences for each manually settleable terminal.
fn check_manual_settlement_refusals(phase: ExecutionPhase) {
    for case in [
        "generation",
        "record",
        "confirmation",
        "evidence",
        "forged-principal",
        "active",
        "running-mission",
    ] {
        let mut fixture = stop_recovery::Fixture::new();
        admit(&mut fixture);
        if case != "running-mission" {
            request_cancel(&mut fixture);
        }
        if case != "active" {
            fixture.fact(2, phase, 9);
        }
        let before = server_checkpoint_json(&fixture.controller).unwrap();
        let mut command = reconciliation(&fixture);
        match case {
            "generation" => command["execution_generation"] = serde_json::json!(2),
            "record" => {
                command["expected_record_digest"] =
                    serde_json::json!(format!("sha256:{}", "b".repeat(64)))
            }
            "confirmation" => command["confirmed"] = serde_json::json!(false),
            "evidence" => command["evidence"] = serde_json::json!({}),
            "forged-principal" => command["principal"] = serde_json::json!("admin"),
            _ => {}
        }
        let result = safety_stop::ReconciliationRequest::parse(command.to_string().as_bytes())
            .and_then(|request| {
                safety_stop::reconcile_manual(
                    &mut fixture.controller,
                    fixture.attempt.execution_id(),
                    request,
                    "admin:fixture",
                    domain::TimestampMs::new(1000),
                )
            });
        assert!(result.is_err(), "{case}");
        assert_eq!(
            server_checkpoint_json(&fixture.controller).unwrap(),
            before,
            "{case}"
        );
    }
}

/// A completed predecessor cannot cancel its running successor or mutate either command stream.
#[tokio::test]
async fn late_cancel_of_completed_predecessor_is_read_only() {
    use super::admission::request;
    let fixture = stop_recovery::Fixture::with_completed_predecessor();
    let live = Arc::new(Mutex::new(fixture.controller));
    let log = fixture.events;
    let id = live
        .lock()
        .unwrap()
        .bridge
        .attempt_history()
        .into_iter()
        .find(|a| a.command().task_ref().task_id().as_str() == "prepare")
        .unwrap()
        .execution_id()
        .to_owned();
    let state = server_checkpoint_json(&live.lock().unwrap()).unwrap();
    log.begin_batch().unwrap();
    log.save_checkpoint(SERVER_CHECKPOINT_SCHEMA, &state)
        .unwrap();
    log.commit_batch().unwrap();
    let before = log.load_checkpoint().unwrap().unwrap();
    let cursor = log.latest_sequence().unwrap();
    let (status, body) = request(
        &live,
        &log,
        "POST",
        &format!("/v1/executions/{id}/cancel"),
        b"{}",
    )
    .await;
    assert!(status.contains("409"), "{status}: {body}");
    assert_eq!(body["code"], "execution_terminal");
    assert_eq!(log.latest_sequence().unwrap(), cursor);
    assert_eq!(log.load_checkpoint().unwrap().unwrap(), before);
    let live = live.lock().unwrap();
    assert_eq!(state, server_checkpoint_json(&live).unwrap());
    assert!(live.safety_stops.is_empty());
    for a in live.bridge.attempt_history() {
        assert!(!live.bridge.attempt_cancellation_pending(a.execution_id()));
        assert!(
            live.orchestrator
                .execution(a.command().mission_id())
                .unwrap()
                .isolation()
                .is_none()
        );
    }
}
