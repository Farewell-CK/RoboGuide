//! Actual SQL no-op boundaries; synthetic replication counting is never a quorum receipt.

use super::*;

/// Times real steady readiness probes and unchanged timer transactions over the same committed bytes.
#[test]
#[ignore = "explicit SQLite checkpoint read benchmark"]
fn steady_checkpoint_probe_benchmark() {
    let directory = tempfile::tempdir().unwrap();
    let log = SqliteEventLog::open(directory.path().join("probes.sqlite3")).unwrap();
    let raw = format!(r#"{{"original":"{}"}}"#, "x".repeat(4 * 1024 * 1024));
    log.begin_batch().unwrap();
    save(&log, "baseline", &raw);
    let mut readiness = Vec::new();
    let mut rollback = Vec::new();
    for index in 0..68 {
        let start = std::time::Instant::now();
        log.readiness().unwrap();
        let readiness_us = start.elapsed().as_micros();
        let start = std::time::Instant::now();
        log.begin_batch().unwrap();
        assert!(
            log.rollback_unchanged_internal_batch("timer-unit/v1", &raw)
                .unwrap()
        );
        let rollback_us = start.elapsed().as_micros();
        if index >= 4 {
            readiness.push(readiness_us);
            rollback.push(rollback_us);
        }
    }
    for (stage, mut samples) in [("readiness", readiness), ("unchanged_batch", rollback)] {
        samples.sort_unstable();
        let n = samples.len();
        println!(
            "stage={stage} bytes={} n={n} p50_us={} p95_us={}",
            raw.len(),
            samples[n.div_ceil(2) - 1],
            samples[(n * 95).div_ceil(100) - 1]
        );
    }
    assert_eq!(log.control_command_count().unwrap(), 1);
}

/// Counts actual SQLite requests for checkpoint bytes and journal digests on this connection.
fn observe_authority_reads(log: &SqliteEventLog) -> Arc<[std::sync::atomic::AtomicUsize; 2]> {
    use rusqlite::hooks::{AuthAction, AuthContext, Authorization};
    let reads: Arc<[std::sync::atomic::AtomicUsize; 2]> = Arc::default();
    let counts = reads.clone();
    log.connection
        .lock()
        .unwrap()
        .authorizer(Some(move |context: AuthContext<'_>| {
            if let AuthAction::Read {
                table_name,
                column_name,
            } = context.action
            {
                let slot = match (table_name, column_name) {
                    ("controller_checkpoint", "checkpoint_json") => Some(0),
                    ("control_command_journal", "resulting_state_digest") => Some(1),
                    _ => None,
                };
                if let Some(slot) = slot {
                    counts[slot].fetch_add(1, std::sync::atomic::Ordering::Relaxed);
                }
            }
            Authorization::Allow
        }));
    reads
}

