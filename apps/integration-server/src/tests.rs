use super::*;

/// Builds an actual historical inner fixture without post-v20 Memory membership authority.
fn remove_legacy_membership_fixture(checkpoint: &mut serde_json::Value) {
    if let Some(groups) = checkpoint["control"]["groups"].as_array_mut() {
        for group in groups {
            group.as_object_mut().unwrap().remove("membership_version");
        }
    }
}

/// Removes only new membership metadata while testing independent historical wrapper fences.
fn historical_membership_wrapper_fixture(saved: &mut ServerCheckpoint) {
    let mut inner: serde_json::Value = serde_json::from_str(&saved.integration_json).unwrap();
    remove_legacy_membership_fixture(&mut inner);
    if inner["schema"] == INTEGRATION_CHECKPOINT_SCHEMA {
        inner["schema"] = "roboguide.controller-checkpoint/v20".into();
    }
    saved.integration_json = inner.to_string();
}

mod admission;
mod attestation;
mod dispatch_policy;
mod event_snapshot;
mod fact_batch;
mod group_recovery;
mod memory_import;
mod mission_isolation;
mod runtime_contract;
pub(crate) mod runtime_replay;
pub(crate) mod safety_stop;
mod scheduling_disposition;
mod semantic_verifier;
pub(crate) mod stop_recovery;
mod task_settlement;
mod worker_isolation;

/// A rejected execution cancellation closes its transaction and leaves the writer usable.
#[tokio::test]
async fn unknown_execution_cancel_rolls_back_transaction() {
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    let directory = tempfile::tempdir().expect("temporary directory exists");
    let event_log = state::SqliteEventLog::open(directory.path().join("events.sqlite3"))
        .expect("event log opens");
    let controller = Arc::new(Mutex::new(ControllerState {
        published_deployments: Default::default(),
        federation: Default::default(),
        bridge: IntegrationRuntimeBridge::new(
            control::ControlPlane::new(),
            state::InMemorySharedNodeState::new(),
            event_log.clone(),
            integration::GrpcNodeRouter::default(),
        ),
        orchestrator: MissionOrchestrator::new(),
        mission_admissions: Default::default(),
        memory_imports: BTreeMap::new(),
        memory_preparation: Default::default(),
        memory_use: Default::default(),
        memory_handoffs: BTreeMap::new(),
        runtime_revisions: Default::default(),
        hazards: application::hazards::HazardState::default(),
        safety_stops: BTreeMap::new(),
        verifier_seen: BTreeSet::new(),
        verifier_artifact_store: None,
        verifier_source_digest: None,
    }));
    let gate = Arc::new(crate::application::ApplicationWriter::default());
    let clock = runtime::SystemMonotonicClock::new();
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0")
        .await
        .expect("listener binds");
    let address = listener.local_addr().expect("listener has address");
    let server = async {
        let (mut stream, _) = listener.accept().await.expect("request connects");
        handle_http_connection(
            &mut stream,
            &controller,
            &event_log,
            &gate,
            &clock,
            None,
            None,
        )
        .await
        .expect("rejection is a valid HTTP response");
    };
    let client = async {
        let mut stream = tokio::net::TcpStream::connect(address)
            .await
            .expect("client connects");
        stream
                .write_all(b"POST /v1/executions/missing/cancel HTTP/1.1\r\nHost: localhost\r\nContent-Length: 0\r\n\r\n")
                .await
                .expect("request writes");
        let mut response = String::new();
        stream
            .read_to_string(&mut response)
            .await
            .expect("response reads");
        assert!(response.starts_with("HTTP/1.1 404 Not Found"));
        assert!(response.contains("execution_not_found"));
    };
    tokio::time::timeout(Duration::from_secs(5), async {
        tokio::join!(server, client)
    })
    .await
    .expect("HTTP rejection completes");
    event_log
        .begin_batch()
        .expect("rejected cancellation left no open transaction");
    event_log
        .rollback_batch()
        .expect("subsequent transaction rolls back");
    assert!(
        event_log
            .load_checkpoint()
            .expect("checkpoint reads")
            .is_none()
    );
}

