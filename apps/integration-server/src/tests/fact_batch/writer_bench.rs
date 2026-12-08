//! Repeatable loopback microbenchmark of the real FULL/WAL writer and its instrumented stages.

use super::*;

/// Sums only driver observations, resetting between batches outside the timed operation.
#[derive(Default)]
struct Sample {
    /// Combined microseconds spent in all per-batch and per-input candidate clones.
    clones: AtomicU64,
    /// Microseconds preparing and serializing the final checkpoint.
    serialize: AtomicU64,
    /// Bytes in the last checkpoint offered to storage.
    bytes: AtomicU64,
}

impl ports::DiagnosticObserver for Sample {
    fn try_record(&self, record: ports::DiagnosticRecord) {
        match record.stage {
            DiagnosticStage::Clone => {
                self.clones
                    .fetch_add(record.duration_us.unwrap(), Ordering::Relaxed);
            }
            DiagnosticStage::Serialize => {
                self.serialize
                    .fetch_add(record.duration_us.unwrap(), Ordering::Relaxed);
            }
            DiagnosticStage::CheckpointBytes => {
                self.bytes.store(record.value.unwrap(), Ordering::Relaxed);
            }
            _ => {}
        }
    }
}

/// Each node owns one independent channel carrying a nontrivial structured JSON payload.
pub(super) fn benchmark_registration(index: usize) -> wire::NodeRegistration {
    let mut node = registration(index);
    node.state_exports.push(wire::StateExportDescriptor {
        export_id: "samples".into(),
        local_system_id: "worker-runtime".into(),
        object_class: wire::StateObjectClass::Node as i32,
        object_type: "sample-set".into(),
        object_id: node.node_id.clone(),
        semantic: wire::StateSemantic::Observed as i32,
        payload_schema: "bench.samples/v1".into(),
        valid_for_ms: 1000,
    });
    node
}

/// Measures five accepted facts per SQLite transaction; excludes gRPC collection and Ack wait.
#[tokio::test]
#[ignore = "explicit CPU and FULL/WAL I/O benchmark; run with --ignored --nocapture"]
async fn five_node_writer_benchmark() {
    measure_writer(false).await;
}

/// Measures five queued heartbeats with the same populated checkpoint as the mixed writer benchmark.
#[tokio::test]
#[ignore = "explicit five-node heartbeat writer benchmark"]
async fn five_node_idle_heartbeat_benchmark() {
    measure_writer(true).await;
}

/// Seeds both workloads identically, then optionally measures only unchanged health reports.
async fn measure_writer(heartbeat_only: bool) {
    let mut fixture = Fixture::with_peers(5, benchmark_registration).await;
    let sample = Arc::new(Sample::default());
    let diagnostics = ports::DiagnosticHandle::new(sample.clone());
    let mut samples = Vec::new();
    for seq in 1..=72u64 {
        let now = seq + 2;
        fixture.clock.0.store(now, Ordering::Relaxed);
        let mut facts = Vec::new();
        for i in 0..5 {
            if (heartbeat_only && seq > 8) || (seq + i as u64).is_multiple_of(2) {
                facts.push(fixture.heartbeat(i, seq, now).await);
            } else {
                let peer = &fixture.peers[i];
                let rows: Vec<_> = (0..256)
                    .map(|n| {
                        serde_json::json!({
                            "channel": n, "sequence": seq, "value": "x".repeat(48)
                        })
                    })
                    .collect();
                peer.sender
                    .send(wire::NodeMessage {
                        message: Some(NodePayload::StateObservationBatch(
                            wire::StateObservationBatch {
                                session_id: peer.session.clone(),
                                sequence: seq,
                                observations: vec![wire::StateObservation {
                                    export_id: "samples".into(),
                                    json_value: serde_json::to_vec(&rows).unwrap(),
                                    ..Default::default()
                                }],
                            },
                        )),
                    })
                    .unwrap();
                facts.push(fixture.next().await);
            }
        }
        let start = std::time::Instant::now();
        NodeFactDriver {
            controller: &fixture.controller,
            events: &fixture.events,
            write_gate: &fixture.gate,
            router: &fixture.router,
            clock: fixture.clock.as_ref(),
            diagnostics: &diagnostics,
        }
        .run(facts)
        .unwrap();
        let wall = u64::try_from(start.elapsed().as_micros()).unwrap();
        let clone = sample.clones.swap(0, Ordering::Relaxed);
        let serialize = sample.serialize.swap(0, Ordering::Relaxed);
        for i in 0..5 {
            fixture.ack(i, seq).await;
        }
        if seq > 8 {
            samples.push([clone, serialize, clone + serialize, wall]);
        }
    }
    let bytes = sample.bytes.load(Ordering::Relaxed);
    assert!(bytes > 100_000, "undersized checkpoint: {bytes}");
    for (column, name) in ["clone", "serialize", "clone+serialize", "driver"]
        .iter()
        .enumerate()
    {
        let mut values: Vec<_> = samples.iter().map(|row| row[column]).collect();
        values.sort_unstable();
        println!(
            "writer_bench stage={name} n={} bytes={bytes} p50_us={} p95_us={}",
            values.len(),
            values[values.len().div_ceil(2) - 1],
            values[(values.len() * 95).div_ceil(100) - 1]
        );
    }
}