/// Steady probes reuse one full validation and still acquire the actual SQLite write lock.
#[test]
fn unchanged_probes_read_authority_once_and_keep_the_write_probe() {
    use std::sync::atomic::Ordering::Relaxed;
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("probe.sqlite3");
    let log = SqliteEventLog::open(&path).unwrap();
    let raw = format!(r#"{{"original":"{}"}}"#, "x".repeat(2 * 1024 * 1024));
    log.begin_batch().unwrap();
    save(&log, "baseline", &raw);
    let reads = observe_authority_reads(&log);
    log.readiness().unwrap();
    let first = reads.each_ref().map(|count| count.load(Relaxed));
    assert!(first.into_iter().all(|count| count > 0));
    for _ in 0..16 {
        log.record_service_access("artifact", "reader", "GET", "/bytes", "allowed")
            .unwrap();
        log.readiness().unwrap();
        log.begin_batch().unwrap();
        assert!(
            log.rollback_unchanged_internal_batch("timer-unit/v1", &raw)
                .unwrap()
        );
    }
    assert_eq!(reads.each_ref().map(|count| count.load(Relaxed)), first);
    let other = Connection::open(&path).unwrap();
    other.execute_batch("BEGIN IMMEDIATE").unwrap();
    log.connection
        .lock()
        .unwrap()
        .busy_timeout(std::time::Duration::ZERO)
        .unwrap();
    assert!(matches!(
        log.readiness(),
        Err(SqliteEventLogError::Sqlite(_))
    ));
    other.execute_batch("ROLLBACK").unwrap();
    log.readiness().unwrap();
    other
        .execute(
            "INSERT INTO event_log_metadata VALUES('foreign','unrelated')",
            [],
        )
        .unwrap();
    log.readiness().unwrap();
    assert!(
        reads
            .iter()
            .zip(first)
            .all(|(count, before)| count.load(Relaxed) > before)
    );
    log.begin_batch().unwrap();
    assert!(
        !log.rollback_unchanged_internal_batch("timer-unit/v1", &raw)
            .unwrap()
    );
    log.rollback_batch().unwrap();
    drop(log);
    let reopened = SqliteEventLog::open(path).unwrap();
    let cold = observe_authority_reads(&reopened);
    reopened.readiness().unwrap();
    assert!(cold.iter().all(|count| count.load(Relaxed) > 0));
    other
        .execute(
            "UPDATE control_command_journal SET resulting_state_digest='invalid'",
            [],
        )
        .unwrap();
    assert!(reopened.readiness().is_err());
    reopened.begin_batch().unwrap();
    assert!(
        reopened
            .rollback_unchanged_internal_batch("timer-unit/v1", &raw)
            .is_err()
    );
    reopened.rollback_batch().unwrap();
}

/// Matching commit counters cannot turn a trigger-modified checkpoint into proof.
#[test]
fn probe_verifies_actual_bytes_after_a_triggered_commit() {
    let directory = tempfile::tempdir().unwrap();
    let log = SqliteEventLog::open(directory.path().join("probe.sqlite3")).unwrap();
    log.connection.lock().unwrap().execute_batch("CREATE TRIGGER alter_snapshot AFTER INSERT ON controller_checkpoint BEGIN UPDATE controller_checkpoint SET checkpoint_json='{}' WHERE singleton=1; END").unwrap();
    log.begin_batch().unwrap();
    let raw = r#"{"original":true}"#;
    save(&log, "baseline", raw);
    assert!(log.readiness().is_err());
    log.begin_batch().unwrap();
    assert!(
        log.rollback_unchanged_internal_batch("timer-unit/v1", raw)
            .is_err()
    );
    log.rollback_batch().unwrap();
}

/// Durable audit-only requests preserve the exact authority snapshot without new authority commands.
#[test]
fn actual_durable_audit_does_not_force_an_unchanged_authority_commit() {
    let directory = tempfile::tempdir().unwrap();
    let log = SqliteEventLog::open(directory.path().join("audit.sqlite3")).unwrap();
    let raw = "{\"original\":true}";
    log.begin_batch().unwrap();
    save(&log, "original-command", raw);
    let original = log.control_command_journal().unwrap();
    for _ in 0..4 {
        log.record_service_access(
            "artifact",
            "original-principal",
            "GET",
            "/original",
            "allowed",
        )
        .unwrap();
        log.begin_batch().unwrap();
        assert!(
            log.rollback_unchanged_internal_batch("timer-unit/v1", raw)
                .unwrap()
        );
    }
    assert_eq!(log.control_command_journal().unwrap(), original);
    assert_eq!(
        log.connection
            .lock()
            .unwrap()
            .query_row("SELECT COUNT(*) FROM service_access_audit", [], |r| r
                .get::<_, u64>(0))
            .unwrap(),
        4
    );
}

/// Same-connection DDL does not increment total_changes but still invalidates the authority witness.
#[test]
fn audit_cannot_conceal_same_connection_schema_changes() {
    let directory = tempfile::tempdir().unwrap();
    let log = SqliteEventLog::open(directory.path().join("schema.sqlite3")).unwrap();
    let raw = "{\"original\":true}";
    log.begin_batch().unwrap();
    save(&log, "original-command", raw);
    log.connection
        .lock()
        .unwrap()
        .execute_batch("CREATE TABLE unaccounted_schema(original TEXT)")
        .unwrap();
    log.record_service_access(
        "artifact",
        "original-principal",
        "GET",
        "/original",
        "allowed",
    )
    .unwrap();
    log.begin_batch().unwrap();
    assert!(
        !log.rollback_unchanged_internal_batch("timer-unit/v1", raw)
            .unwrap()
    );
    log.rollback_batch().unwrap();
}

/// Trigger effects cannot borrow the audit-only exception, even after the trigger was fully committed.
#[test]
fn audit_trigger_extra_authority_write_invalidates_unchanged_witness() {
    let directory = tempfile::tempdir().unwrap();
    let log = SqliteEventLog::open(directory.path().join("trigger.sqlite3")).unwrap();
    log.connection.lock().unwrap().execute_batch("CREATE TRIGGER actual_audit_side_effect AFTER INSERT ON service_access_audit BEGIN INSERT OR REPLACE INTO event_log_metadata(key,value) VALUES('unaccounted-effect','original'); END").unwrap();
    let raw = "{\"original\":true}";
    log.begin_batch().unwrap();
    save(&log, "original-command", raw);
    log.record_service_access(
        "artifact",
        "original-principal",
        "GET",
        "/original",
        "allowed",
    )
    .unwrap();
    log.begin_batch().unwrap();
    assert!(
        !log.rollback_unchanged_internal_batch("timer-unit/v1", raw)
            .unwrap()
    );
    log.rollback_batch().unwrap();
}

/// An audit INSERT never conceals either a previous own mutation or an external committed change.
#[test]
fn audit_does_not_hide_prior_unaccounted_or_external_changes() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("original.sqlite3");
    let log = SqliteEventLog::open(&path).unwrap();
    let raw = "{\"original\":true}";
    log.begin_batch().unwrap();
    save(&log, "original-command", raw);
    log.connection
        .lock()
        .unwrap()
        .execute(
            "INSERT INTO event_log_metadata(key,value) VALUES('unaccounted-own','change')",
            [],
        )
        .unwrap();
    log.record_service_access(
        "artifact",
        "original-principal",
        "GET",
        "/original",
        "allowed",
    )
    .unwrap();
    log.begin_batch().unwrap();
    assert!(
        !log.rollback_unchanged_internal_batch("timer-unit/v1", raw)
            .unwrap()
    );
    save(&log, "record-original-change", raw);
    let external = Connection::open(&path).unwrap();
    external
        .execute(
            "INSERT INTO event_log_metadata(key,value) VALUES('unaccounted-external','change')",
            [],
        )
        .unwrap();
    log.record_service_access(
        "artifact",
        "original-principal",
        "GET",
        "/original",
        "allowed",
    )
    .unwrap();
    log.begin_batch().unwrap();
    assert!(
        !log.rollback_unchanged_internal_batch("timer-unit/v1", raw)
            .unwrap()
    );
    log.rollback_batch().unwrap();
}