/// HTTP admission refuses a verifier Task before creating a Group when no source exists.
#[tokio::test]
async fn verifier_plan_without_deployment_source_is_not_submitted() {
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    let directory = tempfile::tempdir().expect("temporary directory exists");
    let event_log = state::SqliteEventLog::open(directory.path().join("events.sqlite3"))
        .expect("event log opens");
    let controller = Arc::new(Mutex::new(ControllerState {
        published_deployments: Default::default(),
        federation: Default::default(),
        bridge: IntegrationRuntimeBridge::new(
            control::ControlPlane::new(),
            state::InMemorySharedNodeState::new(),
            event_log.clone(),
            integration::GrpcNodeRouter::default(),
        ),
        orchestrator: MissionOrchestrator::new(),
        mission_admissions: Default::default(),
        memory_imports: BTreeMap::new(),
        memory_preparation: Default::default(),
        memory_use: Default::default(),
        memory_handoffs: BTreeMap::new(),
        runtime_revisions: Default::default(),
        hazards: application::hazards::HazardState::default(),
        safety_stops: BTreeMap::new(),
        verifier_seen: BTreeSet::new(),
        verifier_artifact_store: None,
        verifier_source_digest: None,
    }));
    let mut plan: serde_json::Value = serde_json::from_str(include_str!(
        "../../../scenarios/e1-shared-world-episode-51/mission-plan.json"
    ))
    .expect("canonical plan fixture");
    plan["tasks"][0]["satisfaction"] = serde_json::json!({
        "expected_effect": "joint goal observed", "basis": "verifier-evidence",
        "verifier": {
            "contract": {"namespace": "observation", "name": "verify", "version": "v1"},
            "predicate": "goal-predicate", "max_evidence_age_ms": 5000
        }
    });
    let body = plan.to_string();
    let gate = Arc::new(crate::application::ApplicationWriter::default());
    let clock = runtime::SystemMonotonicClock::new();
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0")
        .await
        .expect("listener binds");
    let address = listener.local_addr().expect("listener has address");
    let server = async {
        let (mut stream, _) = listener.accept().await.expect("request connects");
        handle_http_connection(
            &mut stream,
            &controller,
            &event_log,
            &gate,
            &clock,
            None,
            None,
        )
        .await
        .expect("admission rejection is a valid HTTP response");
    };
    let client = async {
        let mut stream = tokio::net::TcpStream::connect(address)
            .await
            .expect("client connects");
        let request = format!(
            "POST /v1/missions HTTP/1.1\r\nHost: localhost\r\nContent-Length: {}\r\n\r\n{body}",
            body.len()
        );
        stream
            .write_all(request.as_bytes())
            .await
            .expect("request writes");
        let mut response = String::new();
        stream
            .read_to_string(&mut response)
            .await
            .expect("response reads");
        assert!(response.starts_with("HTTP/1.1 422 Unprocessable Entity"));
    };
    tokio::time::timeout(Duration::from_secs(5), async {
        tokio::join!(server, client)
    })
    .await
    .expect("HTTP rejection completes");
    assert_eq!(event_log.latest_sequence().expect("events readable"), 0);
}

/// Builds one eligible node for the recovery-driver fixture.
pub(crate) fn recovery_driver_node(node_id: &str, resource_id: &str) -> domain::NodeRegistration {
    recovery_driver_node_with_support(
        node_id,
        resource_id,
        Some(("execution", "repeat-after-stop")),
    )
}

/// Declares fake deployment implementation support independently from the plan and operation.
fn recovery_driver_node_with_support(
    node_id: &str,
    resource_id: &str,
    support: Option<(&str, &str)>,
) -> domain::NodeRegistration {
    recovery_driver_node_with_operations(node_id, resource_id, support, &["work"])
}

