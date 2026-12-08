//! Long reconnect replay against the production Node, gRPC admission and SQLite writer.

use super::*;
use node_service::{
    BoxDriverFuture, CompiledDriverRequest, DriverEvent, DriverKind, DriverResponse, LocalDriver,
    LocalIntegrationEngine, NodeService,
};

/// Reports a healthy software adapter for the example Node's read-only health observations.
struct Healthy;

impl LocalDriver for Healthy {
    fn kind(&self) -> DriverKind {
        DriverKind::Http
    }

    fn invoke<'a>(&'a self, _request: &'a CompiledDriverRequest) -> BoxDriverFuture<'a> {
        Box::pin(async {
            let (tx, events) = mpsc::channel(1);
            tx.try_send(Ok(DriverEvent {
                sequence: 1,
                terminal: true,
                payload: serde_json::json!({"state":"ONLINE","detail":"test"}),
            }))
            .unwrap();
            Ok(DriverResponse { events })
        })
    }
}

/// Opens a previous-format v15 journal with the original hospital distribution of terminal phases.
fn hospital_node(f: &Fixture) -> LocalIntegrationEngine {
    use node_service::{
        CompiledLocalCatalog, ExecutionJournal, ExecutionSpec, JournalStatus, NodeServiceConfig,
    };
    let source = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../config/node.toml");
    let mut config = NodeServiceConfig::load(&source).unwrap();
    config.server_endpoint = format!("http://{}", f.address);
    config.state_directory = f.directory.path().join("node");
    let catalog = CompiledLocalCatalog::compile(config, f.directory.path()).unwrap();
    std::fs::create_dir_all(catalog.state_directory()).unwrap();
    let path = node_service::journal_path(catalog.state_directory());
    let journal = ExecutionJournal::open(&path).unwrap();
    let spec = ExecutionSpec::new(b"{}".to_vec(), "legacy-workflow", vec![]).unwrap();
    for index in 0..319 {
        let id = format!("original-{index:03}");
        journal.prepare_dispatch(&id, &spec).unwrap();
        let status = match index {
            0..309 => JournalStatus::Completed,
            309..317 => JournalStatus::Cancelled,
            _ => JournalStatus::Failed,
        };
        journal
            .record_status(&id, 1, status, "original observation")
            .unwrap();
    }
    drop(journal);
    let old = rusqlite::Connection::open(&path).unwrap();
    old.execute_batch(
        "DROP INDEX node_execution_replay_pending;
         ALTER TABLE execution_authority_v7 DROP COLUMN controller_acked_sequence",
    )
    .unwrap();
    drop(old);
    LocalIntegrationEngine::new(catalog, vec![Arc::new(Healthy) as Arc<dyn LocalDriver>]).unwrap()
}

/// Runs one real Node connection; the test writer controls when each input can be acknowledged.
fn connect(
    engine: &LocalIntegrationEngine,
) -> tokio::task::JoinHandle<Result<(), node_service::NodeServiceError>> {
    let node = NodeService::new(engine.clone());
    tokio::spawn(async move { node.run_session().await })
}

/// The legacy scan outlasts a full default lease; commits retire every row from the next reconnect.
#[tokio::test]
async fn slow_reconnect_replay_renews_lease_and_next_session_sends_no_terminal_history() {
    let mut f = Fixture::with_peers(0, registration).await;
    let engine = hospital_node(&f);
    assert_eq!(engine.snapshots().unwrap().len(), 319);
    let interrupted = connect(&engine);
    loop {
        let delivery = f.next().await;
        if matches!(delivery.event(), GrpcNodeEvent::NodeMessage { message, .. }
            if matches!(message.message.as_ref(), Some(NodePayload::ExecutionSnapshot(_))))
        {
            delivery
                .into_parts()
                .1
                .reject("disconnect before committing first snapshot");
            break;
        }
        f.run(vec![delivery]).unwrap();
    }
    assert!(interrupted.await.unwrap().is_err());
    assert_eq!(engine.snapshots().unwrap().len(), 319);
    let start = tokio::time::Instant::now();
    let mut max_gap: u64 = 0;
    let mut seen = BTreeSet::new();
    for pass in 0..2 {
        let node = connect(&engine);
        let mut management = 0;
        let mut beats = 0;
        let mut during_replay = 0;
        let mut last_beat = None;
        let mut registered = None;
        loop {
            let delivery = f.next().await;
            let now = u64::try_from(start.elapsed().as_millis()).unwrap() + 1;
            f.clock.0.store(now, Ordering::Relaxed);
            match delivery.event() {
                GrpcNodeEvent::Registered { session_id, .. } => {
                    registered = Some(session_id.clone())
                }
                GrpcNodeEvent::Unavailable { .. } => {}
                GrpcNodeEvent::NodeMessage {
                    message,
                    session_id,
                    ..
                } => {
                    assert_eq!(registered.as_ref(), Some(session_id));
                    match message.message.as_ref().unwrap() {
                        NodePayload::ExecutionSnapshot(snapshot) => {
                            assert_eq!(pass, 0, "acknowledged history replayed again");
                            assert!(beats > 0, "first renewal must precede the replay");
                            assert!(seen.insert(snapshot.execution_id.clone()));
                            tokio::time::sleep(Duration::from_millis(50)).await;
                        }
                        payload => {
                            let sequence = message.acknowledgement_sequence();
                            assert!(sequence > management, "management sequence regressed");
                            management = sequence;
                            if matches!(payload, NodePayload::Heartbeat(_)) {
                                beats += 1;
                                if let Some(prior) = last_beat.replace(now) {
                                    max_gap = max_gap.max(now - prior);
                                }
                                if pass == 0 && (1..319).contains(&seen.len()) {
                                    during_replay += 1;
                                }
                                if (pass == 0 && seen.len() == 319) || (pass == 1 && beats >= 2) {
                                    // Wait for the Node's reader to persist the last earlier Ack.
                                    tokio::time::timeout(Duration::from_secs(3), async {
                                        while !engine.snapshots().unwrap().is_empty() {
                                            tokio::time::sleep(Duration::from_millis(10)).await;
                                        }
                                    })
                                    .await
                                    .unwrap();
                                    delivery.into_parts().1.reject("end of tested session");
                                    break;
                                }
                            }
                        }
                    }
                }
            }
            f.run(vec![delivery]).unwrap();
        }
        assert!(node.await.unwrap().is_err());
        if pass == 0 {
            assert!(during_replay > 1);
            assert!(start.elapsed() > Duration::from_secs(15));
        }
    }
    assert!(max_gap < 15_000, "renewal gap {max_gap} ms");
    let sql = rusqlite::Connection::open(node_service::journal_path(
        engine.catalog().state_directory(),
    ))
    .unwrap();
    let counts: (i64, i64) = sql
        .query_row(
            "SELECT count(*),sum(controller_acked_sequence=sequence) FROM execution_authority_v7",
            [],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .unwrap();
    assert_eq!(counts, (319, 319));
    eprintln!(
        "319 terminal snapshots committed, 319 rows retained, second replay 0, largest heartbeat gap {max_gap} ms"
    );
}