/// Isolated port records original calls without representing an infrastructure deployment.
#[derive(Default)]
struct CountedPort {
    /// Complete candidates actually passed to the synthetic metadata port.
    batches: Mutex<Vec<ApplicationCommitBatch>>,
}

impl ApplicationBatchReplicator for CountedPort {
    /// Supplies an explicit test-only identity without claiming current quorum.
    fn profile_identity(&self) -> &str {
        "synthetic-timer-counter"
    }
    /// The unit fixture admits SQL work; native process gates independently check actual quorum.
    fn assert_write_authority(&self) -> Result<(), String> {
        Ok(())
    }
    /// Validates and retains the actual supplied candidate for independent call-count assertions.
    fn confirm_batch(&self, batch: ApplicationCommitBatch) -> Result<(), String> {
        batch.validate().map_err(|error| error.to_string())?;
        self.batches.lock().unwrap().push(batch);
        Ok(())
    }
}

/// Persists one explicit original command, preserving same-checkpoint external command identities.
fn save(log: &SqliteEventLog, id: &str, raw: &str) {
    let mut command = ControlCommandJournalEntry::checkpoint(
        "timer-unit/v1",
        raw,
        log.current_batch_event_sequence().unwrap(),
    );
    command.command_id = id.into();
    log.save_checkpoint_with_command("timer-unit/v1", raw, command)
        .unwrap();
    log.commit_batch().unwrap();
}

