//! Paced standalone Controller workload with completed Mission and native attempt history.
use super::*;
use std::time::Instant;

/// Completes synthetic one-role work through the actual reducer before measuring any samples.
fn seed(f: &Fixture, history: usize) {
    let now = domain::TimestampMs::new(2);
    let corr = domain::CorrelationId::new("history").unwrap();
    let mut c = f.controller.lock().unwrap();
    let mut events = f.events.clone();
    let input = "x".repeat(5250);
    events.begin_batch().unwrap();
    for i in 0..history {
        let name = format!("history-{i:03}");
        let id = domain::MissionId::new(&name).unwrap();
        let group = domain::ExecutionGroupId::new(format!("group-{name}")).unwrap();
        let mut body = super::super::runtime_contract::plan_body(&name, None);
        body["tasks"][0]["roles"][0]["execution"]["parameters"] =
            serde_json::json!({"input":input});
        let body = body.to_string();
        let plan = decode_mission_plan(&body).unwrap();
        let ControllerState {
            bridge,
            orchestrator,
            ..
        } = &mut *c;

        orchestrator
            .submit(
                plan,
                group.clone(),
                bridge.control_mut(),
                now,
                &corr,
                &mut events,
            )
            .unwrap();
        Arc::make_mut(&mut c.mission_admissions).insert(
            name,
            controller_http::MissionAdmission::new(id.clone(), group.clone(), body.as_bytes(), now),
        );
        drive_ready_tasks(&mut c, now, &corr, &mut events).unwrap();
        let attempt = c
            .bridge
            .attempt_history()
            .into_iter()
            .find(|a| a.command().group_id() == &group)
            .unwrap_or_else(|| {
                panic!(
                    "missing dispatch for {id}: {:?}",
                    c.orchestrator.execution(&id).unwrap().lifecycle()
                )
            });
        let node = attempt.command().node_id();
        let session = c.bridge.current_node_session(node).unwrap().to_owned();
        for (seq, phase) in [
            (1, wire::ExecutionPhase::Started),
            (2, wire::ExecutionPhase::Completed),
        ] {
            c.bridge
                .consume_received(
                    integration::GrpcNodeEvent::NodeMessage {
                        node_id: node.to_string(),
                        session_id: session.clone(),
                        message: wire::NodeMessage {
                            message: Some(NodePayload::ExecutionSnapshot(
                                wire::ExecutionSnapshot {
                                    session_id: session.clone(),
                                    execution_id: attempt.execution_id().into(),
                                    last_sequence: seq,
                                    phase: phase as i32,
                                    reason: "synthetic completion".into(),
                                },
                            )),
                        },
                    },
                    now,
                    now,
                    &corr,
                )
                .unwrap();
            apply_runtime_events(&mut c, now, &corr, &mut events).unwrap();
            apply_runtime_outcomes(&mut c, now, &corr, &mut events).unwrap();
        }
        assert_eq!(
            c.orchestrator.execution(&id).unwrap().lifecycle(),
            orchestration::MissionExecutionLifecycle::Completed,
            "seed {id}, isolation={:?}, group={:?}, attempt={:?}, task={:?}",
            c.orchestrator.execution(&id).unwrap().isolation(),
            c.bridge.control().group(&group).unwrap().lifecycle(),
            c.bridge
                .attempt_history()
                .iter()
                .find(|a| a.execution_id() == attempt.execution_id())
                .unwrap()
                .status(),
            c.bridge
                .control()
                .group(&group)
                .unwrap()
                .task_executions()
                .map(|t| t.lifecycle())
                .collect::<Vec<_>>(),
        );
    }
    assert_eq!(c.bridge.attempt_history().len(), history);
    let raw = server_checkpoint_json(&c).unwrap();
    if history == 222 {
        assert!((4_450_000..4_550_000).contains(&raw.len()));
    }
    let wrapper: ServerCheckpoint = serde_json::from_str(&raw).unwrap();
    let inner: serde_json::Value = serde_json::from_str(&wrapper.integration_json).unwrap();
    println!(
        "history bytes={} orchestration_raw={} runtime_raw={} control_raw={}",
        raw.len(),
        wrapper.orchestration_json.len(),
        inner["runtime"].to_string().len(),
        inner["control"].to_string().len()
    );
    let mut raw = raw;
    if std::env::var_os("RG_BENCH_TERMINAL_PAIR").is_some() {
        crate::tests::terminal_fields::install(&raw, f.directory.path(), history).unwrap();
        crate::tests::terminal_fields::project(&mut raw);
    }
    events
        .save_checkpoint(SERVER_CHECKPOINT_SCHEMA, &raw)
        .unwrap();
    events.commit_batch().unwrap();
}

/// Samples process user plus system ticks from Linux, excluding child processes.
fn cpu_ticks() -> u64 {
    let stat = std::fs::read_to_string("/proc/self/stat").unwrap();
    stat.rsplit_once(')')
        .unwrap()
        .1
        .split_whitespace()
        .skip(11)
        .take(2)
        .map(|n| n.parse::<u64>().unwrap())
        .sum()
}