/// Declares the fixture operations independently of the Mission's requested work.
fn recovery_driver_node_with_operations(
    node_id: &str,
    resource_id: &str,
    support: Option<(&str, &str)>,
    names: &[&str],
) -> domain::NodeRegistration {
    let owner = domain::LocalSystemId::new("fixture-runtime").expect("owner");
    let contracts = names
        .iter()
        .map(|name| domain::CapabilityContractRef::new("compute", *name, "v1").expect("contract"))
        .collect::<Vec<_>>();
    let operations = contracts
        .iter()
        .cloned()
        .map(domain::OperationRef::from)
        .collect::<Vec<_>>();
    let resource = domain::Resource::new(
        domain::ResourceId::new(resource_id).expect("resource"),
        domain::ResourceKind::Compute,
        1,
    )
    .expect("resource");
    let metadata = support.map_or_else(BTreeMap::new, |(stop_scope, continuation)| {
        BTreeMap::from([(
            domain::EXECUTION_RECOVERY_METADATA_KEY.to_string(),
            serde_json::json!({
                "schema_version": domain::EXECUTION_RECOVERY_PROFILE_SCHEMA,
                "operations": operations.iter().map(|operation| serde_json::json!({
                    "operation": operation, "stop_scope": stop_scope, "continuation": continuation
                })).collect::<Vec<_>>()
            })
            .to_string(),
        )])
    });
    domain::NodeRegistration::new_with_local_systems(
        domain::NodeId::new(node_id).expect("node valid"),
        vec![domain::LocalSystemDescriptor::new(
            owner.clone(),
            domain::LocalRuntime::new("fixture", "1").expect("runtime"),
            metadata,
        )],
        domain::NodeContractVersion::v0_6(),
        vec![domain::Capability::new(
            domain::CapabilityKind::Compute,
            true,
        )],
        contracts
            .into_iter()
            .map(|contract| (contract, owner.clone()))
            .collect(),
        Vec::new(),
        vec![resource.clone()],
        BTreeMap::from([(resource.id().clone(), owner.clone())]),
    )
    .expect("registration")
    .with_operation_support(
        operations
            .into_iter()
            .map(|operation| domain::OperationSupport::new(operation, owner.clone()))
            .collect(),
    )
    .expect("exact operation ownership")
}

/// Only the local owner of a selected operation may opt its Node into session transport.
#[test]
fn execution_session_transport_is_local_owner_opt_in() {
    use std::collections::BTreeMap;

    let node_id = domain::NodeId::new("session-node").expect("node valid");
    let owner = domain::LocalSystemId::new("motion").expect("system valid");
    let other = domain::LocalSystemId::new("other").expect("system valid");
    let operation = domain::OperationRef::new("mobility", "move", "v1").expect("operation valid");
    let intent =
        domain::ExecutionIntent::new_semantic(operation.clone(), "reach target", BTreeMap::new())
            .expect("intent valid");
    for (owner_advertises, other_advertises, expected) in [
        (false, false, false),
        (false, true, false),
        (true, false, true),
    ] {
        let metadata = |advertises| {
            if advertises {
                BTreeMap::from([(
                    integration::EXECUTION_SESSION_METADATA_KEY.to_string(),
                    integration::EXECUTION_SESSION_METADATA_VALUE.to_string(),
                )])
            } else {
                BTreeMap::new()
            }
        };
        let registration = domain::NodeRegistration::new_with_local_systems(
            node_id.clone(),
            vec![
                domain::LocalSystemDescriptor::new(
                    owner.clone(),
                    domain::LocalRuntime::new("motion", "1").expect("runtime valid"),
                    metadata(owner_advertises),
                ),
                domain::LocalSystemDescriptor::new(
                    other.clone(),
                    domain::LocalRuntime::new("other", "1").expect("runtime valid"),
                    metadata(other_advertises),
                ),
            ],
            domain::NodeContractVersion::v0_6(),
            vec![domain::Capability::new(
                domain::CapabilityKind::Mobility,
                true,
            )],
            BTreeMap::from([(operation.as_legacy_contract().clone(), owner.clone())]),
            Vec::new(),
            Vec::new(),
            BTreeMap::new(),
        )
        .expect("registration valid")
        .with_operation_support(vec![domain::OperationSupport::new(
            operation.clone(),
            owner.clone(),
        )])
        .expect("operation support valid");
        let mut state = state::InMemorySharedNodeState::new();
        ports::SharedNodeStateWriter::record_node(
            &mut state,
            domain::NodeStateSnapshot::new(
                registration,
                domain::NodeStatus::new(domain::NodeHealth::Online, domain::TimestampMs::new(1)),
                domain::TimestampMs::new(1),
                domain::NodeLivenessObservation::new(
                    domain::NodeLiveness::Reachable,
                    domain::TimestampMs::new(1),
                ),
            ),
        )
        .expect("state accepts node");
        assert_eq!(
            node_accepts_execution_session(&state, &node_id, &intent),
            expected
        );
    }
}