/// Only exact untouched transactions disappear; explicit commands and raw-byte changes retain history.
#[test]
fn actual_unchanged_timer_never_replicates_or_erases_explicit_zero_event_commands() {
    let directory = tempfile::tempdir().unwrap();
    let port = Arc::new(CountedPort::default());
    let log = SqliteEventLog::open(directory.path().join("original.sqlite3"))
        .unwrap()
        .with_replicator(port.clone());
    let raw = r#"{"value":1.00,"permission":"unchanged"}"#;
    log.begin_batch().unwrap();
    assert!(
        !log.rollback_unchanged_internal_batch("timer-unit/v1", raw)
            .unwrap()
    );
    save(&log, "first", raw);
    let original = log.control_command_journal().unwrap();
    for _ in 0..8 {
        log.begin_batch().unwrap();
        assert!(
            log.rollback_unchanged_internal_batch("timer-unit/v1", raw)
                .unwrap()
        );
        assert_eq!(log.control_command_journal().unwrap(), original);
        assert_eq!(port.batches.lock().unwrap().len(), 1);
    }
    log.begin_batch().unwrap();
    save(&log, "explicit-external-same-checkpoint", raw);
    assert_eq!(log.control_command_journal().unwrap().len(), 2);
    assert_eq!(port.batches.lock().unwrap().len(), 2);
    let changed = r#"{"value":1.0,"permission":"unchanged"}"#;
    log.begin_batch().unwrap();
    assert!(
        !log.rollback_unchanged_internal_batch("timer-unit/v1", changed)
            .unwrap()
    );
    save(&log, "exact-raw-byte-change", changed);
    assert_eq!(port.batches.lock().unwrap().len(), 3);
    assert!(
        port.batches
            .lock()
            .unwrap()
            .iter()
            .all(|batch| batch.events.is_empty())
    );
    assert_eq!(
        log.load_checkpoint().unwrap().unwrap().checkpoint_json,
        changed
    );
}

/// Actual writes remain significant even after their savepoint rolls back to identical visible values.
#[test]
fn actual_sql_and_rolled_back_writes_cannot_be_hidden_by_equal_checkpoint_bytes() {
    let directory = tempfile::tempdir().unwrap();
    let log = SqliteEventLog::open(directory.path().join("original.sqlite3")).unwrap();
    let raw = r#"{"original":"state"}"#;
    log.begin_batch().unwrap();
    save(&log, "first", raw);
    log.begin_batch().unwrap();
    log.connection.lock().unwrap().execute(
        "INSERT INTO event_log_metadata(key,value) VALUES ('actual-zero-event-change','original')", [],
    ).unwrap();
    assert!(
        !log.rollback_unchanged_internal_batch("timer-unit/v1", raw)
            .unwrap()
    );
    save(&log, "actual-auxiliary-sql-change", raw);
    assert_eq!(
        log.connection
            .lock()
            .unwrap()
            .query_row(
                "SELECT value FROM event_log_metadata WHERE key='actual-zero-event-change'",
                [],
                |row| row.get::<_, String>(0),
            )
            .unwrap(),
        "original"
    );
    log.begin_batch().unwrap();
    log.connection.lock().unwrap().execute_batch(
        "SAVEPOINT actual_original; UPDATE event_log_metadata SET value='changed' WHERE key='actual-zero-event-change'; ROLLBACK TO actual_original; RELEASE actual_original",
    ).unwrap();
    assert!(
        !log.rollback_unchanged_internal_batch("timer-unit/v1", raw)
            .unwrap()
    );
    log.rollback_batch().unwrap();
    log.begin_batch().unwrap();
    assert!(
        !log.rollback_unchanged_internal_batch("timer-unit/v1", raw)
            .unwrap()
    );
    save(&log, "actual-complete-after-rollback", raw);
    log.begin_batch().unwrap();
    assert!(
        log.rollback_unchanged_internal_batch("timer-unit/v1", raw)
            .unwrap()
    );
    assert_eq!(log.control_command_journal().unwrap().len(), 3);
}

