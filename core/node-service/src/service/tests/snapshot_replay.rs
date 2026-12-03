//! Live dispatch replay must not manufacture physical ambiguity or execution activation.

use super::*;
use integration::grpc::v0_4::{CanonicalInvocation, ExecutionPhase};

/// A negotiated modern Cancel before Execute emits durable receipt only, never a terminal fact.
#[tokio::test]
async fn modern_cancel_without_execute_cannot_manufacture_a_stopped_execution() {
    let directory = tempfile::tempdir().unwrap();
    let mut config: NodeServiceConfig =
        toml::from_str(include_str!("../../../../../config/node.toml")).unwrap();
    config.schema = crate::CONFIG_SCHEMA_V0_11.into();
    config.state_directory = directory.path().join("state");
    let catalog = crate::CompiledLocalCatalog::compile(config, directory.path()).unwrap();
    let engine = LocalIntegrationEngine::new(
        catalog,
        vec![Arc::new(GatedDriver::new(Arc::new(AtomicBool::new(true)))) as Arc<dyn LocalDriver>],
    )
    .unwrap();
    let service = NodeService::new(engine.clone());
    let (outbound, mut incoming) = mpsc::unbounded_channel();
    service
        .handle_server_message(
            ServerMessage {
                message: Some(ServerPayload::Cancel(integration::grpc::v0_4::Cancel {
                    session_id: "unit-session".into(),
                    execution_id: "unit-never-executed".into(),
                    command_id: "cancel-unit-never-executed".into(),
                    controller_epoch: String::new(),
                })),
            },
            "unit-session",
            &outbound,
            &Arc::new(tokio::sync::Mutex::new(0)),
        )
        .await
        .unwrap();
    assert!(
        matches!(incoming.try_recv().unwrap().message, Some(NodePayload::CommandReceipt(receipt))
        if receipt.status == integration::grpc::v0_4::CommandReceiptStatus::CommandPersisted as i32)
    );
    assert!(incoming.try_recv().is_err());
    assert!(engine.snapshots().unwrap().is_empty());
    // An exact maintenance selection can report this tombstone without changing normal replay.
    let maintenance = NodeService::new(engine.clone())
        .with_unadmitted_cancellation_observation("unit-never-executed".into())
        .unwrap();
    let observations = maintenance.execution_snapshots().unwrap();
    assert_eq!(observations.len(), 1);
    assert_eq!(observations[0].execution_id, "unit-never-executed");
    assert_eq!(observations[0].phase, ExecutionPhase::Cancelled as i32);
    assert_eq!(observations[0].last_sequence, 1);
    assert!(engine.snapshots().unwrap().is_empty());
    let absent = NodeService::new(engine)
        .with_unadmitted_cancellation_observation("not-cancelled".into())
        .unwrap();
    assert!(absent.execution_snapshots().unwrap().is_empty());
}

/// Holds one real engine dispatch before its local handle arrives, without wall-clock races.
struct DispatchGate {
    /// Signals that the authorized local call was entered.
    entered: tokio::sync::Notify,
    /// Allows the test to release the local response exactly once.
    release: tokio::sync::Semaphore,
    /// Counts local invocations to detect accidental duplicate side effects.
    calls: AtomicUsize,
}

impl LocalDriver for DispatchGate {
    /// Implements the fixture's configured transport family.
    fn kind(&self) -> DriverKind {
        DriverKind::Http
    }

    /// Blocks dispatch until released and then reports a real terminal status through polling.
    fn invoke<'a>(&'a self, request: &'a CompiledDriverRequest) -> BoxDriverFuture<'a> {
        Box::pin(async move {
            let CompiledDriverRequest::Http { path, .. } = request else {
                return Err(DriverError::KindMismatch);
            };
            if path == "/dispatch" {
                self.calls.fetch_add(1, Ordering::SeqCst);
                self.entered.notify_one();
                self.release
                    .acquire()
                    .await
                    .expect("gate remains open")
                    .forget();
            }
            GatedDriver::new(Arc::new(AtomicBool::new(true)))
                .invoke(request)
                .await
        })
    }
}

