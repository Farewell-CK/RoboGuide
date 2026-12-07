//! Software contract tests with explicitly synthetic Node observations; these prove no device behavior.

use super::*;
use crate::application::safety_stop;
use integration::grpc::v0_4::{self as wire, node_message::Message as NodePayload};
use ports::SharedNodeStateReader;

/// Declares a test-only provider using the same registration and State export rules as deployment.
fn fixture() -> stop_recovery::Fixture {
    fixture_with_process_exit(false)
}

/// Builds either explicit v0.2 legacy or v0.3 original-process observation policy.
fn fixture_with_process_exit(process: bool) -> stop_recovery::Fixture {
    fixture_with_schema(
        if process {
            domain::PROCESS_EXIT_OBSERVATION_SCHEMA
        } else {
            domain::SAFE_STATE_OBSERVATION_SCHEMA
        },
        "software-process",
    )
}

/// Uses actual registration with a versioned source contract, independently of producer text.
pub(crate) fn fixture_with_schema(schema: &str, assurance: &str) -> stop_recovery::Fixture {
    with_observation_source(stop_recovery::Fixture::new(), schema, assurance, 5)
}

/// Advertise synthetic stop evidence from the operation's existing declared owner.
fn with_observation_source(
    mut fixture: stop_recovery::Fixture,
    schema: &str,
    assurance: &str,
    received: u64,
) -> stop_recovery::Fixture {
    let attempt = fixture.attempt.clone();
    declare_observation_source(
        &mut fixture,
        &attempt,
        "safe-process",
        schema,
        assurance,
        received,
        100,
    );
    fixture
}

/// Declares each operation's independent export without displacing the predecessor's evidence.
fn declare_observation_source(
    fixture: &mut stop_recovery::Fixture,
    attempt: &runtime::ExecutionAttemptSnapshot,
    export_id: &str,
    schema: &str,
    assurance: &str,
    received: u64,
    stop_deadline_ms: u64,
) {
    let process = schema == domain::PROCESS_EXIT_OBSERVATION_SCHEMA;
    let node = attempt.command().node_id().clone();
    let registration = fixture
        .controller
        .bridge
        .state()
        .node(&node)
        .unwrap()
        .registration();
    let owner = registration
        .operation_owner(attempt.command().intent().operation())
        .unwrap()
        .clone();
    let mut encoded = serde_json::to_value(registration).unwrap();
    let mut exports = registration.state_exports().to_vec();
    let contract =
        &mut encoded["local_systems"][0]["metadata"][domain::EXECUTION_SAFETY_METADATA_KEY];
    let mut profile = contract.as_str().map_or_else(
        || serde_json::json!({"schema": if assurance == "no-effects" { "roboguide.execution-safety/v0.2" } else { "roboguide.execution-safety/v0.1" }, "operations": []}),
        |profile| serde_json::from_str(profile).unwrap(),
    );
    profile["operations"].as_array_mut().unwrap().push(serde_json::json!({
        "operation": attempt.command().intent().operation(), "safe_state_export_id": export_id,
        "max_evidence_age_ms": 10, "stop_deadline_ms": stop_deadline_ms, "min_confidence_millionths": if process || assurance == "no-effects" { None } else { Some(800000) },
        "assurance": assurance
    }));
    *contract = serde_json::Value::String(profile.to_string());
    let registration: domain::NodeRegistration = serde_json::from_value(encoded).unwrap();
    let export = domain::StateExportDescriptor::new(
        export_id,
        owner,
        domain::StateObjectRef::new(
            domain::StateObjectClass::Node,
            "process-safety",
            node.as_str(),
        )
        .unwrap(),
        domain::StateSemantic::Observed,
        schema,
        10,
    )
    .unwrap();
    exports.push(export);
    let registration = registration
        .with_state_memory_exports(exports, Vec::new())
        .unwrap();
    let mut state = fixture.controller.bridge.state().clone();
    fixture
        .controller
        .bridge
        .control_mut()
        .register_node(
            &mut state,
            registration,
            domain::NodeStatus::new(
                domain::NodeHealth::Online,
                domain::TimestampMs::new(received),
            ),
            domain::TimestampMs::new(received),
            &fixture.correlation,
            &mut fixture.events.clone(),
        )
        .unwrap();
    *fixture.controller.bridge.state_mut() = state;
    fixture
        .controller
        .bridge
        .control_mut()
        .register_node_session(&node, "s1", 10_000)
        .unwrap();
}

/// Exposes separate predecessor-process and failed-device evidence in one two-node replay.
pub(crate) fn device_fixture_with_completed_predecessor() -> stop_recovery::Fixture {
    let mut fixture = with_observation_source(
        stop_recovery::Fixture::with_completed_predecessor(),
        domain::SAFE_STATE_OBSERVATION_SCHEMA,
        "device-observation",
        6,
    );
    let predecessor = fixture
        .controller
        .bridge
        .attempt_history()
        .into_iter()
        .find(|attempt| attempt.command().task_ref().task_id().as_str() == "prepare")
        .unwrap();
    declare_observation_source(
        &mut fixture,
        &predecessor,
        "prepare-process",
        domain::PROCESS_EXIT_OBSERVATION_SCHEMA,
        "software-process",
        6,
        100,
    );
    fixture
}

/// Starts the actual application hold and durable Runtime Cancel intent, without executing a device.
pub(super) fn admit(fixture: &mut stop_recovery::Fixture) {
    let command = fixture.attempt.command().clone();
    safety_stop::admit(
        &mut fixture.controller,
        command.group_id(),
        command.task_ref(),
        command.role_id(),
        domain::TimestampMs::new(6),
        Some(100),
    )
    .unwrap();
}

/// Supplies the already-admitted durable receipt to its exact application reducer.
pub(super) fn receipt(fixture: &mut stop_recovery::Fixture) {
    stop_receipt(fixture, wire::CommandReceiptStatus::CommandPersisted, 7);
}

/// Delivers the original receipt at a chosen reduction time, including on replay.
fn stop_receipt(
    fixture: &mut stop_recovery::Fixture,
    status: wire::CommandReceiptStatus,
    now: u64,
) {
    let id = fixture.attempt.execution_id();
    safety_stop::receipt(
        &mut fixture.controller,
        fixture.attempt.command().node_id(),
        "s1",
        &wire::CommandReceipt {
            session_id: "s1".into(),
            command_id: format!("cancel-{id}"),
            execution_id: id.into(),
            kind: wire::CommandKind::CommandCancel as i32,
            sequence: 2,
            status: status as i32,
            reason: String::new(),
        },
        domain::TimestampMs::new(7),
        domain::TimestampMs::new(now),
    )
    .unwrap();
}

/// Reads durable manual transitions with their actual reduction times and attempt ownership.
pub(super) fn assert_manual_audit(fixture: &stop_recovery::Fixture, expected: &[(u64, &str)]) {
    let events = fixture.events.decoded_events().unwrap();
    let audit: Vec<_> = events
        .iter()
        .filter_map(|event| {
            if let domain::EventPayload::SafetyStopManualEscalation {
                identity,
                node_id,
                reason,
            } = event.payload()
            {
                assert_eq!(identity.execution_id, fixture.attempt.execution_id());
                assert_eq!(&identity.task_ref, fixture.attempt.command().task_ref());
                assert_eq!(node_id, fixture.attempt.command().node_id());
                Some((event.timestamp().as_millis(), reason.as_str()))
            } else {
                None
            }
        })
        .collect();
    assert_eq!(audit, expected);
}

/// Rejection retains ownership and emits one audit at the first transition, not on receipt replay.
#[test]
fn rejected_stop_receipt_audits_once() {
    let mut fixture = fixture();
    admit(&mut fixture);
    assert_manual_audit(&fixture, &[]);
    for now in [8, 9] {
        stop_receipt(
            &mut fixture,
            wire::CommandReceiptStatus::CommandRejected,
            now,
        );
        assert_eq!(phase(&fixture), "manual_escalation");
        assert!(safety_stop::blocks_cancellation_release(
            &fixture.controller,
            fixture.attempt.command().mission_id()
        ));
        assert_manual_audit(&fixture, &[(8, "Node rejected the durable stop command")]);
    }
}