/// State query filters are exact and can exclude only records explicitly marked stale.
#[test]
fn state_query_filters_semantics_sources_and_staleness() {
    let fresh = state_view_record(
        "world",
        "hazard",
        "crossing-a",
        "observed",
        "node:cane-a/safety",
        "hazards",
        serde_json::json!({"present": false}),
        Some(false),
    );
    let stale = state_view_record(
        "world",
        "hazard",
        "crossing-a",
        "reported",
        "node:dog-a/navigation",
        "hazards",
        serde_json::json!({"present": true}),
        Some(true),
    );
    let query =
        parse_query("object_class=world&object_type=hazard&semantic=observed&include_stale=false");

    assert!(state_record_matches(&fresh, &query));
    assert!(!state_record_matches(&stale, &query));
    assert!(!state_record_matches(
        &stale,
        &parse_query("include_stale=false")
    ));
    assert!(state_record_matches(
        &stale,
        &parse_query("include_stale=true")
    ));
}

/// The Controller State facade retains the fixture consumed by Mission Grounding.
#[test]
fn state_query_matches_mission_grounding_contract_fixture() {
    let fixture: serde_json::Value = serde_json::from_str(include_str!(
        "../../../contracts/mission/grounding-context-v0.1/fixtures/controller-state-query.json"
    ))
    .expect("shared State query fixture is JSON");
    let projected = state_view_record(
        "world",
        "place",
        "front-desk",
        "observed",
        "node:camera-a/local-system:perception",
        "semantic-places",
        serde_json::json!({
            "payload_schema": "roboguide.semantic-place/v0.1",
            "value": {"label": "front desk"},
            "source_observed_at_ms": 9000,
            "received_at_ms": 20,
            "valid_for_ms": 100,
            "confidence_millionths": 900000,
            "source_epoch": "session-a",
            "sequence": 2,
        }),
        Some(false),
    );

    assert_eq!(fixture["schema"], "roboguide.state-query/v0.1");
    assert_eq!(fixture["records"][0], projected);
}

/// Empty inventory still carries a versioned advisory snapshot rather than an error.
#[test]
fn inventory_snapshot_is_versioned_and_empty_before_registration() {
    let value = inventory_json(
        &state::InMemorySharedNodeState::new(),
        domain::TimestampMs::new(42),
    );
    assert_eq!(value["schema_version"], "roboguide.inventory/v0.1");
    assert_eq!(value["observed_at_ms"], 42);
    assert_eq!(value["nodes"], serde_json::json!([]));
}

/// Nonempty inventory preserves observation times and normalizes capability/resource kinds.
#[test]
fn inventory_snapshot_projects_registered_planning_facts() {
    let registration = domain::NodeRegistration::new_with_contracts(
        domain::NodeId::new("dog-a").expect("node id is valid"),
        domain::LocalRuntime::new("local-runtime", "1").expect("runtime is valid"),
        domain::NodeContractVersion::v0_2(),
        vec![domain::Capability::new(
            domain::CapabilityKind::Transport,
            true,
        )],
        vec![
            domain::CapabilityContractRef::new("mobility", "move", "v1")
                .expect("contract is valid"),
        ],
        vec![
            domain::Resource::new(
                domain::ResourceId::new("space-a").expect("resource id is valid"),
                domain::ResourceKind::Space,
                2,
            )
            .expect("resource is valid"),
        ],
    );
    let snapshot = domain::NodeStateSnapshot::new(
        registration,
        domain::NodeStatus::new(domain::NodeHealth::Degraded, domain::TimestampMs::new(7)),
        domain::TimestampMs::new(8),
        domain::NodeLivenessObservation::new(
            domain::NodeLiveness::Reachable,
            domain::TimestampMs::new(9),
        ),
    );
    let mut shared_state = state::InMemorySharedNodeState::new();
    ports::SharedNodeStateWriter::record_node(&mut shared_state, snapshot)
        .expect("snapshot is accepted");

    let value = inventory_json(&shared_state, domain::TimestampMs::new(10));

    assert_eq!(value["nodes"][0]["reported_health"], "Degraded");
    assert_eq!(value["nodes"][0]["source_observed_at_ms"], 7);
    assert_eq!(value["nodes"][0]["received_at_ms"], 8);
    assert_eq!(value["nodes"][0]["liveness_observed_at_ms"], 9);
    assert_eq!(value["nodes"][0]["capabilities"][0]["kind"], "transport");
    assert_eq!(value["nodes"][0]["contracts"][0], "mobility.move@v1");
    assert_eq!(value["nodes"][0]["resources"][0]["kind"], "space");
    assert_eq!(value["nodes"][0]["resources"][0]["capacity"], 2);
}

