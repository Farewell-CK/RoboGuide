//! Real protocol batch acceptance, independent rejection, commit failures and deterministic traces.

use super::*;
use integration::grpc::v0_4::{
    self as wire, node_message::Message as NodePayload, server_message::Message as ServerPayload,
};
use std::sync::atomic::{AtomicU64, Ordering};
use tokio::sync::mpsc;
use tokio_stream::wrappers::{TcpListenerStream, UnboundedReceiverStream};

mod actor_takeover;
mod reconnect_replay;
mod registration_rejection;
#[cfg(target_os = "linux")]
mod steady_bench;
mod writer_bench;

/// One shared Controller receive clock, advanced explicitly by the deterministic fixture.
#[derive(Default)]
struct TestClock(AtomicU64);

impl Clock for TestClock {
    /// Returns only the fixture's local clock; peer clocks never participate.
    fn now(&self) -> domain::TimestampMs {
        domain::TimestampMs::new(self.0.load(Ordering::Relaxed))
    }
}

/// One original formal session with its actual commands and acceptance responses.
struct Peer {
    /// Input to the real gRPC reader.
    sender: mpsc::UnboundedSender<wire::NodeMessage>,
    /// Output from the real transport, never synthesized by a test callback.
    incoming: tonic::Streaming<wire::ServerMessage>,
    /// Negotiated session identity.
    session: String,
    /// Negotiated lease identity.
    lease: String,
}

/// Owns only this test's peers, Controller, writer gate and SQLite file.
struct Fixture {
    /// Scoped database directory, retained until all readers stop.
    directory: tempfile::TempDir,
    /// Actual application state.
    controller: Arc<Mutex<ControllerState>>,
    /// Actual event/checkpoint transaction store.
    events: state::SqliteEventLog,
    /// Existing writer serialization.
    gate: Arc<crate::application::ApplicationWriter>,
    /// Formal exact-session router.
    router: integration::GrpcNodeRouter,
    /// Shared ingress and decision clock.
    clock: Arc<TestClock>,
    /// Validated application inputs, with original receive metadata/completions.
    receiver: mpsc::UnboundedReceiver<integration::GrpcNodeEventDelivery>,
    /// Independently negotiated physical-owner proxies; no work executes.
    peers: Vec<Peer>,
    /// Loopback listener address for additional independent sessions.
    address: std::net::SocketAddr,
    /// Test-owned server stopped on every exit.
    server: tokio::task::JoinHandle<Result<(), tonic::transport::Error>>,
}

impl Drop for Fixture {
    /// Stops the fixture's listener without touching any shared process.
    fn drop(&mut self) {
        self.server.abort();
    }
}

/// Declares exact node-local resource IDs through the current Node contract.
fn registration(index: usize) -> wire::NodeRegistration {
    wire::NodeRegistration {
        node_id: format!("worker-{index}"),
        node_contract_version: wire::NODE_CONTRACT_VERSION.into(),
        local_systems: vec![wire::LocalSystemDescriptor {
            id: "worker-runtime".into(),
            runtime: Some(wire::LocalRuntime {
                name: "fixture".into(),
                version: "1".into(),
            }),
            metadata: Default::default(),
        }],
        capability_profiles: vec![wire::CapabilityProfile {
            contract: "compute.work@v1".into(),
            kind: "compute".into(),
            local_system_id: "worker-runtime".into(),
            ready: true,
            attributes: Default::default(),
        }],
        operation_support: vec![wire::OperationSupport {
            operation: Some(wire::OperationRef {
                namespace: "compute".into(),
                name: "work".into(),
                version: "v1".into(),
            }),
            local_system_id: "worker-runtime".into(),
        }],
        resources: vec![wire::Resource {
            allocation_mode: String::new(),
            resource_class: String::new(),
            id: format!("cpu-{index}"),
            kind: "compute".into(),
            capacity: 1,
            local_system_id: "worker-runtime".into(),
            metadata: Default::default(),
        }],
        ..Default::default()
    }
}

impl Fixture {
    /// Negotiates two pending/accepted routes using the same production fact driver under test.
    async fn new() -> Self {
        Self::with_registration(registration).await
    }

    /// Uses an explicit source declaration while retaining both real transport and Control paths.
    async fn with_registration(registration: fn(usize) -> wire::NodeRegistration) -> Self {
        Self::with_peers(2, registration).await
    }

    /// Negotiates the requested number of independent sessions before sampling their facts.
    async fn with_peers(count: usize, registration: fn(usize) -> wire::NodeRegistration) -> Self {
        Self::with_store(count, registration, |path| {
            state::SqliteEventLog::open(path).unwrap()
        })
        .await
    }