/// Builds an attempt-bound payload whose software assurance cannot be promoted to device evidence.
fn observation(fixture: &stop_recovery::Fixture) -> serde_json::Value {
    let command = fixture.attempt.command();
    serde_json::json!({
        "execution_id": fixture.attempt.execution_id(),
        "execution_generation": fixture.controller.bridge.current_attempt_generation(command.group_id(), command.task_ref(), command.role_id()).unwrap(),
        "command_id": format!("cancel-{}", fixture.attempt.execution_id()), "safe_state": true,
        "assurance": "software-process"
    })
}

/// Ingests the declared State batch through the maintained Node Protocol projection, with original time.
pub(crate) fn observe(
    fixture: &mut stop_recovery::Fixture,
    session: &str,
    received: u64,
    payload: serde_json::Value,
    confidence: Option<u32>,
) {
    let attempt = fixture.attempt.clone();
    observe_from(
        fixture,
        &attempt,
        (session, 1, "safe-process"),
        received,
        payload,
        confidence,
    );
}

/// Sends a specific declared source observation through the real Node reducer.
fn observe_from(
    fixture: &mut stop_recovery::Fixture,
    attempt: &runtime::ExecutionAttemptSnapshot,
    (session, sequence, export_id): (&str, u64, &str),
    received: u64,
    payload: serde_json::Value,
    confidence: Option<u32>,
) {
    fixture
        .controller
        .bridge
        .consume(
            integration::GrpcNodeEvent::NodeMessage {
                node_id: attempt.command().node_id().to_string(),
                session_id: session.into(),
                message: wire::NodeMessage {
                    message: Some(NodePayload::StateObservationBatch(
                        wire::StateObservationBatch {
                            session_id: session.into(),
                            sequence,
                            observations: vec![wire::StateObservation {
                                export_id: export_id.into(),
                                json_value: serde_json::to_vec(&payload).unwrap(),
                                has_source_observed_at: true,
                                source_observed_at_ms: 999_999_999,
                                has_confidence: confidence.is_some(),
                                confidence_millionths: confidence.unwrap_or(0),
                            }],
                        },
                    )),
                },
            },
            domain::TimestampMs::new(received),
            &fixture.correlation,
        )
        .unwrap();
}

/// Publishes the predecessor's independent exit with the frozen Group attempt coverage.
pub(crate) fn observe_predecessor_exit(fixture: &mut stop_recovery::Fixture, received: u64) {
    let history = fixture.controller.bridge.attempt_history();
    let predecessor = history
        .iter()
        .find(|attempt| attempt.command().task_ref().task_id().as_str() == "prepare")
        .unwrap();
    let payloads: Vec<_> = history.iter().map(|attempt| {
        let command = attempt.command();
        let generation = fixture.controller.bridge.current_attempt_generation(
            command.group_id(), command.task_ref(), command.role_id()
        ).unwrap();
        serde_json::json!({"execution_id":attempt.execution_id(), "execution_generation":generation})
    }).collect();
    let generation = payloads
        .iter()
        .find(|row| row["execution_id"] == predecessor.execution_id())
        .unwrap()["execution_generation"]
        .clone();
    let sequence = if predecessor.command().node_id() == fixture.attempt.command().node_id() {
        2
    } else {
        1
    };
    observe_from(
        fixture,
        predecessor,
        ("s1", sequence, "prepare-process"),
        received,
        serde_json::json!({
            "observations":[{
                "execution_id": predecessor.execution_id(), "execution_generation": generation,
                "command_id": null, "safe_state": true, "assurance": "software-process",
                "terminal_state": "COMPLETED",
                "process_exit": {"instance_id":"simulated-prepare-process", "pid":17, "exit_code":0,
                    "group_id":predecessor.command().group_id(), "attempts":payloads}
            }]
        }),
        None,
    );
}

/// Reads the serialized authority phase without giving tests a second lifecycle map.
fn phase(fixture: &stop_recovery::Fixture) -> String {
    serde_json::to_value(&fixture.controller.safety_stops).unwrap()[fixture.attempt.execution_id()]
        ["record"]["phase"]
        .as_str()
        .unwrap()
        .into()
}

/// Requests hold ownership and fence both ordinary outcomes and explicit Mission continuation.
#[test]
fn stop_request_holds_mission_and_retains_allocation() {
    let mut fixture = fixture();
    let before = fixture.allocations();
    admit(&mut fixture);
    let mission = fixture.attempt.command().task_ref().mission_id();
    assert!(
        fixture
            .controller
            .orchestrator
            .execution(mission)
            .unwrap()
            .isolation()
            .is_some()
    );
    assert!(safety_stop::blocks_release(&fixture.controller, mission));
    assert!(
        application::revalidate_mission_resume(
            &fixture.controller,
            mission,
            domain::TimestampMs::new(8)
        )
        .is_err()
    );
    fixture.fact(2, wire::ExecutionPhase::Cancelled, 8);
    application::apply_runtime_outcomes(
        &mut fixture.controller,
        domain::TimestampMs::new(9),
        &fixture.correlation,
        &mut fixture.events.clone(),
    )
    .unwrap();
    assert_eq!(before, fixture.allocations());
    assert_eq!(phase(&fixture), "stop_requested");
}

/// A command receipt and a terminal Cancelled fact remain insufficient without safe-state evidence.
#[test]
fn accepted_cancel_is_not_stop_confirmation() {
    let mut fixture = fixture();
    admit(&mut fixture);
    receipt(&mut fixture);
    fixture.fact(2, wire::ExecutionPhase::Cancelled, 8);
    safety_stop::tick(&mut fixture.controller, domain::TimestampMs::new(9)).unwrap();
    assert_eq!(phase(&fixture), "stop_command_accepted");
    assert!(safety_stop::blocks_release(
        &fixture.controller,
        fixture.attempt.command().task_ref().mission_id()
    ));
}

/// Exact timely evidence confirms software stopping and remains monotonic after the deadline.
#[test]
fn complete_software_stop_proof_survives_later_ticks_and_restore_validation() {
    let mut fixture = fixture();
    admit(&mut fixture);
    receipt(&mut fixture);
    fixture.fact(2, wire::ExecutionPhase::Cancelled, 8);
    let observation = observation(&fixture);
    observe(
        &mut fixture,
        "s1",
        9,
        serde_json::json!({"observations": [observation]}),
        Some(900_000),
    );
    safety_stop::tick(&mut fixture.controller, domain::TimestampMs::new(10)).unwrap();
    assert_eq!(phase(&fixture), "stop_confirmed");
    assert!(!safety_stop::validate_restored(&fixture.controller).unwrap());
    let original = serde_json::to_value(&fixture.controller.safety_stops).unwrap();
    safety_stop::tick(&mut fixture.controller, domain::TimestampMs::new(200)).unwrap();
    assert_eq!(
        original,
        serde_json::to_value(&fixture.controller.safety_stops).unwrap()
    );
    assert!(!safety_stop::blocks_release(
        &fixture.controller,
        fixture.attempt.command().task_ref().mission_id()
    ));
    let allocation = fixture.allocations();
    application::apply_runtime_outcomes(
        &mut fixture.controller,
        domain::TimestampMs::new(200),
        &fixture.correlation,
        &mut fixture.events.clone(),
    )
    .unwrap();
    assert_eq!(
        allocation,
        fixture.allocations(),
        "confirmed cancellation cannot become natural failure release"
    );
    assert!(
        fixture
            .controller
            .orchestrator
            .execution(fixture.attempt.command().mission_id())
            .unwrap()
            .isolation()
            .is_some()
    );
    let mut corrupt = original;
    corrupt[fixture.attempt.execution_id()]["safe_proof"]["observation"]["safe_state"] =
        serde_json::json!(false);
    fixture.controller.safety_stops = serde_json::from_value(corrupt).unwrap();
    assert!(safety_stop::validate_restored(&fixture.controller).is_err());
}