/// Advisory inventory excludes an exact contract whose latest readiness fact is false.
#[test]
fn inventory_snapshot_excludes_unavailable_exact_contracts() {
    let system_id = domain::LocalSystemId::new("mapping").expect("system id is valid");
    let contract = domain::CapabilityContractRef::new("spatial.map", "localize", "v0")
        .expect("contract is valid");
    let registration = domain::NodeRegistration::new_with_local_systems_and_readiness(
        domain::NodeId::new("dog-b").expect("node id is valid"),
        vec![domain::LocalSystemDescriptor::new(
            system_id.clone(),
            domain::LocalRuntime::new("mapping", "1").expect("runtime is valid"),
            std::collections::BTreeMap::new(),
        )],
        domain::NodeContractVersion::v0_2(),
        vec![domain::Capability::new(
            domain::CapabilityKind::Compute,
            false,
        )],
        std::collections::BTreeMap::from([(contract.clone(), system_id)]),
        std::collections::BTreeMap::from([(contract.clone(), domain::CapabilityKind::Compute)]),
        std::collections::BTreeMap::from([(contract, false)]),
        Vec::new(),
        Vec::new(),
        std::collections::BTreeMap::new(),
    )
    .expect("registration is valid");
    let snapshot = domain::NodeStateSnapshot::new(
        registration,
        domain::NodeStatus::new(domain::NodeHealth::Online, domain::TimestampMs::new(1)),
        domain::TimestampMs::new(2),
        domain::NodeLivenessObservation::new(
            domain::NodeLiveness::Reachable,
            domain::TimestampMs::new(2),
        ),
    );
    let mut shared_state = state::InMemorySharedNodeState::new();
    ports::SharedNodeStateWriter::record_node(&mut shared_state, snapshot)
        .expect("snapshot is accepted");

    let value = inventory_json(&shared_state, domain::TimestampMs::new(3));

    assert_eq!(value["nodes"][0]["reported_health"], "Online");
    assert_eq!(value["nodes"][0]["contracts"], serde_json::json!([]));
}

/// The control HTTP reader reconstructs a Mission request split across arbitrary TCP writes.
#[tokio::test]
async fn control_http_reader_accepts_fragmented_body() {
    use tokio::io::AsyncWriteExt;
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0")
        .await
        .expect("test listener binds");
    let address = listener.local_addr().expect("test listener has address");
    let reader = tokio::spawn(async move {
        let (mut stream, _) = listener.accept().await.expect("test request connects");
        read_control_http_request(&mut stream).await
    });
    let mut client = tokio::net::TcpStream::connect(address)
        .await
        .expect("test client connects");
    let body = br#"{"schema":"roboguide.mission-plan/v0.2"}"#;
    let header = format!(
        "POST /v1/missions HTTP/1.1\r\nHost: localhost\r\nContent-Length: {}\r\n\r\n",
        body.len()
    );
    client
        .write_all(&header.as_bytes()[..19])
        .await
        .expect("first header fragment writes");
    tokio::task::yield_now().await;
    client
        .write_all(&header.as_bytes()[19..])
        .await
        .expect("second header fragment writes");
    client
        .write_all(&body[..7])
        .await
        .expect("first body fragment writes");
    tokio::task::yield_now().await;
    client
        .write_all(&body[7..])
        .await
        .expect("second body fragment writes");

    let request = reader
        .await
        .expect("reader task joins")
        .expect("fragmented request is valid");
    assert_eq!(request.method, "POST");
    assert_eq!(request.target, "/v1/missions");
    assert_eq!(request.body, body);
}