    /// Selects the actual SQLite deployment format before connecting any fixture peers.
    async fn with_store(
        count: usize,
        registration: fn(usize) -> wire::NodeRegistration,
        open: impl FnOnce(&std::path::Path) -> state::SqliteEventLog,
    ) -> Self {
        let directory = tempfile::tempdir().unwrap();
        let events = open(&directory.path().join("events.sqlite3"));
        let clock = Arc::new(TestClock(AtomicU64::new(1)));
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap();
        let (sender, receiver) = mpsc::unbounded_channel();
        let (service, router) = integration::GrpcIntegrationService::new_with_observer(
            sender,
            NodeProtocolPolicy::default(),
            clock.clone(),
            ports::DiagnosticHandle::default(),
        );
        let server = tokio::spawn(async move {
            tonic::transport::Server::builder()
                .add_service(
                    wire::robo_guide_node_protocol_server::RoboGuideNodeProtocolServer::new(
                        service,
                    ),
                )
                .serve_with_incoming(TcpListenerStream::new(listener))
                .await
        });
        let controller = Arc::new(Mutex::new(ControllerState {
            published_deployments: Default::default(),
            federation: Default::default(),
            bridge: IntegrationRuntimeBridge::new(
                control::ControlPlane::new(),
                state::InMemorySharedNodeState::new(),
                events.clone(),
                router.clone(),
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
        let mut fixture = Self {
            directory,
            controller,
            events,
            gate: Arc::new(crate::application::ApplicationWriter::default()),
            router,
            clock,
            receiver,
            peers: Vec::new(),
            address,
            server,
        };
        fixture.enroll(count, registration).await;
        fixture
    }

    /// Registers real sessions after creating or restoring the test Controller.
    async fn enroll(&mut self, count: usize, registration: fn(usize) -> wire::NodeRegistration) {
        for index in 0..count {
            let declared = registration(index);
            let (sender, mut incoming) = self.pending(declared).await;
            let delivery = self.next().await;
            assert!(fact_is_barrier(delivery.event()));
            assert!(
                tokio::time::timeout(Duration::ZERO, incoming.message())
                    .await
                    .is_err()
            );
            let (deliveries, barrier) =
                collect_fact_batch(delivery, &mut self.receiver, 8, Duration::from_millis(5)).await;
            assert_eq!(deliveries.len(), 1);
            assert!(barrier.is_none());
            self.run(deliveries).unwrap();
            let Some(ServerPayload::Registered(registered)) =
                incoming.message().await.unwrap().unwrap().message
            else {
                panic!("durable Registered expected")
            };
            self.peers.push(Peer {
                sender,
                incoming,
                session: registered.session_id,
                lease: registered.lease_id,
            });
        }
    }

    /// Opens a real pending registration, leaving acceptance to the fixture writer.
    async fn pending(
        &self,
        declared: wire::NodeRegistration,
    ) -> (
        mpsc::UnboundedSender<wire::NodeMessage>,
        tonic::Streaming<wire::ServerMessage>,
    ) {
        let address = self.address;
        let mut client =
            wire::robo_guide_node_protocol_client::RoboGuideNodeProtocolClient::connect(format!(
                "http://{address}"
            ))
            .await
            .unwrap();
        let (sender, receiver) = mpsc::unbounded_channel();
        sender
            .send(wire::NodeMessage {
                message: Some(NodePayload::Hello(wire::Hello {
                    node_id: declared.node_id.clone(),
                    protocol_versions: vec![wire::PROTOCOL_VERSION.into()],
                    node_contract_versions: vec![declared.node_contract_version.clone()],
                })),
            })
            .unwrap();
        let mut incoming = client
            .node_session(UnboundedReceiverStream::new(receiver))
            .await
            .unwrap()
            .into_inner();
        assert!(matches!(
            incoming.message().await.unwrap().unwrap().message,
            Some(ServerPayload::Welcome(_))
        ));
        sender
            .send(wire::NodeMessage {
                message: Some(NodePayload::Register(wire::Register {
                    registration: Some(declared),
                })),
            })
            .unwrap();
        (sender, incoming)
    }

    /// Waits only for one already transmitted fact, with a bounded test timeout.
    async fn next(&mut self) -> integration::GrpcNodeEventDelivery {
        tokio::time::timeout(Duration::from_secs(2), self.receiver.recv())
            .await
            .unwrap()
            .unwrap()
    }

    /// Runs the actual extracted production driver; it owns every completion channel.
    fn run(
        &self,
        deliveries: Vec<integration::GrpcNodeEventDelivery>,
    ) -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
        NodeFactDriver {
            controller: &self.controller,
            events: &self.events,
            write_gate: &self.gate,
            router: &self.router,
            clock: self.clock.as_ref(),
            diagnostics: &ports::DiagnosticHandle::default(),
        }
        .run(deliveries)
    }

    /// Queues a heartbeat through its negotiated original peer and retains its ingress metadata.
    async fn heartbeat(
        &mut self,
        index: usize,
        sequence: u64,
        now: u64,
    ) -> integration::GrpcNodeEventDelivery {
        self.heartbeat_with_health(index, sequence, now, "online")
            .await
    }

    /// Sends an explicit health transition through the real transport for mixed-batch tests.
    async fn heartbeat_with_health(
        &mut self,
        index: usize,
        sequence: u64,
        now: u64,
        health: &str,
    ) -> integration::GrpcNodeEventDelivery {
        self.clock.0.store(now, Ordering::Relaxed);
        let peer = &self.peers[index];
        peer.sender
            .send(wire::NodeMessage {
                message: Some(NodePayload::Heartbeat(wire::Heartbeat {
                    session_id: peer.session.clone(),
                    lease_id: peer.lease.clone(),
                    sequence,
                    status: Some(wire::NodeStatus {
                        health: health.into(),
                        detail: String::new(),
                    }),
                })),
            })
            .unwrap();
        self.next().await
    }

    /// Checks actual durable sequence acknowledgements, preserving any preceding command evidence.
    async fn ack(&mut self, index: usize, sequence: u64) {
        loop {
            let message =
                tokio::time::timeout(Duration::from_secs(2), self.peers[index].incoming.message())
                    .await
                    .unwrap()
                    .unwrap()
                    .unwrap();
            match message.message {
                Some(ServerPayload::Ack(ack)) => {
                    assert_eq!(ack.sequence, sequence);
                    return;
                }
                Some(ServerPayload::Execute(_)) => {}
                other => panic!("unexpected protocol output {other:?}"),
            }
        }
    }

    /// Normalizes only transport-generated nonce identities before comparing exact authority traces.
    fn normalized(&self, text: &str) -> String {
        let mut output = text.to_string();
        for (index, peer) in self.peers.iter().enumerate() {
            output = output.replace(&peer.session, &format!("session-{index}"));
            output = output.replace(&peer.lease, &format!("lease-{index}"));
        }
        output
    }

    /// Accepts two real resource-bearing Missions without dispatching or bypassing Control.
    fn submit(&self, deadline: Option<u64>) {
        let mut live = self.controller.lock().unwrap();
        self.events.begin_batch().unwrap();
        for (name, deadline) in [("mission-a", deadline), ("mission-b", None)] {
            let ControllerState {
                orchestrator,
                bridge,
                ..
            } = &mut *live;
            orchestrator
                .submit(
                    super::runtime_contract::plan(name, deadline),
                    domain::ExecutionGroupId::new(format!("group-{name}")).unwrap(),
                    bridge.control_mut(),
                    domain::TimestampMs::new(1),
                    &domain::CorrelationId::new("batch-plans").unwrap(),
                    &mut self.events.clone(),
                )
                .unwrap();
        }
        self.events
            .save_checkpoint(
                SERVER_CHECKPOINT_SCHEMA,
                &server_checkpoint_json(&live).unwrap(),
            )
            .unwrap();
        self.events.commit_batch().unwrap();
    }

    /// Sends only an original-owner lifecycle observation; this helper never executes work.
    async fn execution(
        &mut self,
        index: usize,
        execution_id: &str,
        sequence: u64,
        phase: wire::ExecutionPhase,
        now: u64,
    ) -> integration::GrpcNodeEventDelivery {
        self.clock.0.store(now, Ordering::Relaxed);
        let peer = &self.peers[index];
        peer.sender
            .send(wire::NodeMessage {
                message: Some(NodePayload::ExecutionSnapshot(wire::ExecutionSnapshot {
                    session_id: peer.session.clone(),
                    execution_id: execution_id.into(),
                    last_sequence: sequence,
                    phase: phase as i32,
                    reason: "batch owner fact".into(),
                })),
            })
            .unwrap();
        self.next().await
    }

    /// Activates normal Match/Commit/Bind and admits actual owner Started facts before outcomes.
    async fn start(&mut self) -> Vec<runtime::ExecutionAttemptSnapshot> {
        let first = self.heartbeat(0, 1, 3).await;
        let second = self.heartbeat(1, 1, 3).await;
        self.run(vec![first, second]).unwrap();
        self.ack(0, 1).await;
        self.ack(1, 1).await;
        let attempts = self.controller.lock().unwrap().bridge.attempt_history();
        assert_eq!(attempts.len(), 2);
        let first = self
            .execution(
                0,
                attempts[0].execution_id(),
                1,
                wire::ExecutionPhase::Started,
                4,
            )
            .await;
        let second = self
            .execution(
                1,
                attempts[1].execution_id(),
                1,
                wire::ExecutionPhase::Started,
                4,
            )
            .await;
        self.run(vec![first, second]).unwrap();
        self.ack(0, 1).await;
        self.ack(1, 1).await;
        attempts
    }
}

/// Declares source-owned no-effects support only on the first synthetic peer.
fn no_effects_registration(index: usize) -> wire::NodeRegistration {
    let mut value = registration(index);
    if index == 0 {
        value.node_contract_version = wire::SAFETY_NODE_CONTRACT_VERSION.into();
        value.local_systems[0].metadata.insert(
            domain::EXECUTION_SAFETY_METADATA_KEY.into(),
            serde_json::json!({
                "schema":"roboguide.execution-safety/v0.2", "operations":[{
                    "operation":{"namespace":"compute","name":"work","version":"v1"},
                    "safe_state_export_id":"task-effects", "max_evidence_age_ms":10,
                    "stop_deadline_ms":100, "min_confidence_millionths":null,
                    "assurance":"no-effects"
                }]
            })
            .to_string(),
        );
        value.state_exports.push(wire::StateExportDescriptor {
            export_id: "task-effects".into(),
            local_system_id: "worker-runtime".into(),
            object_class: wire::StateObjectClass::Node as i32,
            object_type: "task-effects".into(),
            object_id: value.node_id.clone(),
            semantic: wire::StateSemantic::Observed as i32,
            payload_schema: domain::TASK_EFFECT_OBSERVATION_SCHEMA.into(),
            valid_for_ms: 10,
        });
    }
    value
}

/// A late original cancellation cannot roll back an unrelated peer's completion or disable writes.
#[tokio::test]
async fn late_no_effects_terminal_preserves_other_peer_fact_in_same_batch() {
    let mut fixture = Fixture::with_registration(no_effects_registration).await;
    fixture.submit(None);
    let attempts = fixture.start().await;
    let first = attempts[0].command();
    let first_id = attempts[0].execution_id();
    let session = fixture.peers[0].session.clone();
    let correlation = domain::CorrelationId::new("late-task-cancel-batch").unwrap();
    fixture.events.begin_batch().unwrap();
    {
        let mut live = fixture.controller.lock().unwrap();
        application::safety_stop::admit(
            &mut live,
            first.group_id(),
            first.task_ref(),
            first.role_id(),
            domain::TimestampMs::new(6),
            Some(100),
        )
        .unwrap();
        application::safety_stop::receipt(
            &mut live,
            first.node_id(),
            &session,
            &wire::CommandReceipt {
                session_id: session.clone(),
                command_id: format!("cancel-{first_id}"),
                execution_id: first_id.into(),
                kind: wire::CommandKind::CommandCancel as i32,
                sequence: 2,
                status: wire::CommandReceiptStatus::CommandPersisted as i32,
                reason: String::new(),
            },
            domain::TimestampMs::new(7),
            domain::TimestampMs::new(7),
        )
        .unwrap();
        let ControllerState {
            bridge,
            orchestrator,
            ..
        } = &mut *live;
        orchestrator
            .request_cancel(
                first.mission_id(),
                bridge.control_mut(),
                domain::TimestampMs::new(8),
                &correlation,
                &mut fixture.events.clone(),
            )
            .unwrap();
        live.bridge.consume(
            integration::GrpcNodeEvent::NodeMessage {
                node_id: first.node_id().to_string(), session_id: session.clone(),
                message: wire::NodeMessage {
                    message: Some(NodePayload::StateObservationBatch(wire::StateObservationBatch {
                        session_id: session.clone(), sequence: 1,
                        observations: vec![wire::StateObservation {
                            export_id: "task-effects".into(),
                            json_value: serde_json::to_vec(&serde_json::json!({"observations":[{
                                "execution_id":first_id, "execution_generation":1,
                                "command_id":format!("cancel-{first_id}"), "terminal_state":"CANCELLED",
                                "safe_state":true, "assurance":"no-effects", "task_effects":{
                                    "native_session_id":"first-native-session", "native_task_id":"first-native-task",
                                    "disposition":"no-effects", "evidence_digest":format!("sha256:{}","a".repeat(64))
                                }
                            }]})).unwrap(),
                            has_source_observed_at: false, source_observed_at_ms: 0,
                            has_confidence: false, confidence_millionths: 0,
                        }],
                    })),
                },
            }, domain::TimestampMs::new(105), &correlation,
        ).unwrap();
        fixture
            .events
            .save_checkpoint(
                SERVER_CHECKPOINT_SCHEMA,
                &server_checkpoint_json(&live).unwrap(),
            )
            .unwrap();
    }
    fixture.events.commit_batch().unwrap();
    fixture.events = fixture
        .events
        .clone()
        .with_write_failure_fence("late-cancel-fact-batch")
        .unwrap();
    let late = fixture
        .execution(0, first_id, 2, wire::ExecutionPhase::Cancelled, 106)
        .await;
    let unrelated = fixture
        .execution(
            1,
            attempts[1].execution_id(),
            2,
            wire::ExecutionPhase::Completed,
            106,
        )
        .await;
    fixture.clock.0.store(107, Ordering::Relaxed);
    fixture
        .run(vec![late, unrelated])
        .expect("normal late ingress cannot abort another peer's fact");
    loop {
        let message =
            tokio::time::timeout(Duration::from_secs(2), fixture.peers[0].incoming.message())
                .await
                .unwrap()
                .unwrap()
                .unwrap();
        match message.message {
            Some(ServerPayload::Cancel(cancel)) => assert_eq!(cancel.execution_id, first_id),
            Some(ServerPayload::Ack(ack)) => {
                assert_eq!(ack.sequence, 2);
                break;
            }
            other => panic!("unexpected original peer response {other:?}"),
        }
    }
    fixture.ack(1, 2).await;
    assert!(fixture.events.write_status().unwrap().write_enabled);
    let live = fixture.controller.lock().unwrap();
    assert_eq!(
        live.bridge.terminal_received_at(first_id),
        Some(domain::TimestampMs::new(106))
    );
    assert_eq!(
        live.orchestrator
            .execution(first.mission_id())
            .unwrap()
            .lifecycle(),
        orchestration::MissionExecutionLifecycle::Cancelling
    );
    assert_eq!(
        live.orchestrator
            .execution(attempts[1].command().mission_id())
            .unwrap()
            .lifecycle(),
        orchestration::MissionExecutionLifecycle::Completed
    );
    assert_eq!(
        live.bridge
            .control()
            .allocation_snapshot(domain::TimestampMs::new(107))
            .unwrap()
            .allocations()
            .len(),
        1
    );
    let purpose = serde_json::to_value(&live.safety_stops).unwrap()[first_id].clone();
    assert_eq!(purpose["record"]["phase"], "manual_escalation");
    assert_eq!(purpose["record"]["deadline"], 106);
    assert!(purpose.get("settlement").is_none());
}

/// 1/N keep exact event/checkpoint authority for the same ordered inputs and original receive times.
#[tokio::test(flavor = "multi_thread", worker_threads = 1)]
async fn single_and_multi_fact_batches_have_equivalent_durable_traces() {
    let mut one = Fixture::new().await;
    let mut many = Fixture::new().await;
    for sequence in 1..=3 {
        for (index, fixture) in [&mut one, &mut many].into_iter().enumerate() {
            let first = fixture.heartbeat(0, sequence, 2 + sequence).await;
            let second = fixture.heartbeat(1, sequence, 2 + sequence).await;
            for peer in &mut fixture.peers {
                assert!(
                    tokio::time::timeout(Duration::ZERO, peer.incoming.message())
                        .await
                        .is_err(),
                    "queued facts cannot Ack before Commit"
                );
            }
            if index == 0 {
                fixture.run(vec![first]).unwrap();
                fixture.run(vec![second]).unwrap();
            } else {
                fixture.run(vec![first, second]).unwrap();
            }
            fixture.ack(0, sequence).await;
            fixture.ack(1, sequence).await;
        }
    }
    assert_eq!(
        one.normalized(
            &one.events
                .load_checkpoint()
                .unwrap()
                .unwrap()
                .checkpoint_json
        ),
        many.normalized(
            &many
                .events
                .load_checkpoint()
                .unwrap()
                .unwrap()
                .checkpoint_json
        )
    );
    let trace = |fixture: &Fixture| {
        fixture
            .events
            .events()
            .unwrap()
            .into_iter()
            .map(|event| {
                (
                    event.sequence,
                    event.timestamp_ms,
                    event.payload_schema,
                    fixture.normalized(&event.payload_json),
                )
            })
            .collect::<Vec<_>>()
    };
    assert_eq!(trace(&one), trace(&many));
}

/// The HTTP view follows real queued transitions before its unchanged-health clock catches up.
#[tokio::test]
async fn inventory_recovers_health_freshness_after_fifo_transitions() {
    let mut fixture = Fixture::new().await;
    for seq in 1..=2 {
        let first = fixture.heartbeat(0, seq, seq * 1000).await;
        fixture.run(vec![first]).unwrap();
        fixture.ack(0, seq).await;
    }
    let before = fixture.events.decoded_events().unwrap().len();
    let mut queue = std::collections::VecDeque::new();
    for seq in 3..=8 {
        let health = if seq == 4 { "offline" } else { "online" };
        queue.push_back(
            fixture
                .heartbeat_with_health(0, seq, seq * 1000, health)
                .await,
        );
    }
    fixture.clock.0.store(8500, Ordering::Relaxed);
    for (seq, health, received) in [
        (3, "Online", 3000),
        (4, "Offline", 4000),
        (5, "Online", 5000),
        (6, "Online", 8000),
        (7, "Online", 8000),
        (8, "Online", 8000),
    ] {
        assert!(
            tokio::time::timeout(Duration::ZERO, fixture.peers[0].incoming.message())
                .await
                .is_err()
        );
        fixture.run(vec![queue.pop_front().unwrap()]).unwrap();
        fixture.ack(0, seq).await;
        let (status, view) = super::admission::request(
            &fixture.controller,
            &fixture.events,
            "GET",
            "/v1/inventory",
            b"",
        )
        .await;
        assert!(status.contains("200"), "{status}");
        let worker = view["nodes"]
            .as_array()
            .unwrap()
            .iter()
            .find(|node| node["node_id"] == "worker-0")
            .unwrap();
        assert_eq!(worker["liveness"], "Reachable");
        assert_eq!(worker["liveness_observed_at_ms"], 8000);
        assert_eq!(worker["reported_health"], health);
        assert_eq!(worker["source_observed_at_ms"], received);
        assert_eq!(worker["received_at_ms"], received);
    }
    let offline = fixture.heartbeat_with_health(0, 9, 9000, "offline").await;
    fixture.run(vec![offline]).unwrap();
    fixture.ack(0, 9).await;
    let events = fixture.events.decoded_events().unwrap();
    let transitions: Vec<_> = events[before..].iter()
        .filter(|event| matches!(event.payload(), domain::EventPayload::NodeHeartbeatAccepted { node_id, lease_id }
            if node_id.as_str() == "worker-0" && lease_id.as_str() == fixture.peers[0].lease))
        .map(|event| event.timestamp().as_millis()).collect();
    assert_eq!(transitions, [4000, 5000, 9000]);
}

/// A late peer's expired lease can reject a heartbeat after another peer succeeded in the same batch.
#[tokio::test]
async fn rejected_heartbeat_preserves_the_accepted_prefix() {
    let mut fixture = Fixture::new().await;
    for seq in 1..4 {
        let fresh = fixture.heartbeat(0, seq, seq * 5000).await;
        fixture.run(vec![fresh]).unwrap();
        fixture.ack(0, seq).await;
    }
    let before = fixture.events.load_checkpoint().unwrap();
    let fresh = fixture.heartbeat(0, 4, 20_000).await;
    let expired = fixture.heartbeat(1, 1, 20_000).await;
    fixture.run(vec![fresh, expired]).unwrap();
    fixture.ack(0, 4).await;
    let error = tokio::time::timeout(Duration::from_secs(2), fixture.peers[1].incoming.message())
        .await
        .unwrap()
        .unwrap_err();
    assert_eq!(error.code(), tonic::Code::FailedPrecondition);
    assert_eq!(fixture.events.load_checkpoint().unwrap(), before);
    let live = fixture.controller.lock().unwrap();
    let state = live.bridge.state();
    let accepted = state
        .node(&domain::NodeId::new("worker-0").unwrap())
        .unwrap();
    assert_eq!(accepted.reported_status_received_at().as_millis(), 20_000);
    let rejected = state
        .node(&domain::NodeId::new("worker-1").unwrap())
        .unwrap();
    assert_eq!(
        rejected.reported_status().health(),
        domain::NodeHealth::Offline
    );
    assert!(rejected.reported_status_received_at().as_millis() < 5000);
}

/// Idle heartbeats advance live clocks without writing events, checkpoints or Node fact receipts.
#[tokio::test]
async fn idle_heartbeats_advance_live_time_without_writing_sql() {
    let mut fixture = Fixture::new().await;
    let before_transition = fixture.events.latest_sequence().unwrap();
    let first = fixture.heartbeat(0, 1, 3).await;
    fixture.run(vec![first]).unwrap();
    fixture.ack(0, 1).await;
    let before = fixture.events.load_checkpoint().unwrap().unwrap();
    assert!(
        before.event_sequence > before_transition,
        "Offline to Online is durable"
    );
    let sql = rusqlite::Connection::open(fixture.directory.path().join("events.sqlite3")).unwrap();
    let version = || {
        sql.query_row("PRAGMA data_version", [], |row| row.get::<_, i64>(0))
            .unwrap()
    };
    let before_version = version();
    for sequence in 2..=5 {
        let next = fixture.heartbeat(0, sequence, 2 + sequence).await;
        fixture.run(vec![next]).unwrap();
        fixture.ack(0, sequence).await;
    }
    assert_eq!(
        fixture.events.latest_sequence().unwrap(),
        before.event_sequence
    );
    assert_eq!(fixture.events.load_checkpoint().unwrap().unwrap(), before);
    assert_eq!(
        version(),
        before_version,
        "unchanged heartbeat transactions perform no SQL writes"
    );
    let live = fixture.controller.lock().unwrap();
    let node = live
        .bridge
        .state()
        .nodes()
        .into_iter()
        .find(|node| node.reported_status().health() == domain::NodeHealth::Online)
        .unwrap();
    assert_eq!(node.liveness().observed_at().as_millis(), 7);
    assert_eq!(node.reported_status_received_at().as_millis(), 7);
}

/// Duplicate configured telemetry updates the live source time without a SQLite write.
#[tokio::test]
async fn unchanged_telemetry_advances_live_projection_without_writing_sql() {
    /// Adds a diagnostic channel to each original test peer.
    fn with_diagnostics(index: usize) -> wire::NodeRegistration {
        let mut node = registration(index);
        node.state_exports.push(wire::StateExportDescriptor {
            export_id: "diagnostic".into(),
            local_system_id: "worker-runtime".into(),
            object_class: wire::StateObjectClass::Node as i32,
            object_type: "diagnostic".into(),
            object_id: node.node_id.clone(),
            semantic: wire::StateSemantic::Reported as i32,
            payload_schema: "example.diagnostic/v1".into(),
            valid_for_ms: 1000,
        });
        node
    }
    let mut fixture = Fixture::with_registration(with_diagnostics).await;
    fixture
        .controller
        .lock()
        .unwrap()
        .bridge
        .set_telemetry_persistence(
            orchestration::TelemetryPersistencePolicy::from_json(
                br#"{"schemas":{"example.diagnostic/v1":["observed_at_ns"]}}"#,
            )
            .unwrap(),
        );
    let sql = rusqlite::Connection::open(fixture.directory.path().join("events.sqlite3")).unwrap();
    let version = || {
        sql.query_row("PRAGMA data_version", [], |row| row.get::<_, i64>(0))
            .unwrap()
    };
    let mut prior = None;
    for (sequence, value) in [(1_u64, 0), (2, 0), (3, 1)] {
        let at = 2 + sequence;
        fixture.clock.0.store(at, Ordering::Relaxed);
        let peer = &fixture.peers[0];
        peer.sender
            .send(wire::NodeMessage {
                message: Some(NodePayload::StateObservationBatch(
                    wire::StateObservationBatch {
                        session_id: peer.session.clone(),
                        sequence,
                        observations: vec![wire::StateObservation {
                            export_id: "diagnostic".into(),
                            json_value: serde_json::to_vec(&serde_json::json!({
                                "reading":value, "observed_at_ns":at
                            }))
                            .unwrap(),
                            has_source_observed_at: true,
                            source_observed_at_ms: at,
                            ..Default::default()
                        }],
                    },
                )),
            })
            .unwrap();
        let delivery = fixture.next().await;
        fixture.run(vec![delivery]).unwrap();
        fixture.ack(0, sequence).await;
        let current = (version(), fixture.events.latest_sequence().unwrap());
        if let Some(previous) = prior {
            if sequence == 2 {
                assert_eq!(current, previous);
            } else {
                assert!(current.0 > previous.0 && current.1 > previous.1);
            }
        }
        prior = Some(current);
        assert_eq!(
            fixture
                .controller
                .lock()
                .unwrap()
                .bridge
                .state_records()
                .records()[0]
                .source_observed_at(),
            Some(domain::TimestampMs::new(at))
        );
    }
}

/// Failed checkpoint writes leave both original input completions unavailable and live state unchanged.
#[tokio::test]
async fn checkpoint_failure_rolls_back_all_inputs_without_ack() {
    let mut fixture = Fixture::new().await;
    fixture.events = fixture
        .events
        .clone()
        .with_write_failure_fence("checkpoint-test")
        .unwrap();
    fixture.submit(None);
    let before = fixture.events.load_checkpoint().unwrap().unwrap();
    let trace = fixture.events.events().unwrap();
    let sql = rusqlite::Connection::open(fixture.directory.path().join("events.sqlite3")).unwrap();
    sql.execute_batch("CREATE TRIGGER reject_checkpoint BEFORE INSERT ON controller_checkpoint BEGIN SELECT RAISE(ABORT, 'batch checkpoint failure'); END").unwrap();
    let first = fixture.heartbeat(0, 1, 3).await;
    let second = fixture.heartbeat(1, 1, 3).await;
    assert!(fixture.run(vec![first, second]).is_err());
    assert!(!fixture.events.write_status().unwrap().write_enabled);
    assert!(fixture.events.require_writes_enabled().is_err());
    assert_eq!(fixture.events.load_checkpoint().unwrap().unwrap(), before);
    assert_eq!(fixture.events.events().unwrap(), trace);
    assert_eq!(
        server_checkpoint_json(&fixture.controller.lock().unwrap()).unwrap(),
        before.checkpoint_json
    );
    assert!(
        fixture
            .controller
            .lock()
            .unwrap()
            .bridge
            .attempt_history()
            .is_empty(),
        "uncommitted Execute candidates cannot become live or be delivered"
    );
    for peer in &mut fixture.peers {
        let error = tokio::time::timeout(Duration::from_secs(2), peer.incoming.message())
            .await
            .unwrap()
            .unwrap_err();
        assert_eq!(error.code(), tonic::Code::Unavailable);
    }
}

/// An ownership rejection rolls back only its input and fences that exact route before outbox flush.
#[tokio::test]
async fn rejected_owner_fact_does_not_discard_another_sessions_accepted_fact() {
    let mut fixture = Fixture::new().await;
    fixture.submit(None);
    let attempts = fixture.start().await;
    let first = fixture
        .execution(
            1,
            attempts[0].execution_id(),
            2,
            wire::ExecutionPhase::Completed,
            5,
        )
        .await;
    let second = fixture.heartbeat_with_health(0, 2, 5, "degraded").await;
    // Retain the old array encoder as an independent check on the journal identity.
    let old_inputs = [first.event(), second.event()]
        .map(|event| serde_json::json!({"event":event,"received_at_ms":5}));
    let digest = format!(
        "sha256:{:x}",
        <sha2::Sha256 as sha2::Digest>::digest(serde_json::to_vec(&old_inputs).unwrap())
    );
    let before = fixture.events.latest_sequence().unwrap();
    fixture.run(vec![first, second]).unwrap();
    assert_eq!(
        fixture
            .events
            .control_command_journal()
            .unwrap()
            .last()
            .unwrap()
            .input_digest,
        digest
    );
    fixture.ack(0, 2).await;
    let error = tokio::time::timeout(Duration::from_secs(2), fixture.peers[1].incoming.message())
        .await
        .unwrap()
        .unwrap_err();
    assert_eq!(error.code(), tonic::Code::FailedPrecondition);
    assert!(fixture.events.latest_sequence().unwrap() > before);
    assert_eq!(
        fixture
            .controller
            .lock()
            .unwrap()
            .bridge
            .execution_status(attempts[0].execution_id()),
        Some(orchestration::RemoteExecutionStatus::Running)
    );
    assert!(
        !fixture
            .router
            .session_is_current("worker-1", &fixture.peers[1].session)
            .unwrap()
    );
    assert!(
        fixture
            .router
            .session_is_current("worker-0", &fixture.peers[0].session)
            .unwrap()
    );
}

/// A late second record must not leak the tentative replacement of the first one.
#[tokio::test]
async fn rejected_state_candidate_preserves_payload_and_other_peer_commit() {
    check_rejected_state_candidate(true).await;
}

/// A singleton's rejected private batch must never publish its partially updated State.
#[tokio::test]
async fn rejected_single_periodic_input_preserves_checkpoint_and_live_state() {
    check_rejected_state_candidate(false).await;
}

/// Rejects the second observation after a tentative change to the first, alone or in a mixed batch.
async fn check_rejected_state_candidate(with_sibling: bool) {
    /// Returns two distinct declared exports to exercise rejection after a valid record.
    fn two_exports(index: usize) -> wire::NodeRegistration {
        let mut node = registration(index);
        for name in ["first", "last"] {
            node.state_exports.push(wire::StateExportDescriptor {
                export_id: name.into(),
                local_system_id: "worker-runtime".into(),
                object_class: wire::StateObjectClass::Node as i32,
                object_type: "fixture".into(),
                object_id: node.node_id.clone(),
                semantic: wire::StateSemantic::Observed as i32,
                payload_schema: "test.reading/v1".into(),
                valid_for_ms: 1000,
            });
        }
        node
    }
    let mut fixture = Fixture::with_registration(two_exports).await;
    // At receive time 7, replacing "first" is valid but "last" (last updated at 8) is stale.
    for (seq, at, names) in [
        (1, 4, &["first"][..]),
        (2, 8, &["last"][..]),
        (3, 7, &["first", "last"][..]),
    ] {
        fixture.clock.0.store(at, Ordering::Relaxed);
        let peer = &fixture.peers[0];
        peer.sender
            .send(wire::NodeMessage {
                message: Some(NodePayload::StateObservationBatch(
                    wire::StateObservationBatch {
                        session_id: peer.session.clone(),
                        sequence: seq,
                        observations: names
                            .iter()
                            .map(|name| wire::StateObservation {
                                export_id: (*name).into(),
                                json_value: serde_json::to_vec(&seq).unwrap(),
                                ..Default::default()
                            })
                            .collect(),
                    },
                )),
            })
            .unwrap();
        let delivery = fixture.next().await;
        if seq < 3 {
            fixture.run(vec![delivery]).unwrap();
            fixture.ack(0, seq).await;
        } else {
            let previous = fixture
                .controller
                .lock()
                .unwrap()
                .bridge
                .state_records()
                .records();
            if with_sibling {
                let other = fixture.heartbeat_with_health(1, 1, 9, "degraded").await;
                fixture.run(vec![delivery, other]).unwrap();
                fixture.ack(1, 1).await;
            } else {
                let checkpoint = fixture.events.load_checkpoint().unwrap();
                fixture.run(vec![delivery]).unwrap();
                assert_eq!(fixture.events.load_checkpoint().unwrap(), checkpoint);
            }
            assert!(
                !fixture
                    .router
                    .session_is_current("worker-0", &fixture.peers[0].session)
                    .unwrap()
            );
            let live = fixture.controller.lock().unwrap();
            assert_eq!(live.bridge.state_records().records(), previous);
            let saved: ServerCheckpoint = serde_json::from_str(
                &fixture
                    .events
                    .load_checkpoint()
                    .unwrap()
                    .unwrap()
                    .checkpoint_json,
            )
            .unwrap();
            let inner: serde_json::Value = serde_json::from_str(&saved.integration_json).unwrap();
            assert_eq!(
                inner["state_records"],
                serde_json::to_value(previous).unwrap()
            );
            assert_eq!(
                fixture
                    .events
                    .decoded_events()
                    .unwrap()
                    .iter()
                    .filter(|row| matches!(
                        row.payload(),
                        domain::EventPayload::StateRecordObserved { .. }
                    ))
                    .count(),
                2
            );
        }
    }
}

/// The borrowed writer retains the owned wrapper's byte order, nulls and escaped nested strings.
#[tokio::test]
async fn borrowed_checkpoint_matches_owned_wrapper_and_rejects_wrong_inner_schema() {
    let fixture = Fixture::new().await;
    fixture.submit(None);
    let mut live = fixture.controller.lock().unwrap();
    live.verifier_source_digest = Some("source-with-\"escaped\"-quotes".into());
    live.verifier_seen
        .insert(("mission-a".into(), "task-a".into(), "receipt-a".into()));
    assert!(
        live.bridge
            .checkpoint_json_for_schema("wrong-generation")
            .is_err()
    );
    let owned = ServerCheckpoint {
        schema: SERVER_CHECKPOINT_SCHEMA.into(),
        integration_json: live.bridge.checkpoint_json().unwrap(),
        orchestration_json: live.orchestrator.checkpoint_json().unwrap(),
        published_deployments: live.published_deployments.clone(),
        hazards: Some(live.hazards.clone()),
        federation: live.federation.clone(),
        runtime_revisions: live.runtime_revisions.clone(),
        replication_profile: live
            .bridge
            .event_sink()
            .replication_profile()
            .map(str::to_owned),
        mission_admissions: (*live.mission_admissions).clone(),
        memory_preparation: live.memory_preparation.clone(),
        memory_use: live.memory_use.clone(),
        memory_handoffs: live.memory_handoffs.clone(),
        memory_imports: live.memory_imports.clone(),
        safety_stops: live.safety_stops.clone(),
        verifier_seen: live.verifier_seen.clone(),
        verifier_source_digest: live.verifier_source_digest.clone(),
    };
    assert_eq!(
        server_checkpoint_json(&live).unwrap(),
        serde_json::to_string(&owned).unwrap()
    );
}

/// A batch containing only rejected facts still fences every offending session after rollback.
#[tokio::test]
async fn all_rejected_facts_fence_every_session_without_commit() {
    let mut fixture = Fixture::new().await;
    fixture.submit(None);
    let attempts = fixture.start().await;
    let first = fixture
        .execution(
            1,
            attempts[0].execution_id(),
            2,
            wire::ExecutionPhase::Completed,
            5,
        )
        .await;
    let second = fixture
        .execution(
            0,
            attempts[1].execution_id(),
            2,
            wire::ExecutionPhase::Completed,
            5,
        )
        .await;
    let before = fixture.events.latest_sequence().unwrap();
    fixture.run(vec![first, second]).unwrap();
    assert_eq!(fixture.events.latest_sequence().unwrap(), before);
    assert!(
        !fixture
            .router
            .session_is_current("worker-0", &fixture.peers[0].session)
            .unwrap()
    );
    assert!(
        !fixture
            .router
            .session_is_current("worker-1", &fixture.peers[1].session)
            .unwrap()
    );
}

/// Real runtime violation holds A inside the nested Mission/input savepoints while B finishes.
#[tokio::test]
async fn deadline_isolation_nests_with_input_savepoints_without_losing_raw_facts() {
    let mut fixture = Fixture::new().await;
    fixture.submit(Some(8));
    let attempts = fixture.start().await;
    let first = fixture
        .execution(
            0,
            attempts[0].execution_id(),
            2,
            wire::ExecutionPhase::Completed,
            10,
        )
        .await;
    let second = fixture
        .execution(
            1,
            attempts[1].execution_id(),
            2,
            wire::ExecutionPhase::Completed,
            11,
        )
        .await;
    fixture.clock.0.store(12, Ordering::Relaxed);
    fixture.run(vec![first, second]).unwrap();
    fixture.ack(0, 2).await;
    fixture.ack(1, 2).await;
    let live = fixture.controller.lock().unwrap();
    assert!(
        live.orchestrator
            .execution(&domain::MissionId::new("mission-a").unwrap())
            .unwrap()
            .isolation()
            .is_some()
    );
    assert_eq!(
        live.orchestrator
            .execution(&domain::MissionId::new("mission-b").unwrap())
            .unwrap()
            .lifecycle(),
        orchestration::MissionExecutionLifecycle::Completed
    );
    assert_eq!(
        live.bridge.execution_status(attempts[0].execution_id()),
        Some(orchestration::RemoteExecutionStatus::Completed)
    );
    assert_eq!(
        live.bridge
            .control()
            .allocation_snapshot(domain::TimestampMs::new(12))
            .unwrap()
            .allocations()
            .len(),
        1
    );
}

/// A bounded collector admits a second original session without changing its receive metadata.
#[tokio::test]
async fn bounded_window_collects_real_sessions_before_durable_acceptance() {
    let mut fixture = Fixture::new().await;
    let first = fixture.heartbeat(0, 1, 3).await;
    let peer = &fixture.peers[1];
    peer.sender
        .send(wire::NodeMessage {
            message: Some(NodePayload::Heartbeat(wire::Heartbeat {
                session_id: peer.session.clone(),
                lease_id: peer.lease.clone(),
                sequence: 1,
                status: Some(wire::NodeStatus {
                    health: "online".into(),
                    detail: String::new(),
                }),
            })),
        })
        .unwrap();
    let (deliveries, barrier) =
        collect_fact_batch(first, &mut fixture.receiver, 8, Duration::from_millis(5)).await;
    assert_eq!(deliveries.len(), 2);
    assert!(barrier.is_none());
    fixture.run(deliveries).unwrap();
    fixture.ack(0, 1).await;
    fixture.ack(1, 1).await;
}

/// A registration update remains the next independent transaction when it follows ordinary input.
#[tokio::test]
async fn collector_preserves_registration_update_barrier_order() {
    let mut fixture = Fixture::new().await;
    let first = fixture.heartbeat(0, 1, 3).await;
    let peer = &fixture.peers[1];
    peer.sender
        .send(wire::NodeMessage {
            message: Some(NodePayload::RegistrationUpdate(wire::RegistrationUpdate {
                session_id: peer.session.clone(),
                sequence: 1,
                registration: Some(registration(1)),
            })),
        })
        .unwrap();
    let (deliveries, barrier) =
        collect_fact_batch(first, &mut fixture.receiver, 8, Duration::from_millis(5)).await;
    assert_eq!(deliveries.len(), 1);
    let barrier = barrier.expect("update retained for the next transaction");
    assert!(fact_is_barrier(barrier.event()));
    fixture.run(deliveries).unwrap();
    fixture.ack(0, 1).await;
    assert!(
        tokio::time::timeout(Duration::ZERO, fixture.peers[1].incoming.message())
            .await
            .is_err(),
        "the prior batch must not acknowledge the registration barrier"
    );
    fixture.run(vec![barrier]).unwrap();
    fixture.ack(1, 1).await;
}

/// A superseded pending registration loses only its own candidate and completion.
#[tokio::test]
async fn superseded_registration_preserves_current_lease_and_other_node_writes() {
    let mut fixture = Fixture::new().await;
    fixture.events = fixture
        .events
        .clone()
        .with_write_failure_fence("registration-test")
        .unwrap();
    let (_old_sender, mut old_peer) = fixture.pending(registration(2)).await;
    let old = fixture.next().await;
    let (new_sender, mut new_peer) = fixture.pending(registration(2)).await;
    let current = fixture.next().await;
    let trace = fixture.events.events().unwrap();
    let checkpoint = fixture.events.load_checkpoint().unwrap();
    fixture.run(vec![old]).unwrap();
    assert_eq!(fixture.events.events().unwrap(), trace);
    assert_eq!(fixture.events.load_checkpoint().unwrap(), checkpoint);
    let rejected = tokio::time::timeout(Duration::from_secs(2), old_peer.message())
        .await
        .unwrap()
        .unwrap_err();
    assert_eq!(rejected.code(), tonic::Code::Aborted);
    assert_eq!(rejected.message(), "session superseded by reconnect");
    assert!(fixture.events.write_status().unwrap().write_enabled);
    let GrpcNodeEvent::Registered {
        session_id,
        lease_id,
        ..
    } = current.event()
    else {
        panic!("registration expected")
    };
    let expected = (session_id.clone(), lease_id.clone());
    fixture.run(vec![current]).unwrap();
    let Some(ServerPayload::Registered(registered)) =
        new_peer.message().await.unwrap().unwrap().message
    else {
        panic!("current registration must succeed")
    };
    assert_eq!(
        (&registered.session_id, &registered.lease_id),
        (&expected.0, &expected.1)
    );
    fixture.peers.push(Peer {
        sender: new_sender,
        incoming: new_peer,
        session: registered.session_id,
        lease: registered.lease_id,
    });
    for index in [2, 1] {
        let heartbeat = fixture.heartbeat(index, 1, 3).await;
        fixture.run(vec![heartbeat]).unwrap();
        fixture.ack(index, 1).await;
    }
    assert!(fixture.events.write_status().unwrap().write_enabled);
}

/// A queued old-session health transition cannot overwrite a replacement's live heartbeat.
#[tokio::test]
async fn audit_queued_heartbeat_is_fenced_after_session_replacement() {
    let mut f = Fixture::new().await;
    let first = f.heartbeat(0, 1, 3).await;
    f.run(vec![first]).unwrap();
    let stale = f.heartbeat_with_health(0, 2, 4, "offline").await;
    f.router
        .fence_current_session("worker-0", &f.peers[0].session)
        .unwrap();
    f.enroll(1, registration).await;
    let current = f.heartbeat(2, 1, 5).await;
    let sibling = f.heartbeat(1, 1, 6).await;
    let cursor = f.events.decoded_events().unwrap().len();
    f.run(vec![current, stale, sibling]).unwrap();
    f.ack(2, 1).await;
    f.ack(1, 1).await;
    while let Ok(Some(message)) =
        tokio::time::timeout(Duration::from_secs(1), f.peers[0].incoming.message())
            .await
            .unwrap()
    {
        assert!(!matches!(message.message,Some(ServerPayload::Ack(ack)) if ack.sequence==2));
    }
    let appended = f.events.decoded_events().unwrap();
    let accepted: Vec<_> = appended[cursor..]
        .iter()
        .filter_map(|event| match event.payload() {
            domain::EventPayload::NodeHeartbeatAccepted { node_id, lease_id } => {
                Some((node_id.as_str(), lease_id.as_str()))
            }
            _ => None,
        })
        .collect();
    assert_eq!(
        accepted,
        [
            ("worker-0", f.peers[2].lease.as_str()),
            ("worker-1", f.peers[1].lease.as_str())
        ]
    );
    let live = f.controller.lock().unwrap();
    let nodes = live.bridge.state().nodes();
    let node = nodes
        .iter()
        .find(|n| n.node_id().as_str() == "worker-0")
        .unwrap();
    assert_eq!(node.reported_status().health(), domain::NodeHealth::Online);
    assert_eq!(node.liveness().observed_at().as_millis(), 5);
    assert_eq!(node.reported_status_received_at().as_millis(), 5);
    assert_eq!(
        live.bridge.current_node_session(node.node_id()),
        Some(f.peers[2].session.as_str())
    );
}