/// Source, attempt, confidence, assurance, duplicates and original receive TTL all fence confirmation.
#[test]
fn unsafe_or_stale_observations_cannot_confirm_stop() {
    for case in [
        "old-session",
        "old-generation",
        "wrong-command",
        "wrong-assurance",
        "duplicates",
        "low-confidence",
        "missing-confidence",
        "stale",
        "before-request",
    ] {
        let mut fixture = fixture();
        admit(&mut fixture);
        receipt(&mut fixture);
        fixture.fact(2, wire::ExecutionPhase::Cancelled, 8);
        let mut observation = observation(&fixture);
        match case {
            "old-generation" => observation["execution_generation"] = serde_json::json!(0),
            "wrong-command" => observation["command_id"] = serde_json::json!("different"),
            "wrong-assurance" => observation["assurance"] = serde_json::json!("device-observation"),
            _ => {}
        }
        let payload = if case == "duplicates" {
            serde_json::json!({"observations": [observation.clone(), observation]})
        } else {
            serde_json::json!({"observations": [observation]})
        };
        let confidence = match case {
            "low-confidence" => Some(799_999),
            "missing-confidence" => None,
            _ => Some(900_000),
        };
        observe(
            &mut fixture,
            if case == "old-session" { "s0" } else { "s1" },
            if case == "before-request" { 5 } else { 9 },
            payload,
            confidence,
        );
        safety_stop::tick(
            &mut fixture.controller,
            domain::TimestampMs::new(if case == "stale" { 19 } else { 10 }),
        )
        .unwrap();
        assert_ne!(phase(&fixture), "stop_confirmed", "{case}");
    }
}

/// An otherwise successful local terminal cannot substitute for a cancelled stop lifecycle.
#[test]
fn completed_operation_does_not_invent_stop_confirmation() {
    let mut fixture = fixture();
    admit(&mut fixture);
    receipt(&mut fixture);
    fixture.fact(2, wire::ExecutionPhase::Completed, 8);
    let observation = observation(&fixture);
    observe(
        &mut fixture,
        "s1",
        9,
        serde_json::json!({"observations": [observation]}),
        Some(900_000),
    );
    safety_stop::tick(&mut fixture.controller, domain::TimestampMs::new(10)).unwrap();
    assert_eq!(phase(&fixture), "safe_state_observed");
}

/// Queueing cannot make a timely original receive late, while freshness still uses the decision clock.
#[test]
fn timely_fresh_proof_can_reduce_after_the_receive_deadline() {
    let mut fixture = fixture();
    admit(&mut fixture);
    receipt(&mut fixture);
    fixture.fact(2, wire::ExecutionPhase::Cancelled, 8);
    let observation = observation(&fixture);
    observe(
        &mut fixture,
        "s1",
        105,
        serde_json::json!({"observations": [observation]}),
        Some(900_000),
    );
    safety_stop::tick(&mut fixture.controller, domain::TimestampMs::new(108)).unwrap();
    assert_eq!(phase(&fixture), "stop_confirmed");
    assert!(!safety_stop::validate_restored(&fixture.controller).unwrap());
}

/// The production timer expires silent stops, checkpoints the fence and preserves ownership.
#[test]
fn silent_stop_escalates_in_the_actual_timer_transaction() {
    let mut fixture = fixture();
    admit(&mut fixture);
    let before = fixture.allocations();
    let controller = Arc::new(Mutex::new(fixture.controller.clone()));
    let writer = Arc::new(crate::application::ApplicationWriter::default());
    for now in [106, 107] {
        application::drive_application_timer(
            &controller,
            &fixture.events,
            &writer,
            domain::TimestampMs::new(now),
            None,
        )
        .unwrap();
        assert_eq!(fixture.events.decoded_events().unwrap().iter().filter(|event| matches!(
            event.payload(), domain::EventPayload::SafetyStopManualEscalation { identity, reason, .. }
                if identity.execution_id == fixture.attempt.execution_id() && reason.contains("deadline")
        )).count(), 1);
    }
    fixture.controller = controller.lock().unwrap().clone();
    assert_eq!(phase(&fixture), "manual_escalation");
    assert_eq!(before, fixture.allocations());
    let checkpoint = fixture.events.load_checkpoint().unwrap().unwrap();
    assert_eq!(
        checkpoint.schema,
        state::CONTROLLER_AUTHORITY_CHECKPOINT_SCHEMA
    );
    assert!(checkpoint.checkpoint_json.contains("manual_escalation"));
}

/// Legacy confirmation is retained as manual evidence and its missing hold is installed transactionally.
#[test]
fn legacy_stop_confirmation_requires_reconciliation_and_migrates_hold() {
    /// Reads the historical wrapper through the production migration hook.
    #[derive(serde::Deserialize)]
    struct LegacyWrapper {
        /// Uses the same version-aware deserializer as the composition checkpoint.
        #[serde(deserialize_with = "safety_stop::deserialize_purposes")]
        stops: BTreeMap<String, safety_stop::SafetyStopPurpose>,
    }
    let mut fixture = fixture();
    let command = fixture.attempt.command();
    let id = fixture.attempt.execution_id();
    let wrapper: LegacyWrapper = serde_json::from_value(serde_json::json!({"stops": {id: {
        "group_id": command.group_id(), "task_ref": command.task_ref(), "role_id": command.role_id(),
        "execution_id": id, "generation": 1, "controller_epoch": "legacy-epoch", "policy_digest": "legacy-unverified",
        "requested_at": 6, "deadline": 106, "phase": "stop_confirmed", "node_id": command.node_id(),
        "session_id": "s1", "stopped_at": 8, "safe_at": 9
    }}})).unwrap();
    fixture.controller.safety_stops = wrapper.stops;
    assert_eq!(phase(&fixture), "manual_escalation");
    assert!(safety_stop::validate_restored(&fixture.controller).unwrap());
    fixture.events.begin_batch().unwrap();
    safety_stop::restore_holds(&mut fixture.controller).unwrap();
    application::save_controller_checkpoint(
        &fixture.events,
        &server_checkpoint_json(&fixture.controller).unwrap(),
    )
    .unwrap();
    fixture.events.commit_batch().unwrap();
    assert!(!safety_stop::validate_restored(&fixture.controller).unwrap());
    assert!(safety_stop::blocks_release(
        &fixture.controller,
        fixture.attempt.command().task_ref().mission_id()
    ));
}

/// Registers the same software operation with a Node-declared 90-second stop interval.
fn long_stop_fixture() -> stop_recovery::Fixture {
    let mut fixture = stop_recovery::Fixture::new();
    let attempt = fixture.attempt.clone();
    declare_observation_source(
        &mut fixture,
        &attempt,
        "safe-process",
        domain::PROCESS_EXIT_OBSERVATION_SCHEMA,
        "software-process",
        5,
        90_000,
    );
    fixture
}

/// An unrepresentable declared deadline cannot partially hold the Group or append stop events.
#[test]
fn overflowing_declared_stop_deadline_preserves_group() {
    let mut fixture = long_stop_fixture();
    let before = server_checkpoint_json(&fixture.controller).unwrap();
    let sequence = fixture.events.latest_sequence().unwrap();
    let error = safety_stop::admit_group_stop(
        &mut fixture.controller,
        fixture.attempt.command().group_id(),
        domain::TimestampMs::new(u64::MAX - 10_000),
        None,
    )
    .unwrap_err();
    assert!(error.contains("deadline overflow"));
    assert_eq!(server_checkpoint_json(&fixture.controller).unwrap(), before);
    assert_eq!(fixture.events.latest_sequence().unwrap(), sequence);
}