/// The control HTTP reader rejects an EOF before the declared body is complete.
#[tokio::test]
async fn control_http_reader_rejects_truncated_body() {
    use tokio::io::AsyncWriteExt;
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0")
        .await
        .expect("test listener binds");
    let address = listener.local_addr().expect("test listener has address");
    let reader = tokio::spawn(async move {
        let (mut stream, _) = listener.accept().await.expect("test request connects");
        read_control_http_request(&mut stream).await
    });
    let mut client = tokio::net::TcpStream::connect(address)
        .await
        .expect("test client connects");
    client
        .write_all(b"POST /v1/missions HTTP/1.1\r\nHost: localhost\r\nContent-Length: 10\r\n\r\n{}")
        .await
        .expect("truncated request writes");
    client.shutdown().await.expect("client write side closes");

    let error = reader
        .await
        .expect("reader task joins")
        .expect_err("truncated body is rejected");
    assert!(error.contains("ended before Content-Length"));
}

/// The controller database writer lease excludes peers and becomes available after release.
#[test]
fn event_log_writer_lock_is_process_exclusive() {
    let directory = tempfile::tempdir().expect("temporary directory exists");
    let event_path = directory.path().join("controller.sqlite3");
    let open = || {
        state::SqliteEventLog::open_controller_with_checkpoint_policy(
            &event_path,
            state::CheckpointStoragePolicy::Full,
            state::ControllerStorageFormat::Legacy,
        )
    };
    let first = open().expect("first writer acquires");

    assert!(open().is_err());
    drop(first);
    open().expect("released writer lock is reacquired");
}

/// The versioned placement fixture decodes into typed Control constraints.
#[test]
fn actor_placement_file_loads_typed_constraints() {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../scenarios/distributed-spatial-memory-v0.1/actor-placement.json");
    let constraints = load_actor_placement_file(&path).expect("placement fixture loads");
    assert_eq!(constraints.len(), 4);
    assert!(constraints.iter().all(|constraint| {
        matches!(
            (
                constraint.actor_id().as_str(),
                constraint.node_id().as_str()
            ),
            ("robot-dog-a", "dog-a") | ("robot-dog-b", "dog-b")
        )
    }));
}

/// Placement files with an unknown schema fail before the server starts accepting traffic.
#[test]
fn actor_placement_file_rejects_unknown_schema() {
    let directory = tempfile::tempdir().expect("temporary directory exists");
    let path = directory.path().join("placement.json");
    std::fs::write(
        &path,
        r#"{"schema":"roboguide.actor-placement/v9","constraints":[]}"#,
    )
    .expect("placement fixture writes");
    let error = load_actor_placement_file(&path).expect_err("unknown schema is rejected");
    assert!(error.to_string().contains("unsupported schema"));
}

/// Deployment registry loading rejects unversioned extras and ambiguous Node routing.
#[test]
fn physical_entity_registry_loader_fences_ambiguous_or_unknown_declarations() {
    let directory = tempfile::tempdir().expect("temporary directory exists");
    let path = directory.path().join("physical-entities.json");
    let document = serde_json::json!({
        "schema": "roboguide.physical-entity-registry/v0.1",
        "registry_id": "deployment-1",
        "revision": 2,
        "routing_profile": "one-routable-entity-per-node",
        "entities": [{"entity_id": "robot-a", "node_id": "node-a"}]
    });
    std::fs::write(&path, document.to_string()).expect("write registry fixture");
    let registry = load_physical_entity_registry_file(&path).expect("registry loads");
    assert_eq!(registry.revision(), 2);

    let mut extra = document.clone();
    extra["entities"][0]["local_skill"] = serde_json::json!("should-not-be-admitted");
    std::fs::write(&path, extra.to_string()).expect("write invalid fixture");
    assert!(load_physical_entity_registry_file(&path).is_err());

    let mut duplicated_node = document;
    duplicated_node["entities"] = serde_json::json!([
        {"entity_id": "robot-a", "node_id": "node-a"},
        {"entity_id": "robot-b", "node_id": "node-a"}
    ]);
    std::fs::write(&path, duplicated_node.to_string()).expect("write ambiguous fixture");
    assert!(
        load_physical_entity_registry_file(&path)
            .expect_err("current Node routing profile rejects ambiguous entity addressing")
            .to_string()
            .contains("invalid physical entity registry")
    );
}