/// Lagged replay and duplicate Execute during live dispatch emit no Unknown or fake activation.
#[tokio::test]
async fn lagged_replay_during_dispatch_preserves_one_local_execution() {
    let directory = tempfile::tempdir().expect("temporary Node directory");
    let gate = Arc::new(DispatchGate {
        entered: tokio::sync::Notify::new(),
        release: tokio::sync::Semaphore::new(0),
        calls: AtomicUsize::new(0),
    });
    let engine = crate::LocalIntegrationEngine::new(
        gated_catalog("http://127.0.0.1:50051".into(), directory.path().into()),
        vec![gate.clone() as Arc<dyn LocalDriver>],
    )
    .expect("engine initializes");
    let node = NodeService::new(engine.clone());
    let mut events = engine.subscribe();
    let invocation = CanonicalInvocation {
        resource_grants_json: String::new(),
        mission_id: "parallel-mission".into(),
        task_id: "task-a".into(),
        group_id: "parallel-group".into(),
        role_id: "worker".into(),
        capability_contract: "mobility.reach_region@v1".into(),
        ..Default::default()
    };
    engine
        .execute("attempt-a".into(), invocation.clone(), vec!["base".into()])
        .expect("one dispatch authorized");
    tokio::time::timeout(std::time::Duration::from_secs(2), gate.entered.notified())
        .await
        .expect("local dispatch enters");
    assert!(engine.snapshots().expect("snapshot reads").is_empty());

    // Force a real receiver overrun deterministically; the same session handler handles Lagged.
    let (sender, mut lagged) = broadcast::channel(1);
    for sequence in 1..=3 {
        sender
            .send(crate::LocalExecutionEvent {
                execution_id: "overrun".into(),
                sequence,
                phase: ExecutionPhase::Started,
                reason: String::new(),
            })
            .expect("receiver exists");
    }
    let event = lagged.recv().await;
    assert!(matches!(event, Err(broadcast::error::RecvError::Lagged(_))));
    let (outbound, mut messages) = mpsc::unbounded_channel();
    let delivery = SessionDelivery::default();
    node.forward_execution_event(event, "session-a", &outbound, &delivery)
        .expect("lag replay succeeds");
    assert!(delivery.next_snapshot().is_none());
    assert!(
        messages.try_recv().is_err(),
        "dispatch is not an execution fact"
    );
    node.handle_server_message(
        ServerMessage {
            message: Some(ServerPayload::Execute(integration::grpc::v0_4::Execute {
                memory_preparation_id: String::new(),
                memory_preparation_digest: String::new(),
                memory_requirements_json: String::new(),
                session_id: "session-a".into(),
                command_id: "dispatch-attempt-a".into(),
                execution_id: "attempt-a".into(),
                invocation: Some(invocation),
                resource_ids: vec!["base".into()],
                execution_session_json: String::new(),
                controller_epoch: String::new(),
                execution_generation: 0,
            })),
        },
        "session-a",
        &outbound,
        &Arc::new(tokio::sync::Mutex::new(0)),
    )
    .await
    .expect("duplicate returns only admission receipt");
    assert!(matches!(messages.try_recv().expect("receipt").message,
        Some(NodePayload::CommandReceipt(receipt))
        if receipt.status == integration::grpc::v0_4::CommandReceiptStatus::CommandPersisted as i32));
    assert!(messages.try_recv().is_err());
    assert_eq!(gate.calls.load(Ordering::SeqCst), 1);

    gate.release.add_permits(1);
    tokio::time::timeout(std::time::Duration::from_secs(2), async {
        loop {
            let event = events.recv().await.expect("local fact arrives");
            assert_ne!(event.phase, ExecutionPhase::Unknown);
            let terminal = event.phase == ExecutionPhase::Completed;
            node.forward_execution_event(Ok(event), "session-a", &outbound, &delivery)
                .expect("real fact forwards");
            if terminal {
                break;
            }
        }
    })
    .await
    .expect("original attempt completes");
    let snapshots = engine.snapshots().expect("terminal snapshot reads");
    assert_eq!(snapshots.len(), 1);
    assert_eq!(snapshots[0].phase, ExecutionPhase::Completed as i32);
    assert_eq!(gate.calls.load(Ordering::SeqCst), 1);
    node.replay_snapshots("reconnected", &delivery).unwrap();
    let snapshot = delivery
        .next_snapshot()
        .expect("terminal recovery snapshot");
    assert_eq!(snapshot.session_id, "reconnected");
    assert_eq!(snapshot.phase, ExecutionPhase::Completed as i32);
}