/// Both public Cancel routes must freeze the declared interval or the missing-support fallback.
#[tokio::test]
async fn http_cancels_persist_declared_deadline_or_missing_support_fallback() {
    for mission in [true, false] {
        for declared in [true, false] {
            let fixture = if declared {
                long_stop_fixture()
            } else {
                stop_recovery::Fixture::new()
            };
            let execution_id = fixture.attempt.execution_id();
            let path = if mission {
                format!(
                    "/v1/missions/{}/cancel",
                    fixture.attempt.command().mission_id()
                )
            } else {
                format!("/v1/executions/{execution_id}/cancel")
            };
            let controller = Arc::new(Mutex::new(fixture.controller));
            let (status, response) =
                super::admission::request(&controller, &fixture.events, "POST", &path, b"{}").await;
            assert!(status.contains("202 Accepted"), "{status} {response}");
            let saved: serde_json::Value = serde_json::from_str(
                &fixture
                    .events
                    .load_checkpoint()
                    .unwrap()
                    .unwrap()
                    .checkpoint_json,
            )
            .unwrap();
            let record: domain::SafetyStopRecord =
                serde_json::from_value(saved["safety_stops"][execution_id]["record"].clone())
                    .unwrap();
            assert_eq!(
                record.deadline.as_millis() - record.requested_at.as_millis(),
                if declared { 90_000 } else { 10_000 },
                "{path}"
            );
            assert_eq!(
                record.phase,
                if declared {
                    domain::SafetyStopPhase::StopRequested
                } else {
                    domain::SafetyStopPhase::ManualEscalation
                }
            );
        }
    }
}

/// The public Mission cancellation route releases ownership only after the complete software proof.
#[tokio::test]
async fn confirmed_software_stop_allows_public_mission_cancellation() {
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    let mut fixture = fixture();
    admit(&mut fixture);
    receipt(&mut fixture);
    fixture.fact(2, wire::ExecutionPhase::Cancelled, 8);
    let observation = observation(&fixture);
    observe(
        &mut fixture,
        "s1",
        9,
        serde_json::json!({"observations": [observation]}),
        Some(900_000),
    );
    safety_stop::tick(&mut fixture.controller, domain::TimestampMs::new(10)).unwrap();
    let controller = Arc::new(Mutex::new(fixture.controller.clone()));
    let gate = Arc::new(crate::application::ApplicationWriter::default());
    let clock = runtime::FixedClock::new(domain::TimestampMs::new(10));
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = listener.local_addr().unwrap();
    let server = async {
        let (mut stream, _) = listener.accept().await.unwrap();
        handle_http_connection(
            &mut stream,
            &controller,
            &fixture.events,
            &gate,
            &clock,
            None,
            None,
        )
        .await
        .unwrap();
    };
    let client = async {
        let mut stream = tokio::net::TcpStream::connect(address).await.unwrap();
        stream.write_all(b"POST /v1/missions/mission-recovery-driver/cancel HTTP/1.1\r\nHost: localhost\r\nContent-Length: 0\r\n\r\n").await.unwrap();
        let mut response = String::new();
        stream.read_to_string(&mut response).await.unwrap();
        assert!(response.starts_with("HTTP/1.1 202 Accepted"));
        assert!(response.contains("Cancelled"));
    };
    tokio::time::timeout(Duration::from_secs(5), async {
        tokio::join!(server, client);
    })
    .await
    .unwrap();
    fixture.controller = controller.lock().unwrap().clone();
    assert_eq!(
        fixture
            .controller
            .orchestrator
            .execution(fixture.attempt.command().mission_id())
            .unwrap()
            .lifecycle(),
        orchestration::MissionExecutionLifecycle::Cancelled
    );
    assert!(
        fixture
            .controller
            .bridge
            .control()
            .allocation_snapshot(domain::TimestampMs::new(10))
            .unwrap()
            .allocations()
            .is_empty()
    );
}

/// Produces explicit synthetic process-exit coverage, distinct from the execution store.
fn process_observation(fixture: &stop_recovery::Fixture, terminal: &str) -> serde_json::Value {
    let command = fixture.attempt.command();
    let generation = fixture
        .controller
        .bridge
        .current_attempt_generation(command.group_id(), command.task_ref(), command.role_id())
        .unwrap();
    serde_json::json!({
        "execution_id": fixture.attempt.execution_id(), "execution_generation": generation,
        "command_id": null, "safe_state": true, "assurance": "software-process",
        "terminal_state": terminal,
        "process_exit": { "instance_id":"synthetic-original-process", "pid":17, "exit_code":0,
            "group_id":command.group_id().as_str(),
            "attempts":[{"execution_id":fixture.attempt.execution_id(),"execution_generation":generation}]}
    })
}

/// Natural execution failure plus independent exit closes the safety hold without a fake Cancelled.
#[test]
fn original_worker_exit_closes_natural_failure_without_cancel_receipt() {
    let mut fixture = fixture_with_process_exit(true);
    fixture.fact(2, wire::ExecutionPhase::Failed, 5);
    admit(&mut fixture);
    let value = process_observation(&fixture, "FAILED");
    observe(
        &mut fixture,
        "s1",
        9,
        serde_json::json!({"observations":[value]}),
        None,
    );
    safety_stop::tick(&mut fixture.controller, domain::TimestampMs::new(10)).unwrap();
    assert_eq!(phase(&fixture), "stop_confirmed");
    assert_eq!(
        fixture
            .controller
            .bridge
            .execution_status(fixture.attempt.execution_id()),
        Some(orchestration::RemoteExecutionStatus::Failed)
    );
    assert!(!safety_stop::validate_restored(&fixture.controller).unwrap());
    application::apply_runtime_outcomes(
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
            .execution(fixture.attempt.command().mission_id())
            .unwrap()
            .lifecycle(),
        orchestration::MissionExecutionLifecycle::Failed
    );
}

/// A real receipt received before the natural failure must not prevent independent exit confirmation.
#[test]
fn process_exit_after_cancel_receipt_preserves_original_failed_result() {
    let mut fixture = fixture_with_process_exit(true);
    admit(&mut fixture);
    receipt(&mut fixture);
    fixture.fact(2, wire::ExecutionPhase::Failed, 8);
    let value = process_observation(&fixture, "FAILED");
    observe(
        &mut fixture,
        "s1",
        9,
        serde_json::json!({"observations":[value]}),
        None,
    );
    safety_stop::tick(&mut fixture.controller, domain::TimestampMs::new(10)).unwrap();
    assert_eq!(phase(&fixture), "stop_confirmed");
    assert!(!safety_stop::validate_restored(&fixture.controller).unwrap());
}

/// Process exit cannot stand in for actual command admission when the claimed lifecycle is Cancelled.
#[test]
fn cancelled_process_still_requires_the_real_durable_cancel_receipt() {
    let mut fixture = fixture_with_process_exit(true);
    admit(&mut fixture);
    fixture.fact(2, wire::ExecutionPhase::Cancelled, 8);
    let value = process_observation(&fixture, "CANCELLED");
    observe(
        &mut fixture,
        "s1",
        9,
        serde_json::json!({"observations":[value]}),
        None,
    );
    safety_stop::tick(&mut fixture.controller, domain::TimestampMs::new(10)).unwrap();
    assert_eq!(phase(&fixture), "stop_requested");
    receipt(&mut fixture);
    safety_stop::tick(&mut fixture.controller, domain::TimestampMs::new(10)).unwrap();
    assert_eq!(phase(&fixture), "stop_confirmed");
}