/// Pending commands and events cannot disappear even when their checkpoint text is identical.
#[test]
fn actual_pending_command_and_event_each_refuse_timer_elision() {
    let directory = tempfile::tempdir().unwrap();
    let mut log = SqliteEventLog::open(directory.path().join("original.sqlite3")).unwrap();
    let raw = r#"{"original":"state"}"#;
    log.begin_batch().unwrap();
    save(&log, "first", raw);
    log.begin_batch().unwrap();
    let mut command = ControlCommandJournalEntry::checkpoint("timer-unit/v1", raw, 0);
    command.command_id = "actual-pending-command".into();
    log.save_checkpoint_with_command("timer-unit/v1", raw, command)
        .unwrap();
    assert!(
        !log.rollback_unchanged_internal_batch("timer-unit/v1", raw)
            .unwrap()
    );
    log.commit_batch().unwrap();
    log.begin_batch().unwrap();
    log.append(
        TimestampMs::new(7),
        &CorrelationId::new("actual-event").unwrap(),
        None,
        EventPayload::MissionSchedulingPriorityChanged {
            mission_id: domain::MissionId::new("unit-mission").unwrap(),
            priority: 7,
        },
    );
    assert!(log.take_error().unwrap().is_none());
    assert!(
        !log.rollback_unchanged_internal_batch("timer-unit/v1", raw)
            .unwrap()
    );
    save(&log, "actual-event-change", raw);
    assert_eq!(log.events().unwrap().len(), 1);
    assert_eq!(log.control_command_journal().unwrap().len(), 3);
}

/// Auxiliary writes before BEGIN and commits from another actual connection must reach a full Commit.
#[test]
fn actual_prior_auxiliary_and_external_sql_changes_cannot_borrow_an_old_checkpoint_witness() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("original.sqlite3");
    let log = SqliteEventLog::open(&path).unwrap();
    let raw = r#"{"original":"state"}"#;
    log.begin_batch().unwrap();
    save(&log, "first", raw);
    log.connection
        .lock()
        .unwrap()
        .execute(
            "INSERT INTO event_log_metadata(key,value) VALUES ('actual-auxiliary','before-begin')",
            [],
        )
        .unwrap();
    log.begin_batch().unwrap();
    assert!(
        !log.rollback_unchanged_internal_batch("timer-unit/v1", raw)
            .unwrap()
    );
    save(&log, "actual-prior-auxiliary", raw);
    let external = Connection::open(&path).unwrap();
    external
        .execute(
            "UPDATE event_log_metadata SET value='external-commit' WHERE key='actual-auxiliary'",
            [],
        )
        .unwrap();
    drop(external);
    log.begin_batch().unwrap();
    assert!(
        !log.rollback_unchanged_internal_batch("timer-unit/v1", raw)
            .unwrap()
    );
    save(&log, "actual-external-commit", raw);
    log.begin_batch().unwrap();
    assert!(
        log.rollback_unchanged_internal_batch("timer-unit/v1", raw)
            .unwrap()
    );
    assert_eq!(log.control_command_journal().unwrap().len(), 3);
    drop(log);
    let restarted = SqliteEventLog::open(&path).unwrap();
    restarted.begin_batch().unwrap();
    assert!(
        !restarted
            .rollback_unchanged_internal_batch("timer-unit/v1", raw)
            .unwrap(),
        "restart invented a previously confirmed complete auxiliary baseline"
    );
    save(&restarted, "actual-restart-complete-checkpoint", raw);
    restarted.begin_batch().unwrap();
    assert!(
        restarted
            .rollback_unchanged_internal_batch("timer-unit/v1", raw)
            .unwrap()
    );
}

