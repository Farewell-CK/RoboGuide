//! Offline timing of reconnect reads, journal writes, and first open on retained v15 history.
use super::*;
use std::time::{Duration, Instant};

/// Compares identical release binaries' journal operations on a fresh temporary WAL/FULL database.
#[test]
#[ignore = "50,000-row on-disk Node journal performance probe"]
fn reconnect_replay_benchmark() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("node.sqlite3");
    let spec = ExecutionSpec::new(vec![b'x'; 256], "workflow", vec![]).unwrap();
    let journal = ExecutionJournal::open(&path).unwrap();
    for (id, status) in [
        ("live-0", JournalStatus::Accepted),
        ("live-1", JournalStatus::Running),
        ("live-2", JournalStatus::ReconciliationRequired),
        ("live-3", JournalStatus::Completed),
        ("live-4", JournalStatus::Failed),
        ("live-5", JournalStatus::Cancelled),
    ] {
        journal.prepare_dispatch(id, &spec).unwrap();
        journal.record_status(id, 2, status, "original").unwrap();
    }
    let expected = journal.replay_records().unwrap();
    assert_eq!(expected.len(), 6);
    drop(journal);
    {
        let db = Connection::open(&path).unwrap();
        // Recreate the pre-index v15 fixture in both benchmark arms.
        db.execute_batch("DROP INDEX IF EXISTS node_execution_replay_pending")
            .unwrap();
        db.execute(
            "WITH RECURSIVE n(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM n WHERE i<50000)
            INSERT INTO execution_authority_v7
            (execution_id, invocation_content, invocation_digest, workflow_digest, resource_ids,
             sequence, status, reason, controller_acked_sequence)
            SELECT printf('history-%05d',i), invocation_content, invocation_digest, workflow_digest,
                   resource_ids, sequence, status, reason, sequence
            FROM n CROSS JOIN execution_authority_v7 WHERE execution_id='live-3'",
            [],
        )
        .unwrap();
    }
    let start = Instant::now();
    let journal = ExecutionJournal::open(&path).unwrap();
    println!("first_open_us={}", start.elapsed().as_micros());
    assert_eq!(journal.replay_records().unwrap(), expected);
    let mut replay = Vec::new();
    for _ in 0..51 {
        let start = Instant::now();
        let records = journal.replay_records().unwrap();
        replay.push(start.elapsed());
        assert_eq!(records, expected);
    }
    let mut writes = Vec::new();
    let mut acks = Vec::new();
    for n in 0..101 {
        let id = format!("new-{n}");
        let start = Instant::now();
        journal.prepare_dispatch(&id, &spec).unwrap();
        journal
            .record_status(&id, 2, JournalStatus::Completed, "done")
            .unwrap();
        let ack = Instant::now();
        journal
            .acknowledge_terminal(&id, 2, JournalStatus::Completed)
            .unwrap();
        acks.push(ack.elapsed());
        writes.push(start.elapsed());
    }
    assert_eq!(journal.replay_records().unwrap(), expected);
    for (name, mut samples) in [
        ("replay", replay),
        ("prepare_terminal_ack", writes),
        ("ack", acks),
    ] {
        samples.sort_unstable();
        let us = |sample: Duration| sample.as_secs_f64() * 1e6;
        println!(
            "{name} n={} p50_us={:.2} p95_us={:.2}",
            samples.len(),
            us(samples[samples.len() / 2]),
            us(samples[(samples.len() * 95).div_ceil(100) - 1])
        );
    }
}