/// The experiment placement file exactly covers every Actor in all four submitted Missions.
#[test]
fn actor_placement_fixture_has_strict_four_mission_coverage() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../scenarios/distributed-spatial-memory-v0.1");
    let constraints = load_actor_placement_file(&root.join("actor-placement.json"))
        .expect("placement fixture loads");
    let mut control = control::ControlPlane::new();
    for constraint in constraints {
        control
            .set_actor_node_constraint(
                constraint.mission_id().clone(),
                constraint.actor_id().clone(),
                constraint.node_id().clone(),
            )
            .expect("fixture constraints are mutually consistent");
    }
    for file_name in [
        "mission-a-build-publish.json",
        "mission-a-import-verify.json",
        "mission-b-build-publish.json",
        "mission-b-import-verify.json",
    ] {
        let source = std::fs::read_to_string(root.join(file_name))
            .expect("Mission fixture remains readable");
        let plan = decode_mission_plan(&source).expect("Mission fixture remains valid");
        validate_actor_placement_coverage(&control, &plan)
            .expect("placement exactly covers Mission actors");
    }
}

/// Strict placement rejects a misspelled Actor instead of falling back to generic matching.
#[test]
fn actor_placement_strict_coverage_rejects_typo() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../scenarios/distributed-spatial-memory-v0.1");
    let source = std::fs::read_to_string(root.join("mission-a-build-publish.json"))
        .expect("Mission fixture remains readable");
    let plan = decode_mission_plan(&source).expect("Mission fixture remains valid");
    let mut control = control::ControlPlane::new();
    control
        .set_actor_node_constraint(
            plan.goal().mission_id().clone(),
            domain::ActorId::new("robot-dog-typo").expect("typo remains syntactically valid"),
            domain::NodeId::new("dog-a").expect("node id is valid"),
        )
        .expect("syntactic configuration loads before plan validation");

    let error = validate_actor_placement_coverage(&control, &plan)
        .expect_err("unknown and missing Actors must fail closed");
    assert!(error.contains("missing actors [robot-dog-a]"));
    assert!(error.contains("unknown actors [robot-dog-typo]"));
}

/// Expected Actor and scheduling deferrals never stop the process-wide application timer.
#[test]
fn expected_dispatch_deferrals_do_not_fail_server() {
    let error = orchestration::OrchestrationError::Control(
        control::ControlError::ActorBindingRequiresReconciliation {
            mission_id: domain::MissionId::new("mission").expect("mission id is valid"),
            actor_id: domain::ActorId::new("actor").expect("actor id is valid"),
            node_id: domain::NodeId::new("node").expect("node id is valid"),
        },
    );
    assert!(deferred_dispatch(&error));
    assert!(deferred_dispatch(&OrchestrationError::SchedulingDeferred(
        orchestration::SchedulingDeferral::InvalidTimeWindow,
    )));
    assert!(deferred_dispatch(&OrchestrationError::SchedulingDeferred(
        orchestration::SchedulingDeferral::WindowMissed,
    )));
    assert!(!deferred_dispatch(&OrchestrationError::Mission(
        "internal failure mentioning joint scheduling deferred".to_string(),
    )));
    assert!(!deferred_dispatch(&OrchestrationError::InvalidContract(
        "invalid contract mentioning no feasible selection".to_string(),
    )));
}

/// The application driver consumes a restored commitment before considering a new proposal.
#[test]
fn recovery_driver_rebinds_existing_commitment_first() {
    stop_recovery::committed_recovery_resumes();
}