/// Wrong process coverage, source or status cannot convert terminal flags into stop authority.
#[test]
fn process_exit_identity_coverage_status_and_schema_fail_closed() {
    for fault in [
        "group",
        "generation",
        "partial",
        "duplicate",
        "extra",
        "status",
        "source",
        "pid",
        "legacy",
    ] {
        let mut fixture = fixture_with_process_exit(fault != "legacy");
        fixture.fact(2, wire::ExecutionPhase::Failed, 5);
        admit(&mut fixture);
        let mut value = process_observation(&fixture, "FAILED");
        match fault {
            "group" => value["process_exit"]["group_id"] = serde_json::json!("other"),
            "generation" => {
                value["process_exit"]["attempts"][0]["execution_generation"] =
                    serde_json::json!(999)
            }
            "partial" => value["process_exit"]["attempts"] = serde_json::json!([]),
            "duplicate" => {
                let entry = value["process_exit"]["attempts"][0].clone();
                value["process_exit"]["attempts"]
                    .as_array_mut()
                    .unwrap()
                    .push(entry);
            }
            "extra" => value["process_exit"]["attempts"]
                .as_array_mut()
                .unwrap()
                .push(serde_json::json!({"execution_id":"not-current", "execution_generation":1})),
            "status" => value["terminal_state"] = serde_json::json!("COMPLETED"),
            "pid" => value["process_exit"]["pid"] = serde_json::json!(0),
            _ => {}
        }
        observe(
            &mut fixture,
            if fault == "source" { "old" } else { "s1" },
            9,
            serde_json::json!({"observations":[value]}),
            Some(900_000),
        );
        safety_stop::tick(&mut fixture.controller, domain::TimestampMs::new(10)).unwrap();
        assert_ne!(phase(&fixture), "stop_confirmed", "{fault}");
    }
}

/// A naturally Completed local attempt can be stopped without becoming semantic success.
#[test]
fn completed_original_worker_exit_retains_the_mission_hold() {
    let mut fixture = fixture_with_process_exit(true);
    admit(&mut fixture);
    fixture.fact(2, wire::ExecutionPhase::Completed, 8);
    let value = process_observation(&fixture, "COMPLETED");
    observe(
        &mut fixture,
        "s1",
        9,
        serde_json::json!({"observations":[value]}),
        None,
    );
    safety_stop::tick(&mut fixture.controller, domain::TimestampMs::new(10)).unwrap();
    assert_eq!(phase(&fixture), "stop_confirmed");
    assert!(!safety_stop::validate_restored(&fixture.controller).unwrap());
    let mission = fixture
        .controller
        .orchestrator
        .execution(fixture.attempt.command().mission_id())
        .unwrap();
    assert!(mission.isolation().is_some());
    assert_eq!(
        mission.lifecycle(),
        orchestration::MissionExecutionLifecycle::Running
    );
    assert_eq!(
        fixture
            .controller
            .bridge
            .execution_status(fixture.attempt.execution_id()),
        Some(orchestration::RemoteExecutionStatus::Completed)
    );
}

/// Restoring a process proof must retain its exact original Group coverage and terminal state.
#[test]
fn process_stop_checkpoint_retains_original_frozen_coverage_and_status() {
    let mut fixture = fixture_with_process_exit(true);
    fixture.fact(2, wire::ExecutionPhase::Failed, 5);
    admit(&mut fixture);
    let value = process_observation(&fixture, "FAILED");
    observe(
        &mut fixture,
        "s1",
        9,
        serde_json::json!({"observations":[value]}),
        None,
    );
    safety_stop::tick(&mut fixture.controller, domain::TimestampMs::new(10)).unwrap();
    let original = serde_json::to_value(&fixture.controller.safety_stops).unwrap();
    for fault in ["missing-coverage", "wrong-coverage", "terminal"] {
        let mut corrupt = original.clone();
        let purpose = &mut corrupt[fixture.attempt.execution_id()];
        match fault {
            "missing-coverage" => {
                purpose.as_object_mut().unwrap().remove("process_attempts");
            }
            "wrong-coverage" => {
                purpose["process_attempts"][0]["execution_generation"] = serde_json::json!(999)
            }
            _ => {
                purpose["safe_proof"]["observation"]["terminal_state"] =
                    serde_json::json!("COMPLETED")
            }
        }
        fixture.controller.safety_stops = serde_json::from_value(corrupt).unwrap();
        assert!(
            safety_stop::validate_restored(&fixture.controller).is_err(),
            "{fault}"
        );
    }
    fixture.controller.safety_stops = serde_json::from_value(original).unwrap();
    assert!(!safety_stop::validate_restored(&fixture.controller).unwrap());
}

/// Explicit wrapper upgrade admits legacy evidence but cannot smuggle new process-stop authority.
#[test]
fn previous_wrapper_cannot_contain_process_stop_authority() {
    for process in [false, true] {
        let mut fixture = fixture_with_process_exit(process);
        admit(&mut fixture);
        let mut saved: ServerCheckpoint = serde_json::from_str(
            &application::server_checkpoint_json(&fixture.controller).unwrap(),
        )
        .unwrap();
        application::validate_isolation_checkpoint_schema(&saved).unwrap();
        for schema in [
            PRE_ARCHIVE_ABORT_SERVER_CHECKPOINT_SCHEMA,
            PRE_CATALOG_ADOPTION_SERVER_CHECKPOINT_SCHEMA,
            PRE_CATALOG_ARCHIVE_SERVER_CHECKPOINT_SCHEMA,
            PRE_ARTIFACT_REFERENCE_SERVER_CHECKPOINT_SCHEMA,
            PRE_QUOTA_POLICY_SERVER_CHECKPOINT_SCHEMA,
            PRE_RESOURCE_COMMIT_SERVER_CHECKPOINT_SCHEMA,
        ] {
            saved.schema = schema.into();
            application::validate_isolation_checkpoint_schema(&saved).unwrap();
        }
        saved.schema = PRE_OBSERVABILITY_SERVER_CHECKPOINT_SCHEMA.into();
        application::validate_isolation_checkpoint_schema(&saved).unwrap();
        for schema in [
            PRE_INTEGRATION_SERVER_CHECKPOINT_SCHEMA,
            "roboguide.controller-checkpoint/v32",
        ] {
            saved.schema = schema.into();
            assert_eq!(
                application::validate_isolation_checkpoint_schema(&saved).is_ok(),
                !process,
                "{schema}"
            );
        }
    }
}

/// Declares an explicit software observation gate over the registered test export, without device evidence.
fn active_hazard_registry(fixture: &stop_recovery::Fixture) -> domain::DecisionPolicyRegistry {
    let command = fixture.attempt.command();
    let export = fixture
        .controller
        .bridge
        .state()
        .node(command.node_id())
        .unwrap()
        .registration()
        .state_exports()[0]
        .clone();
    let policy = domain::DecisionEvidencePolicy::new(
        "software-hazard",
        1,
        export.object().clone(),
        export.export_id(),
        BTreeSet::from([domain::StateSemantic::Observed]),
        BTreeSet::from([domain::StateSource::Node {
            node_id: command.node_id().clone(),
            local_system_id: export.local_system_id().clone(),
        }]),
        10,
        None,
        BTreeSet::from([domain::DecisionKind::Readiness]),
        domain::ConflictReducer::RequireEquivalent,
    )
    .unwrap();
    let mut value = serde_json::to_value(policy).unwrap();
    value["payload_schema"] = export.payload_schema().into();
    serde_json::from_value(serde_json::json!({
        "schema_version":"roboguide.decision-policy-registry/v0.3", "registry_id":"software-hazards", "revision":1,
        "gates":{"software-hazard":{
            "active_stop_timeout_ms":100,"tenant_id":"local","enabled":true,"policy":value,
            "target":{"operation":command.intent().operation()},"candidate_source_only":true,
            "require_current_session":true,"condition":{"kind":"boolean","pointer":"/safe_state","value":true}
        }}
    })).unwrap()
}