/// Measures driver stages without retaining complete checkpoints in the benchmark observer.
#[derive(Default)]
struct Stages(Mutex<BTreeMap<String, u64>>);
impl ports::DiagnosticObserver for Stages {
    fn try_record(&self, r: ports::DiagnosticRecord) {
        if let Some(us) = r.duration_us {
            *self
                .0
                .lock()
                .unwrap()
                .entry(format!("{:?}/{:?}", r.kind, r.stage))
                .or_default() += us;
        }
    }
}

/// Declares two independent sensor channels so steady healthy heartbeats can retain their no-op semantics.
fn registration_with_sensors(index: usize) -> wire::NodeRegistration {
    let mut node = super::writer_bench::benchmark_registration(index);
    let mut second = node.state_exports[0].clone();
    second.export_id = "second".into();
    node.state_exports.push(second);
    node
}

/// Replays two or three interleaved facts every 465 ms and one production timer per second.
#[tokio::test]
#[ignore = "paced Linux V3 FULL/WAL benchmark"]
async fn steady_history_writer() {
    let stages = Arc::new(Stages::default());
    let diag = ports::DiagnosticHandle::new(stages.clone());
    let mut f = Fixture::with_store(3, registration_with_sensors, |path| {
        state::SqliteEventLog::open_controller_with_checkpoint_policy(
            path,
            state::CheckpointStoragePolicy::Incremental,
            state::ControllerStorageFormat::V3,
        )
        .unwrap()
        .with_diagnostics(diag.clone())
    })
    .await;
    for i in 0..3 {
        let heartbeat = f.heartbeat(i, 1, 2).await;
        f.run(vec![heartbeat]).unwrap();
        f.ack(i, 1).await;
    }
    let history = std::env::var("RG_BENCH_HISTORY").map_or(222, |s| s.parse().unwrap());
    seed(&f, history);
    f.controller
        .lock()
        .unwrap()
        .bridge
        .set_diagnostics(diag.clone());
    f.events.readiness().unwrap();
    let hz = std::process::Command::new("getconf")
        .arg("CLK_TCK")
        .output()
        .unwrap();
    let hz: f64 = std::str::from_utf8(&hz.stdout)
        .unwrap()
        .trim()
        .parse()
        .unwrap();
    let batches: u64 = std::env::var("RG_BENCH_BATCHES").map_or(72, |s| s.parse().unwrap());
    assert!(batches > 0);
    let mut seqs = [1; 3];
    let mut facts = 0;
    let mut compactions = 0;
    let mut samples = Vec::new();
    let mut timers = Vec::new();
    let mut timer_ms = 1000;
    stages.0.lock().unwrap().clear();
    let initial_sequence = f.events.verified_checkpoint_event_sequence().unwrap();
    let initial_commands = f.events.control_command_count().unwrap();
    let start = Instant::now();
    #[cfg(feature = "bench-checkpoint-bytes")]
    let initial_hash = state::checkpoint_hash_measurement::totals();
    let cpu = cpu_ticks();
    for b in 1..=batches {
        let ms = b * 465;
        tokio::time::sleep_until(tokio::time::Instant::from_std(
            start + Duration::from_millis(ms),
        ))
        .await;
        let mut input = Vec::new();
        let mut acks = Vec::new();
        for slot in 0..(2 + u64::from(b % 11 == 0)) {
            let i = facts % 3;
            seqs[i] += 1;
            let seq = seqs[i];
            if slot == 0 {
                input.push(f.heartbeat(i, seq, ms + 2).await);
            } else {
                f.clock.0.store(ms + 2, Ordering::Relaxed);
                let peer = &f.peers[i];
                peer.sender
                    .send(wire::NodeMessage {
                        message: Some(NodePayload::StateObservationBatch(
                            wire::StateObservationBatch {
                                session_id: peer.session.clone(),
                                sequence: seq,
                                observations: ["samples", "second"]
                                    .into_iter()
                                    .take(if slot == 1 { 2 } else { 1 })
                                    .map(|export_id| wire::StateObservation {
                                        export_id: export_id.into(),
                                        json_value: format!(r#"{{"seq":{seq}}}"#).into_bytes(),
                                        ..Default::default()
                                    })
                                    .collect(),
                            },
                        )),
                    })
                    .unwrap();
                input.push(f.next().await);
            }
            acks.push((i, seq));
            facts += 1;
        }
        let batch = Instant::now();
        NodeFactDriver {
            controller: &f.controller,
            events: &f.events,
            write_gate: &f.gate,
            router: &f.router,
            clock: f.clock.as_ref(),
            diagnostics: &diag,
        }
        .run(input)
        .unwrap();
        samples.push(batch.elapsed().as_micros());
        compactions += usize::from(!f.events.checkpoint_write_stats().unwrap().delta);
        for (i, seq) in acks {
            f.ack(i, seq).await;
        }
        if ms >= timer_ms {
            let timer = Instant::now();
            assert!(application::timer_writer_enabled(&f.events));
            drive_application_timer(
                &f.controller,
                &f.events,
                &f.gate,
                domain::TimestampMs::new(ms + 2),
                None,
            )
            .unwrap();
            f.events.readiness().unwrap();
            timers.push(timer.elapsed().as_micros());
            timer_ms += 1000;
        }
    }
    let elapsed = start.elapsed().as_secs_f64();
    let cpu_pct = (cpu_ticks() - cpu) as f64 / hz / elapsed * 100.;
    #[cfg(feature = "bench-checkpoint-bytes")]
    {
        let (journal, chain) = state::checkpoint_hash_measurement::totals();
        println!(
            "journal_bytes={} chain_bytes={}",
            journal - initial_hash.0,
            chain - initial_hash.1
        );
    }
    let event_count = f.events.verified_checkpoint_event_sequence().unwrap() - initial_sequence;
    let saves = f.events.control_command_count().unwrap() - initial_commands;
    assert_eq!(event_count, batches * 2 + batches / 11);
    assert_eq!(saves, batches);
    println!("events={event_count} saves={saves} timers={}", timers.len());
    samples.sort_unstable();
    timers.sort_unstable();
    println!(
        "elapsed={elapsed:.3} cpu_pct={cpu_pct:.2} batches={batches} facts={facts} full_fact_saves={compactions} driver_p50_us={} driver_p95_us={} driver_max_us={} timer_p50_us={:?}",
        samples[samples.len().div_ceil(2) - 1],
        samples[(samples.len() * 95).div_ceil(100) - 1],
        samples.last().unwrap(),
        timers.get(timers.len() / 2)
    );
    println!("stage_total_us={:?}", stages.0.lock().unwrap());
    let rss = std::fs::read_to_string("/proc/self/status").unwrap();
    let rss_kib = rss
        .lines()
        .find(|line| line.starts_with("VmRSS:"))
        .unwrap()
        .split_whitespace()
        .nth(1)
        .unwrap();
    let recovery = Instant::now();
    let cold = state::SqliteEventLog::read_checkpoint(f.directory.path().join("events.sqlite3"))
        .unwrap()
        .unwrap();
    let read_us = recovery.elapsed().as_micros();
    assert_eq!(cold.event_sequence, initial_sequence + event_count);
    let prototype = std::env::var_os("RG_BENCH_TERMINAL_PAIR").is_some();
    crate::tests::terminal_fields::reset();
    let file = f.directory.path().join("terminal-pair.json");
    let plan_file = f.directory.path().join("terminal-plans.json");
    let with_plans = std::env::var_os("RG_BENCH_MISSION_PLANS").is_some();
    let decoded = if prototype {
        crate::tests::terminal_fields::restore(&cold.checkpoint_json, &file).unwrap()
    } else {
        cold.checkpoint_json.clone()
    };
    let decoded = if with_plans {
        crate::tests::terminal_fields::mission_plans::restore(&decoded, &plan_file).unwrap()
    } else {
        decoded
    };
    let restored = restore_application_wrapper(
        serde_json::from_str(&decoded).unwrap(),
        &f.events,
        integration::GrpcNodeRouter::default(),
        domain::TimestampMs::new(batches * 465 + 3),
        NodeLeasePolicy::default(),
        None,
        None,
    )
    .unwrap();
    let recover_us = recovery.elapsed().as_micros();
    if prototype {
        let expected = server_checkpoint_json(&f.controller.lock().unwrap()).unwrap();
        assert!(
            expected.as_bytes() == decoded.as_bytes(),
            "original wrapper bytes differ"
        );
        assert!(restored.bridge.pending_dispatch_intents().is_empty());
        if with_plans {
            let original = std::fs::read(&plan_file).unwrap();
            let mut changed = original.clone();
            let i = changed.iter().position(|&b| b == b'x').unwrap();
            changed[i] = b'y';
            std::fs::write(&plan_file, changed).unwrap();
            assert!(
                crate::tests::terminal_fields::mission_plans::restore(
                    &cold.checkpoint_json,
                    &plan_file
                )
                .is_err()
            );
            std::fs::remove_file(&plan_file).unwrap();
            assert!(
                crate::tests::terminal_fields::mission_plans::restore(
                    &cold.checkpoint_json,
                    &plan_file
                )
                .is_err()
            );
        }
        std::fs::write(&file, b"damaged").unwrap();
        assert!(crate::tests::terminal_fields::restore(&cold.checkpoint_json, &file).is_err());
        std::fs::remove_file(&file).unwrap();
        assert!(crate::tests::terminal_fields::restore(&cold.checkpoint_json, &file).is_err());
    }
    assert_eq!(restored.orchestrator.mission_ids().len(), history);
    assert_eq!(restored.mission_admissions.len(), history);
    assert_eq!(restored.bridge.attempt_history().len(), history);
    println!(
        "history={history} rss_kib={rss_kib} read_us={read_us} read_restore_us={recover_us} final_bytes={}",
        cold.checkpoint_json.len()
    );
}