/// Startup rejects a replacement placement policy that does not cover a restored Mission.
#[test]
fn restored_mission_is_revalidated_before_server_start() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../scenarios/distributed-spatial-memory-v0.1");
    let source = std::fs::read_to_string(root.join("mission-a-build-publish.json"))
        .expect("Mission fixture remains readable");
    let plan_value: serde_json::Value =
        serde_json::from_str(&source).expect("Mission fixture remains JSON");
    let orchestrator = MissionOrchestrator::restore_json(
        &serde_json::json!([{
            "plan": plan_value,
            "group_id": "group-restored-map-a",
            "lifecycle": "Accepted"
        }])
        .to_string(),
    )
    .expect("orchestration checkpoint restores");
    let mut control = control::ControlPlane::new();
    let mission_id = orchestrator.mission_ids()[0].clone();
    control
        .set_actor_node_constraint(
            mission_id,
            domain::ActorId::new("robot-dog-typo").expect("typo remains syntactically valid"),
            domain::NodeId::new("dog-a").expect("node identity is valid"),
        )
        .expect("syntactic replacement policy loads");

    let error = validate_restored_actor_placement_coverage(&control, &orchestrator)
        .expect_err("restored Mission coverage must fail closed");
    assert!(error.contains("restored Mission placement is invalid"));
    assert!(error.contains("missing actors [robot-dog-a]"));
}
/// Duration parsing distinguishes absent defaults from malformed or overflowing startup values.
#[test]
fn node_protocol_duration_configuration_is_strict() {
    assert_eq!(parsed_duration("acceptance", None, 30_000).unwrap(), 30_000);
    assert_eq!(
        parsed_duration("acceptance", Some("1234"), 30_000).unwrap(),
        1234
    );
    for value in ["", "-1", "1.5", "18446744073709551616"] {
        assert!(parsed_duration("acceptance", Some(value), 30_000).is_err());
    }
}

/// Artifact HTTP remains loopback-only unless its explicit mTLS profile is configured.
#[test]
fn artifact_listener_security_gate_rejects_remote_without_mtls() {
    let remote: std::net::SocketAddr = "192.0.2.10:8090".parse().unwrap();
    let local: std::net::SocketAddr = "127.0.0.1:8090".parse().unwrap();
    assert!(require_secure_artifact_binding(remote, false).is_err());
    assert!(require_secure_artifact_binding(remote, true).is_ok());
    assert!(require_secure_artifact_binding(local, false).is_ok());
}

/// Controller metrics are bounded, read-only and expose durability high-water values.
#[tokio::test]
async fn controller_metrics_expose_durable_high_water() {
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    let directory = tempfile::tempdir().expect("temporary directory exists");
    let event_log = state::SqliteEventLog::open(directory.path().join("events.sqlite3"))
        .expect("event log opens");
    let controller = Arc::new(Mutex::new(ControllerState {
        published_deployments: Default::default(),
        federation: Default::default(),
        bridge: IntegrationRuntimeBridge::new(
            control::ControlPlane::new(),
            state::InMemorySharedNodeState::new(),
            event_log.clone(),
            integration::GrpcNodeRouter::default(),
        ),
        orchestrator: MissionOrchestrator::new(),
        mission_admissions: Default::default(),
        memory_imports: BTreeMap::new(),
        memory_preparation: Default::default(),
        memory_use: Default::default(),
        memory_handoffs: BTreeMap::new(),
        runtime_revisions: Default::default(),
        hazards: application::hazards::HazardState::default(),
        safety_stops: BTreeMap::new(),
        verifier_seen: BTreeSet::new(),
        verifier_artifact_store: None,
        verifier_source_digest: None,
    }));
    let gate = Arc::new(crate::application::ApplicationWriter::default());
    let clock = runtime::SystemMonotonicClock::new();
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0")
        .await
        .expect("listener binds");
    let address = listener.local_addr().expect("listener has address");
    let server = async {
        let (mut stream, _) = listener.accept().await.expect("request connects");
        handle_http_connection(
            &mut stream,
            &controller,
            &event_log,
            &gate,
            &clock,
            None,
            None,
        )
        .await
        .expect("metrics response succeeds");
    };
    let client = async {
        let mut stream = tokio::net::TcpStream::connect(address)
            .await
            .expect("client connects");
        stream
            .write_all(b"GET /metrics HTTP/1.1\r\nHost: localhost\r\n\r\n")
            .await
            .expect("request writes");
        let mut response = String::new();
        stream
            .read_to_string(&mut response)
            .await
            .expect("response reads");
        assert!(response.starts_with("HTTP/1.1 200 OK"));
        assert!(response.contains("roboguide_event_log_sequence 0"));
        assert!(response.contains("roboguide_control_journal_entries 0"));
    };
    tokio::time::timeout(Duration::from_secs(5), async {
        tokio::join!(server, client)
    })
    .await
    .expect("metrics request completes");
}

#[cfg(target_os = "linux")]
pub(crate) mod terminal_fields;