/// A fresh attributed source is admitted; its original receive expiry stops the full Group without renewal.
#[test]
fn active_hazard_expiry_retains_original_watch_hold_and_stop_deadline() {
    let mut fixture = long_stop_fixture();
    let before = server_checkpoint_json(&fixture.controller).unwrap();
    application::hazards::monitor(&mut fixture.controller, domain::TimestampMs::new(5)).unwrap();
    assert_eq!(server_checkpoint_json(&fixture.controller).unwrap(), before);
    let registry = active_hazard_registry(&fixture);
    fixture
        .controller
        .bridge
        .control_mut()
        .accept_decision_policy_registry(registry, 0)
        .unwrap();
    let payload = observation(&fixture);
    observe(&mut fixture, "s1", 6, payload, None);
    application::hazards::monitor(&mut fixture.controller, domain::TimestampMs::new(7)).unwrap();
    assert!(fixture.controller.safety_stops.is_empty());
    let group = fixture.attempt.command().group_id();
    assert!(application::hazards::delivery_permitted(
        &fixture.controller,
        group,
        domain::TimestampMs::new(7)
    ));
    application::hazards::validate_restored(&fixture.controller).unwrap();
    application::hazards::monitor(&mut fixture.controller, domain::TimestampMs::new(17)).unwrap();
    let original = serde_json::to_value(&fixture.controller.hazards).unwrap();
    let deadline = serde_json::to_value(&fixture.controller.safety_stops).unwrap()
        [fixture.attempt.execution_id()]["record"]["deadline"]
        .clone();
    assert_eq!(
        deadline, 117,
        "100 ms hazard cap on a 90 s Node declaration"
    );
    assert!(
        fixture
            .controller
            .orchestrator
            .execution(fixture.attempt.command().mission_id())
            .unwrap()
            .isolation()
            .is_some()
    );
    application::hazards::monitor(&mut fixture.controller, domain::TimestampMs::new(18)).unwrap();
    assert_eq!(
        serde_json::to_value(&fixture.controller.hazards).unwrap(),
        original
    );
    assert_eq!(
        serde_json::to_value(&fixture.controller.safety_stops).unwrap()
            [fixture.attempt.execution_id()]["record"]["deadline"],
        deadline
    );
    application::hazards::validate_restored(&fixture.controller).unwrap();
    let mut saved: ServerCheckpoint =
        serde_json::from_str(&server_checkpoint_json(&fixture.controller).unwrap()).unwrap();
    saved.schema = PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA.into();
    assert!(
        validate_isolation_checkpoint_schema(&saved)
            .unwrap_err()
            .contains("active hazard")
    );
    saved.schema = SERVER_CHECKPOINT_SCHEMA.into();
    saved.hazards = None;
    assert!(validate_isolation_checkpoint_schema(&saved).is_err());
}

/// Disabling an original safe gate cannot silently remove protection from an already running attempt.
#[test]
fn active_hazard_revocation_stops_under_its_original_policy() {
    let mut fixture = fixture_with_process_exit(true);
    let mut registry = active_hazard_registry(&fixture);
    fixture
        .controller
        .bridge
        .control_mut()
        .accept_decision_policy_registry(registry.clone(), 0)
        .unwrap();
    let payload = observation(&fixture);
    observe(&mut fixture, "s1", 6, payload, None);
    application::hazards::monitor(&mut fixture.controller, domain::TimestampMs::new(7)).unwrap();
    registry.revision = 2;
    registry.gates.get_mut("software-hazard").unwrap().enabled = false;
    registry
        .gates
        .get_mut("software-hazard")
        .unwrap()
        .policy
        .revision = 2;
    fixture
        .controller
        .bridge
        .control_mut()
        .accept_decision_policy_registry(registry, 1)
        .unwrap();
    application::hazards::monitor(&mut fixture.controller, domain::TimestampMs::new(8)).unwrap();
    assert!(safety_stop::blocks_release(
        &fixture.controller,
        fixture.attempt.command().mission_id()
    ));
    assert!(!application::hazards::delivery_permitted(
        &fixture.controller,
        fixture.attempt.command().group_id(),
        domain::TimestampMs::new(8)
    ));
    application::hazards::validate_restored(&fixture.controller).unwrap();
}

/// Builds a synthetic device observation bound to the current attempt and generation.
pub(crate) fn natural_device_payload(fixture: &stop_recovery::Fixture) -> serde_json::Value {
    let command = fixture.attempt.command();
    let generation = fixture
        .controller
        .bridge
        .current_attempt_generation(command.group_id(), command.task_ref(), command.role_id())
        .unwrap();
    serde_json::json!({"observations":[{
        "execution_id": fixture.attempt.execution_id(),
        "execution_generation": generation,
        "command_id": null,
        "safe_state": true,
        "assurance": "device-observation",
        "terminal_state": "FAILED",
    }]})
}

/// Replays a failed Task after a satisfied predecessor using the live stop reducer.
#[test]
fn low_battery_natural_failure_confirms_stop_after_device_safe_state() {
    let mut fixture = with_observation_source(
        stop_recovery::Fixture::with_completed_predecessor(),
        domain::SAFE_STATE_OBSERVATION_SCHEMA,
        "device-observation",
        6,
    );
    let command = fixture.attempt.command().clone();
    let attempt = fixture.attempt.execution_id().to_owned();
    let admission = fixture.allocations();
    fixture.fact_with_reason(
        2,
        wire::ExecutionPhase::Failed,
        "simulated local low battery",
        7,
    );
    safety_stop::admit(
        &mut fixture.controller,
        command.group_id(),
        command.task_ref(),
        command.role_id(),
        domain::TimestampMs::new(8),
        Some(100),
    )
    .unwrap();
    safety_stop::tick(&mut fixture.controller, domain::TimestampMs::new(8)).unwrap();
    assert!(!safety_stop::attempt_confirmed(
        &fixture.controller,
        &attempt
    ));

    let payload = natural_device_payload(&fixture);
    observe(&mut fixture, "s1", 9, payload, Some(900_000));
    safety_stop::tick(&mut fixture.controller, domain::TimestampMs::new(10)).unwrap();
    let checkpoint = serde_json::to_value(&fixture.controller.safety_stops).unwrap();
    assert!(checkpoint[&attempt]["accepted_at"].is_null());
    assert!(checkpoint[&attempt]["receipt_digest"].is_null());
    assert_eq!(checkpoint[&attempt]["record"]["confirmed_at"], 9);
    fixture.controller.safety_stops = serde_json::from_value(checkpoint.clone()).unwrap();
    assert!(!safety_stop::validate_restored(&fixture.controller).unwrap());
    for clock in [11, 200] {
        safety_stop::tick(&mut fixture.controller, domain::TimestampMs::new(clock)).unwrap();
    }
    assert_eq!(
        serde_json::to_value(&fixture.controller.safety_stops).unwrap(),
        checkpoint,
        "reduction cannot repeat or renew the original confirmation"
    );
    let control = fixture.controller.bridge.control();
    let group = control.group(command.group_id()).unwrap();
    let finished = domain::TaskRef::new(
        command.mission_id().clone(),
        domain::TaskId::new("prepare").unwrap(),
    );
    assert_eq!(
        group.task_execution(&finished).unwrap().lifecycle(),
        domain::TaskExecutionLifecycle::Completed,
    );
    assert_eq!(fixture.controller.bridge.attempt_history().len(), 2);
    assert_eq!(fixture.allocations(), admission);
    assert_eq!(
        fixture.controller.bridge.execution_status(&attempt),
        Some(orchestration::RemoteExecutionStatus::Failed),
    );
    assert_eq!(phase(&fixture), "stop_confirmed");
    assert!(safety_stop::attempt_confirmed(
        &fixture.controller,
        &attempt
    ));
    assert!(!safety_stop::blocks_release(
        &fixture.controller,
        command.mission_id()
    ));
}

/// The Controller timer commits the live observation along with its original Failed attempt.
#[test]
fn natural_device_stop_persists_in_the_controller_timer_transaction() {
    let mut fixture =
        fixture_with_schema(domain::SAFE_STATE_OBSERVATION_SCHEMA, "device-observation");
    fixture.fact(2, wire::ExecutionPhase::Failed, 5);
    admit(&mut fixture);
    let proof = natural_device_payload(&fixture);
    observe(&mut fixture, "s1", 8, proof, Some(900_000));
    let attempt = fixture.attempt.execution_id().to_owned();
    let controller = Arc::new(Mutex::new(fixture.controller));
    let writer = Arc::new(application::ApplicationWriter::default());
    application::drive_application_timer(
        &controller,
        &fixture.events,
        &writer,
        domain::TimestampMs::new(10),
        None,
    )
    .unwrap();
    let checkpoint = fixture.events.load_checkpoint().unwrap().unwrap();
    let persisted: serde_json::Value = serde_json::from_str(&checkpoint.checkpoint_json).unwrap();
    let stop = &persisted["safety_stops"][&attempt];
    assert_eq!(stop["record"]["phase"], "stop_confirmed");
    assert_eq!(stop["record"]["confirmed_at"], 8);
    assert!(stop["receipt_digest"].is_null());
    let live = controller.lock().unwrap();
    assert!(safety_stop::attempt_confirmed(&live, &attempt));
    assert_eq!(
        live.bridge.execution_status(&attempt),
        Some(orchestration::RemoteExecutionStatus::Failed)
    );
    assert_eq!(live.bridge.attempt_history().len(), 1);
}