/// Equal integers in different sequence spaces bind only the FIFO head on this connection.
#[tokio::test]
async fn terminal_acks_follow_wire_order_and_retain_execution_authority() {
    use super::protocol::next_wire;
    use crate::{ExecutionSpec, JournalStatus, PrepareDispatch};
    let dir = tempfile::tempdir().unwrap();
    let engine = LocalIntegrationEngine::new(
        gated_catalog_with_artifacts(
            "http://127.0.0.1:50051".into(),
            dir.path().into(),
            None,
            true,
        ),
        vec![Arc::new(GatedDriver::new(Arc::new(AtomicBool::new(true)))) as Arc<dyn LocalDriver>],
    )
    .unwrap();
    let journal = engine.owned_journal();
    let spec = ExecutionSpec::new(b"{}".to_vec(), "workflow", vec![]).unwrap();
    for (id, status) in [
        ("a", JournalStatus::Failed),
        ("b", JournalStatus::Cancelled),
        ("c", JournalStatus::Running),
    ] {
        journal.prepare_dispatch(id, &spec).unwrap();
        journal.record_status(id, 1, status, "durable").unwrap();
    }
    let delivery = Arc::new(SessionDelivery::default());
    let (priority, rx) = mpsc::unbounded_channel();
    let (wire, mut frames) = mpsc::channel(1);
    wire.try_send(NodeMessage::default()).unwrap();
    let pump = spawn_outbound_pump(
        rx,
        wire,
        Arc::default(),
        Arc::default(),
        Arc::default(),
        Arc::default(),
        delivery.clone(),
    );
    for payload in [
        NodePayload::CommandReceipt(integration::grpc::v0_4::CommandReceipt {
            sequence: 1,
            ..Default::default()
        }),
        NodePayload::ExecutionEvent(ExecutionEvent {
            execution_id: "a".into(),
            sequence: 1,
            phase: ExecutionPhase::Failed as i32,
            ..Default::default()
        }),
    ] {
        priority
            .send(NodeMessage {
                message: Some(payload),
            })
            .unwrap();
    }
    NodeService::new(engine.clone())
        .replay_snapshots("stream", &delivery)
        .unwrap();
    assert!(
        delivery.acknowledge(1, &engine).is_err(),
        "queued frames cannot receive an Ack"
    );
    frames.recv().await.unwrap();
    assert!(matches!(
        next_wire(&mut frames).await,
        NodePayload::CommandReceipt(_)
    ));
    delivery.acknowledge(1, &engine).unwrap();
    assert_eq!(journal.replay_records().unwrap().len(), 3);
    assert!(matches!(
        next_wire(&mut frames).await,
        NodePayload::ExecutionEvent(_)
    ));
    assert!(delivery.acknowledge(2, &engine).is_err());
    assert_eq!(journal.replay_records().unwrap().len(), 3);
    delivery.acknowledge(1, &engine).unwrap();
    assert_eq!(journal.replay_records().unwrap().len(), 2);
    for id in ["a", "b", "c"] {
        assert!(
            matches!(next_wire(&mut frames).await, NodePayload::ExecutionSnapshot(v) if v.execution_id==id)
        );
        delivery.acknowledge(1, &engine).unwrap();
    }
    assert!(
        matches!(journal.replay_records().unwrap().as_slice(), [row] if row.execution_id()=="c")
    );
    assert!(
        matches!(journal.prepare_dispatch("a", &spec).unwrap(), PrepareDispatch::Existing(row) if row.status()==JournalStatus::Failed)
    );
    assert_eq!(
        engine.execution_snapshot("b").unwrap().unwrap().phase,
        ExecutionPhase::Cancelled as i32
    );
    drop(priority);
    pump.await.unwrap();
}