/// Clean incremental delta continuations keep the verified witness; triggers and unaccounted SQL still force full rereads.
#[test]
fn incremental_clean_deltas_keep_verified_witness_and_triggers_force_reread() {
    use std::sync::atomic::Ordering::Relaxed;
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("inc-witness.sqlite3");
    let mut log =
        SqliteEventLog::open_with_checkpoint_policy(&path, CheckpointStoragePolicy::Incremental)
            .unwrap();
    let pad = "a".repeat(32 * 1024);
    let snap = |n: u64| format!(r#"{{"pad":"{pad}","rev":{n}}}"#);

    let s0 = snap(0);
    log.begin_batch().unwrap();
    save(&log, "baseline-0", &s0);
    let reads = observe_authority_reads(&log);
    log.readiness().unwrap();
    let after_baseline = reads.each_ref().map(|c| c.load(Relaxed));
    assert!(after_baseline.into_iter().all(|c| c > 0));

    // Clean incremental deltas (including appended events) stay verified without re-reading the baseline chain.
    for n in 1..=4 {
        let raw = snap(n);
        log.begin_batch().unwrap();
        log.append(
            TimestampMs::new(100 + n),
            &CorrelationId::new(format!("inc-{n}")).unwrap(),
            None,
            EventPayload::MissionSchedulingPriorityChanged {
                mission_id: domain::MissionId::new("inc-mission").unwrap(),
                priority: n as u8,
            },
        );
        assert!(log.take_error().unwrap().is_none());
        save(&log, &format!("delta-{n}"), &raw);
        assert!(log.checkpoint_write_stats().unwrap().delta);
        let before_probe = reads.each_ref().map(|c| c.load(Relaxed));
        log.readiness().unwrap();
        log.begin_batch().unwrap();
        assert!(
            log.rollback_unchanged_internal_batch("timer-unit/v1", &raw)
                .unwrap()
        );
        assert_eq!(reads.each_ref().map(|c| c.load(Relaxed)), before_probe);
    }
    assert_eq!(reads[0].load(Relaxed), after_baseline[0]);

    // An unaccounted SQL write inside an open delta batch must force re-verification.
    let s5 = snap(5);
    log.begin_batch().unwrap();
    log.connection
        .lock()
        .unwrap()
        .execute(
            "INSERT INTO event_log_metadata(key,value) VALUES ('unaccounted-in-batch','1')",
            [],
        )
        .unwrap();
    save(&log, "delta-5", &s5);
    log.readiness().unwrap();
    let after_unaccounted = reads.each_ref().map(|c| c.load(Relaxed));
    assert!(
        after_unaccounted
            .iter()
            .zip(after_baseline)
            .all(|(now, before)| *now > before)
    );

    // A trigger corrupting controller_checkpoint_deltas must never inherit a verified witness.
    log.connection
        .lock()
        .unwrap()
        .execute_batch(
            "CREATE TRIGGER corrupt_delta AFTER INSERT ON controller_checkpoint_deltas \
             BEGIN UPDATE controller_checkpoint_deltas SET delta_json='{}' WHERE revision = NEW.revision; END",
        )
        .unwrap();
    let s6 = snap(6);
    log.begin_batch().unwrap();
    save(&log, "delta-6", &s6);
    assert!(log.readiness().is_err());
    log.begin_batch().unwrap();
    assert!(
        log.rollback_unchanged_internal_batch("timer-unit/v1", &s6)
            .is_err()
    );
    log.rollback_batch().unwrap();
}

/// A TEMP trigger on incremental delta tables also invalidates the clean continuation proof.
#[test]
fn temp_trigger_on_incremental_delta_is_caught_by_verify() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("inc-temp-trigger.sqlite3");
    let log =
        SqliteEventLog::open_with_checkpoint_policy(&path, CheckpointStoragePolicy::Incremental)
            .unwrap();
    let pad = "b".repeat(32 * 1024);
    let s0 = format!(r#"{{"pad":"{pad}","rev":0}}"#);
    let s1 = format!(r#"{{"pad":"{pad}","rev":1}}"#);
    log.begin_batch().unwrap();
    save(&log, "base", &s0);
    log.readiness().unwrap();
    log.connection
        .lock()
        .unwrap()
        .execute_batch(
            "CREATE TEMP TRIGGER corrupt_temp_delta AFTER INSERT ON controller_checkpoint_deltas \
             BEGIN UPDATE controller_checkpoint_deltas SET delta_json='{}' WHERE revision = NEW.revision; END",
        )
        .unwrap();
    log.begin_batch().unwrap();
    save(&log, "delta-temp", &s1);
    assert!(log.readiness().is_err());
}

/// Verified autocommit checkpoint reads still fail closed when an external connection tampers with storage.
#[test]
fn verified_checkpoint_reads_detect_external_connection_tampering() {
    use std::sync::atomic::Ordering::Relaxed;
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("external-tamper.sqlite3");
    let log =
        SqliteEventLog::open_with_checkpoint_policy(&path, CheckpointStoragePolicy::Incremental)
            .unwrap();
    let pad = "c".repeat(32 * 1024);
    let s0 = format!(r#"{{"pad":"{pad}","rev":0}}"#);
    let s1 = format!(r#"{{"pad":"{pad}","rev":1}}"#);
    log.begin_batch().unwrap();
    save(&log, "base", &s0);
    log.readiness().unwrap();

    let reads = observe_authority_reads(&log);
    log.begin_batch().unwrap();
    save(&log, "delta-1", &s1);
    assert!(log.checkpoint_write_stats().unwrap().delta);
    let before = reads.each_ref().map(|c| c.load(Relaxed));
    assert_eq!(log.verified_checkpoint_event_sequence().unwrap(), 0);
    assert_eq!(log.latest_sequence().unwrap(), 0);
    assert_eq!(log.load_checkpoint().unwrap().unwrap().checkpoint_json, s1);
    assert_eq!(reads.each_ref().map(|c| c.load(Relaxed)), before);

    let external = rusqlite::Connection::open(&path).unwrap();
    external
        .execute(
            "UPDATE control_command_journal SET resulting_state_digest = 'sha256:tampered' WHERE command_id = 'delta-1'",
            [],
        )
        .unwrap();
    assert!(log.verified_checkpoint_event_sequence().is_err());
    let before_foreign = reads[0].load(Relaxed);
    assert_eq!(log.latest_sequence().unwrap(), 0);
    assert!(reads[0].load(Relaxed) > before_foreign);
    external
        .execute(
            "UPDATE controller_checkpoint SET checkpoint_json='corrupt'",
            [],
        )
        .unwrap();
    assert!(log.latest_sequence().is_err());
    assert!(log.load_checkpoint().is_err());
}

/// Savepoint rollback, duplicate command replay, and binding-digest misuse all fail closed or force re-verification.
#[test]
fn savepoint_rollback_duplicate_command_and_binding_digest_guards() {
    use std::sync::atomic::Ordering::Relaxed;
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("edge-guards.sqlite3");
    let log =
        SqliteEventLog::open_with_checkpoint_policy(&path, CheckpointStoragePolicy::Incremental)
            .unwrap();
    let pad = "d".repeat(32 * 1024);
    let s0 = format!(r#"{{"pad":"{pad}","rev":0}}"#);
    let s1 = format!(r#"{{"pad":"{pad}","rev":1}}"#);
    let s2 = format!(r#"{{"pad":"{pad}","rev":2}}"#);

    // Non-empty resulting_state_digest must be rejected by save_checkpoint_with_class_binding_digest.
    log.begin_batch().unwrap();
    let non_empty = ControlCommandJournalEntry::checkpoint("timer-unit/v1", &s0, 0);
    assert!(
        log.save_checkpoint_with_class_binding_digest(
            "timer-unit/v1",
            &s0,
            non_empty,
            CommandJournalClass::External,
        )
        .is_err()
    );
    let mut unbound = ControlCommandJournalEntry::checkpoint("timer-unit/v1", &s0, 0);
    unbound.command_id = "base".into();
    unbound.resulting_state_digest.clear();
    log.save_checkpoint_with_class_binding_digest(
        "timer-unit/v1",
        &s0,
        unbound,
        CommandJournalClass::External,
    )
    .unwrap();
    log.commit_batch().unwrap();
    log.readiness().unwrap();

    let reads = observe_authority_reads(&log);

    // Rolled-back savepoint after a checkpoint write clears clean continuation so next probe rereads.
    log.begin_batch().unwrap();
    let sp: Result<(), &'static str> = log
        .with_input_savepoint(|| {
            let mut cmd = ControlCommandJournalEntry::checkpoint("timer-unit/v1", &s1, 0);
            cmd.command_id = "sp-aborted".into();
            log.save_checkpoint_with_command("timer-unit/v1", &s1, cmd)
                .unwrap();
            Err("abort-savepoint")
        })
        .unwrap();
    assert!(sp.is_err());
    save(&log, "delta-1", &s1);
    let before_sp_probe = reads.each_ref().map(|c| c.load(Relaxed));
    log.readiness().unwrap();
    assert!(reads[0].load(Relaxed) > before_sp_probe[0]);

    // Advance to s2 cleanly, then replay an older command_id ("delta-1" with s1) which diverges from head ("delta-2").
    log.begin_batch().unwrap();
    save(&log, "delta-2", &s2);
    log.readiness().unwrap();
    log.begin_batch().unwrap();
    save(&log, "delta-1", &s1);
    assert!(
        log.readiness().is_err(),
        "replaying older command_id onto a newer journal head must not preserve verified witness"
    );
}

/// A sparse rollover keeps the old baseline bytes, the old reader's bounds and the latest journal.
#[test]
fn sparse_rollover_reconstructs_with_original_codec_and_preserves_verified_witness() {
    use std::sync::atomic::Ordering::Relaxed;
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("sparse.sqlite3");
    let log =
        SqliteEventLog::open_with_checkpoint_policy(&path, CheckpointStoragePolicy::Incremental)
            .unwrap();
    let baseline = "immutable-证据".repeat(4096);
    let initial = format!("{baseline}:0");
    log.begin_batch().unwrap();
    save(&log, "initial", &initial);
    log.readiness().unwrap();
    let reads = observe_authority_reads(&log);
    for revision in 1..=65 {
        let target = format!("{baseline}:{revision}");
        log.begin_batch().unwrap();
        save(&log, &format!("command-{revision}"), &target);
        assert!(log.checkpoint_write_stats().unwrap().delta);
        let before = reads[0].load(Relaxed);
        log.readiness().unwrap();
        assert_eq!(before, reads[0].load(Relaxed));
        if revision == 33 || revision == 65 {
            assert_eq!(
                SqliteEventLog::read_checkpoint(&path)
                    .unwrap()
                    .unwrap()
                    .checkpoint_json,
                target
            );
            let sql = Connection::open(&path).unwrap();
            assert_eq!(
                sql.query_row(
                    "SELECT checkpoint_json FROM controller_checkpoint",
                    [],
                    |row| row.get::<_, String>(0)
                )
                .unwrap(),
                initial
            );
            assert_eq!(
                sql.query_row(
                    "SELECT count(*) FROM controller_checkpoint_deltas",
                    [],
                    |row| row.get::<_, u64>(0)
                )
                .unwrap(),
                1
            );
        }
    }
    drop(log);
    let reopened = SqliteEventLog::open(&path).unwrap();
    reopened.readiness().unwrap();
    assert_eq!(reopened.control_command_count().unwrap(), 66);
}

/// A full rewrite retains verification only when its original trigger-free statements are accounted.
#[test]
fn full_compaction_preserves_clean_witness_and_checks_trigger_modified_bytes() {
    use std::sync::atomic::Ordering::Relaxed;
    for trigger in [None, Some(""), Some("TEMP ")] {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("full.sqlite3");
        let log = SqliteEventLog::open_with_checkpoint_policy(
            &path,
            CheckpointStoragePolicy::Incremental,
        )
        .unwrap();
        log.begin_batch().unwrap();
        save(&log, "base", "initial");
        if let Some(namespace) = trigger {
            log.connection.lock().unwrap().execute_batch(&format!("CREATE {namespace}TRIGGER alter_full AFTER UPDATE ON controller_checkpoint BEGIN UPDATE controller_checkpoint SET checkpoint_json='damaged'; END")).unwrap();
        }
        log.readiness().unwrap();
        let reads = observe_authority_reads(&log);
        log.begin_batch().unwrap();
        save(&log, "full", "different");
        assert!(!log.checkpoint_write_stats().unwrap().delta);
        let before = reads[0].load(Relaxed);
        if trigger.is_some() {
            assert!(log.readiness().is_err());
            assert!(reads[0].load(Relaxed) > before);
        } else {
            log.readiness().unwrap();
            assert_eq!(reads[0].load(Relaxed), before);
        }
    }
}