/// Invalid, mistimed, or mixed evidence leaves the original stop purpose and ownership held.
#[test]
fn live_natural_device_stop_rejects_mismatched_evidence() {
    for case in [
        "no-failure",
        "observation-before-failure",
        "stale",
        "expired-stop",
        "old-generation",
        "wrong-execution",
        "wrong-session",
        "unsafe-device",
        "ambiguous-batch",
    ] {
        let mut fixture =
            fixture_with_schema(domain::SAFE_STATE_OBSERVATION_SCHEMA, "device-observation");
        if !matches!(case, "no-failure" | "observation-before-failure") {
            fixture.fact(2, wire::ExecutionPhase::Failed, 5);
        }
        admit(&mut fixture);
        let original = fixture.allocations();
        let mut data = natural_device_payload(&fixture);
        let mut session = "s1";
        let mut now = 10;
        match case {
            "stale" => now = 20,
            "expired-stop" => now = 106,
            "old-generation" => data["observations"][0]["execution_generation"] = 0.into(),
            "wrong-execution" => data["observations"][0]["execution_id"] = "another-attempt".into(),
            "wrong-session" => session = "previous-session",
            "unsafe-device" => data["observations"][0]["safe_state"] = false.into(),
            "ambiguous-batch" => {
                let duplicate = data["observations"][0].clone();
                data["observations"].as_array_mut().unwrap().push(duplicate);
            }
            _ => {}
        }
        let received = if case == "expired-stop" { 106 } else { 8 };
        observe(&mut fixture, session, received, data, Some(900_000));
        if case == "observation-before-failure" {
            fixture.fact(2, wire::ExecutionPhase::Failed, 9);
        }
        safety_stop::tick(&mut fixture.controller, domain::TimestampMs::new(now)).unwrap();
        assert!(
            safety_stop::blocks_release(
                &fixture.controller,
                fixture.attempt.command().mission_id()
            ),
            "{case} unexpectedly cleared the stop barrier"
        );
        assert_eq!(fixture.allocations(), original, "{case}");
    }
}

/// Builds a sealed checkpoint fixture for a natural device failure without a synthetic Cancel receipt.
fn sealed_natural_device_failure_fixture(
    failed_phase: Option<wire::ExecutionPhase>,
    terminal_state: Option<&str>,
    command_id: Option<&str>,
    safe_state: bool,
    assurance: &str,
) -> stop_recovery::Fixture {
    let mut fixture =
        fixture_with_schema(domain::SAFE_STATE_OBSERVATION_SCHEMA, "device-observation");
    if let Some(phase) = failed_phase {
        fixture.fact(2, phase, 5);
    }
    admit(&mut fixture);
    let command = fixture.attempt.command();
    let generation = fixture
        .controller
        .bridge
        .current_attempt_generation(command.group_id(), command.task_ref(), command.role_id())
        .unwrap();
    let payload = serde_json::json!({"observations":[{
        "execution_id": fixture.attempt.execution_id(),
        "execution_generation": generation,
        "command_id": command_id,
        "safe_state": safe_state,
        "assurance": assurance,
        "terminal_state": terminal_state,
    }]});
    observe(&mut fixture, "s1", 9, payload, Some(900_000));
    safety_stop::seal_natural_device_failure_for_test(
        &mut fixture.controller,
        fixture.attempt.execution_id(),
        domain::TimestampMs::new(10),
    )
    .unwrap();
    fixture
}

/// Retained natural device failure stop confirmations restore when bound to a Failed attempt.
#[test]
fn retained_natural_device_failure_confirmation_restores_strictly() {
    let mut fixture = sealed_natural_device_failure_fixture(
        Some(wire::ExecutionPhase::Failed),
        Some("FAILED"),
        None,
        true,
        "device-observation",
    );
    let saved = serde_json::to_value(&fixture.controller.safety_stops).unwrap();
    fixture.controller.safety_stops = serde_json::from_value(saved).unwrap();
    assert!(!safety_stop::validate_restored(&fixture.controller).unwrap());
    let execution_id = fixture.attempt.execution_id().to_owned();
    assert!(safety_stop::attempt_confirmed(
        &fixture.controller,
        &execution_id
    ));
    assert!(!safety_stop::blocks_release(
        &fixture.controller,
        fixture.attempt.command().mission_id()
    ));
}

/// Mismatched runtime status or corrupted evidence on retained natural device failures fail closed.
#[test]
fn retained_natural_device_failure_confirmation_rejects_mismatched_or_tampered_records() {
    for (phase, terminal_state, command_id, safe_state, assurance) in [
        (None, Some("FAILED"), None, true, "device-observation"),
        (
            Some(wire::ExecutionPhase::Cancelled),
            Some("FAILED"),
            None,
            true,
            "device-observation",
        ),
        (
            Some(wire::ExecutionPhase::Failed),
            Some("COMPLETED"),
            None,
            true,
            "device-observation",
        ),
        (
            Some(wire::ExecutionPhase::Failed),
            None,
            None,
            true,
            "device-observation",
        ),
        (
            Some(wire::ExecutionPhase::Failed),
            Some("FAILED"),
            Some("cancel-synthesized"),
            true,
            "device-observation",
        ),
        (
            Some(wire::ExecutionPhase::Failed),
            Some("FAILED"),
            None,
            false,
            "device-observation",
        ),
        (
            Some(wire::ExecutionPhase::Failed),
            Some("FAILED"),
            None,
            true,
            "software-process",
        ),
    ] {
        let invalid = sealed_natural_device_failure_fixture(
            phase,
            terminal_state,
            command_id,
            safe_state,
            assurance,
        );
        assert!(
            safety_stop::validate_restored(&invalid.controller).is_err(),
            "expected failure for phase={phase:?} terminal={terminal_state:?} cmd={command_id:?} safe={safe_state} assurance={assurance}"
        );
        assert!(!safety_stop::attempt_confirmed(
            &invalid.controller,
            invalid.attempt.execution_id()
        ));
    }

    let mut base = sealed_natural_device_failure_fixture(
        Some(wire::ExecutionPhase::Failed),
        Some("FAILED"),
        None,
        true,
        "device-observation",
    );
    let execution_id = base.attempt.execution_id().to_owned();
    let original = serde_json::to_value(&base.controller.safety_stops).unwrap();
    for fault in [
        "source",
        "accepted_at",
        "receipt_digest",
        "safe_at",
        "stopped_at",
        "session_id",
        "last_evidence_digest",
        "execution_generation",
        "missing_proof",
        "window",
    ] {
        let mut corrupt = original.clone();
        let entry = corrupt[&execution_id].as_object_mut().unwrap();
        match fault {
            "source" => {
                entry["record"]["last_evidence_source"] =
                    serde_json::json!("terminal-cancel-and-independent-safe-state");
            }
            "accepted_at" => {
                entry.insert("accepted_at".into(), serde_json::json!(8));
            }
            "receipt_digest" => {
                entry.insert(
                    "receipt_digest".into(),
                    serde_json::json!(format!("sha256:{}", "a".repeat(64))),
                );
            }
            "safe_at" => {
                entry.insert("safe_at".into(), serde_json::json!(10));
            }
            "stopped_at" => {
                entry.insert("stopped_at".into(), serde_json::json!(8));
            }
            "session_id" => {
                entry.insert("session_id".into(), serde_json::json!("other-session"));
            }
            "last_evidence_digest" => {
                entry["record"]["last_evidence_digest"] =
                    serde_json::json!(format!("sha256:{}", "b".repeat(64)));
            }
            "execution_generation" => {
                entry["record"]["identity"]["execution_generation"] = serde_json::json!(2);
            }
            "missing_proof" => {
                entry.insert("safe_proof".into(), serde_json::Value::Null);
            }
            "window" => {
                entry["record"]["requested_at"] = serde_json::json!(10);
            }
            _ => unreachable!(),
        }
        base.controller.safety_stops = serde_json::from_value(corrupt).unwrap();
        assert!(
            safety_stop::validate_restored(&base.controller).is_err(),
            "expected validate_restored failure for fault={fault}"
        );
    }
}

/// Natural device execution failure plus independent device safe-state closes without a fake Cancelled.
#[test]
fn natural_device_failure_closes_without_cancel_receipt() {
    let mut fixture =
        fixture_with_schema(domain::SAFE_STATE_OBSERVATION_SCHEMA, "device-observation");
    fixture.fact(2, wire::ExecutionPhase::Failed, 5);
    admit(&mut fixture);
    let command = fixture.attempt.command();
    let generation = fixture
        .controller
        .bridge
        .current_attempt_generation(command.group_id(), command.task_ref(), command.role_id())
        .unwrap();
    let value = serde_json::json!({
        "execution_id": fixture.attempt.execution_id(),
        "execution_generation": generation,
        "command_id": null,
        "safe_state": true,
        "assurance": "device-observation",
        "terminal_state": "FAILED"
    });
    observe(
        &mut fixture,
        "s1",
        9,
        serde_json::json!({"observations": [value]}),
        Some(900_000),
    );
    safety_stop::tick(&mut fixture.controller, domain::TimestampMs::new(10)).unwrap();
    assert_eq!(phase(&fixture), "stop_confirmed");
    let checkpoint = serde_json::to_value(&fixture.controller.safety_stops).unwrap();
    let stopped = &checkpoint[fixture.attempt.execution_id()];
    assert_eq!(
        stopped["record"]["last_evidence_source"],
        domain::NATURAL_DEVICE_FAILURE_SOURCE
    );
    assert!(stopped["receipt_digest"].is_null());
    assert!(safety_stop::attempt_confirmed(
        &fixture.controller,
        fixture.attempt.execution_id()
    ));
    assert!(!safety_stop::blocks_release(
        &fixture.controller,
        fixture.attempt.command().mission_id()
    ));
    assert_eq!(
        fixture
            .controller
            .bridge
            .execution_status(fixture.attempt.execution_id()),
        Some(orchestration::RemoteExecutionStatus::Failed)
    );
    assert!(!safety_stop::validate_restored(&fixture.controller).unwrap());
}

/// Device safe-state after an earlier cancel receipt preserves natural Failed and confirms stop.
#[test]
fn device_failure_after_cancel_receipt_preserves_original_failed_result() {
    let mut fixture =
        fixture_with_schema(domain::SAFE_STATE_OBSERVATION_SCHEMA, "device-observation");
    admit(&mut fixture);
    receipt(&mut fixture);
    fixture.fact(2, wire::ExecutionPhase::Failed, 8);
    let command = fixture.attempt.command();
    let generation = fixture
        .controller
        .bridge
        .current_attempt_generation(command.group_id(), command.task_ref(), command.role_id())
        .unwrap();
    let value = serde_json::json!({
        "execution_id": fixture.attempt.execution_id(),
        "execution_generation": generation,
        "command_id": null,
        "safe_state": true,
        "assurance": "device-observation",
        "terminal_state": "FAILED"
    });
    observe(
        &mut fixture,
        "s1",
        9,
        serde_json::json!({"observations": [value]}),
        Some(900_000),
    );
    safety_stop::tick(&mut fixture.controller, domain::TimestampMs::new(10)).unwrap();
    assert_eq!(phase(&fixture), "stop_confirmed");
    assert!(safety_stop::attempt_confirmed(
        &fixture.controller,
        fixture.attempt.execution_id()
    ));
    assert!(!safety_stop::validate_restored(&fixture.controller).unwrap());
    let mut checkpoint = serde_json::to_value(&fixture.controller.safety_stops).unwrap();
    let stopped = &mut checkpoint[fixture.attempt.execution_id()];
    assert_eq!(stopped["accepted_at"], 7);
    assert!(stopped["receipt_digest"].is_string());
    assert_eq!(
        fixture
            .controller
            .bridge
            .execution_status(fixture.attempt.execution_id()),
        Some(orchestration::RemoteExecutionStatus::Failed)
    );
    stopped["record"]["last_evidence_source"] =
        serde_json::json!(domain::NATURAL_DEVICE_FAILURE_SOURCE);
    fixture.controller.safety_stops = serde_json::from_value(checkpoint).unwrap();
    assert!(safety_stop::validate_restored(&fixture.controller).is_err());
}

/// Device failure path refuses Running/Cancelled states, wrong assurance, and checkpoint tampering.
#[test]
fn natural_device_failure_fails_closed_for_nonfailed_or_tampered_evidence() {
    for case in [
        "running",
        "cancelled",
        "wrong-assurance",
        "unsafe",
        "before-failure",
    ] {
        let mut fixture =
            fixture_with_schema(domain::SAFE_STATE_OBSERVATION_SCHEMA, "device-observation");
        if case == "cancelled" {
            fixture.fact(2, wire::ExecutionPhase::Cancelled, 5);
        } else if !matches!(case, "running" | "before-failure") {
            fixture.fact(2, wire::ExecutionPhase::Failed, 5);
        }
        admit(&mut fixture);
        let command = fixture.attempt.command();
        let generation = fixture
            .controller
            .bridge
            .current_attempt_generation(command.group_id(), command.task_ref(), command.role_id())
            .unwrap();
        let value = serde_json::json!({
            "execution_id": fixture.attempt.execution_id(),
            "execution_generation": generation,
            "command_id": null,
            "safe_state": case != "unsafe",
            "assurance": if case == "wrong-assurance" { "software-process" } else { "device-observation" },
            "terminal_state": "FAILED"
        });
        observe(
            &mut fixture,
            "s1",
            9,
            serde_json::json!({"observations": [value]}),
            Some(900_000),
        );
        if case == "before-failure" {
            fixture.fact(2, wire::ExecutionPhase::Failed, 10);
        }
        safety_stop::tick(&mut fixture.controller, domain::TimestampMs::new(10)).unwrap();
        assert_ne!(phase(&fixture), "stop_confirmed", "{case}");
    }

    let mut restored =
        fixture_with_schema(domain::SAFE_STATE_OBSERVATION_SCHEMA, "device-observation");
    restored.fact(2, wire::ExecutionPhase::Failed, 5);
    admit(&mut restored);
    let execution_id = restored.attempt.execution_id().to_owned();
    let command = restored.attempt.command();
    let generation = restored
        .controller
        .bridge
        .current_attempt_generation(command.group_id(), command.task_ref(), command.role_id())
        .unwrap();
    let payload = serde_json::json!({"observations": [{
        "execution_id": execution_id,
        "execution_generation": generation,
        "command_id": null,
        "safe_state": true,
        "assurance": "device-observation",
        "terminal_state": "FAILED"
    }]});
    observe(&mut restored, "s1", 9, payload, Some(900_000));
    safety_stop::tick(&mut restored.controller, domain::TimestampMs::new(10)).unwrap();
    let original = serde_json::to_value(&restored.controller.safety_stops).unwrap();
    let mut corrupt = original.clone();
    corrupt[restored.attempt.execution_id()]["safe_proof"]["observation"]["terminal_state"] =
        serde_json::json!("COMPLETED");
    restored.controller.safety_stops = serde_json::from_value(corrupt).unwrap();
    assert!(safety_stop::validate_restored(&restored.controller).is_err());
    restored.controller.safety_stops = serde_json::from_value(original).unwrap();
    assert!(!safety_stop::validate_restored(&restored.controller).unwrap());
}
