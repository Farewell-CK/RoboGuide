//! Exact byte reconstruction, transaction cache isolation and corrupt-chain startup rejection.

use super::*;
use ports::EventSink;

/// Produces stable structured UTF-8 bytes with insertion shifts and sparse changing evidence.
fn snapshot(revision: u64) -> String {
    serde_json::json!({
        "source": "原始证据不会在重启后变成 fresh",
        "records": (0..128).map(|index| serde_json::json!({
            "id": format!("record-{index:04}"),
            "data": format!("{}{}", index, "immutable-original-source-".repeat(80)),
            "revision": if index == 17 { revision } else { 0 },
        })).collect::<Vec<_>>(),
    })
    .to_string()
}

/// Writes through the public atomic API and returns the actual attempted representation size.
fn save(log: &SqliteEventLog, schema: &str, text: &str) -> CheckpointWriteStats {
    log.begin_batch().unwrap();
    log.save_checkpoint(schema, text).unwrap();
    let stats = log.checkpoint_write_stats().unwrap();
    log.commit_batch().unwrap();
    stats
}

/// New chains and readonly inspection reconstruct exact UTF-8 bytes across shifted sparse changes.
#[test]
fn incremental_checkpoint_round_trip_and_readonly_inspection() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("events.sqlite3");
    let log =
        SqliteEventLog::open_with_checkpoint_policy(&path, CheckpointStoragePolicy::Incremental)
            .unwrap();
    let first = snapshot(0);
    assert!(!save(&log, "checkpoint/v1", &first).delta);
    for revision in [1, 99, 100, 1000] {
        let next = snapshot(revision);
        let stats = save(&log, "checkpoint/v1", &next);
        assert!(stats.delta);
        assert!(stats.encoded_bytes < next.len() as u64 / 10);
        assert_eq!(
            log.load_checkpoint().unwrap().unwrap().checkpoint_json,
            next
        );
        assert_eq!(
            SqliteEventLog::read_checkpoint(&path)
                .unwrap()
                .unwrap()
                .checkpoint_json,
            next
        );
    }
    let latest = log.load_checkpoint().unwrap().unwrap();
    drop(log);
    let reopened = SqliteEventLog::open(&path).unwrap();
    assert_eq!(reopened.load_checkpoint().unwrap().unwrap(), latest);
}

/// Full checkpoints only need a chain digest when the first beneficial delta is written.
#[test]
fn plain_read_defers_digest_until_first_delta() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("events.sqlite3");
    let first = snapshot(0);
    let next = snapshot(1);
    let log = SqliteEventLog::open(&path).unwrap();
    save(&log, "checkpoint/v1", &first);
    drop(log);

    let sql = Connection::open(&path).unwrap();
    let plain = read(&sql).unwrap().unwrap();
    assert!(!plain.chain && plain.digest.is_empty() && plain.base_digest.is_empty());

    // A rolled-back promotion through the public batch API must leave plain storage untouched.
    let incremental =
        SqliteEventLog::open_with_checkpoint_policy(&path, CheckpointStoragePolicy::Incremental)
            .unwrap();
    incremental.begin_batch().unwrap();
    incremental.save_checkpoint("checkpoint/v1", &next).unwrap();
    assert!(incremental.checkpoint_write_stats().unwrap().delta);
    incremental.rollback_batch().unwrap();
    drop(incremental);

    let inspect_after_rollback = Connection::open(&path).unwrap();
    let restored_plain = read(&inspect_after_rollback).unwrap().unwrap();
    assert!(!restored_plain.chain);
    assert_eq!(restored_plain.snapshot.schema, "checkpoint/v1");
    assert_eq!(restored_plain.snapshot.event_sequence, 0);
    assert_eq!(restored_plain.snapshot.checkpoint_json, first);
    assert_eq!(
        inspect_after_rollback
            .query_row("SELECT COUNT(*) FROM controller_checkpoint_head", [], |r| r
                .get::<_, u64>(0))
            .unwrap(),
        0
    );
    assert_eq!(
        inspect_after_rollback
            .query_row(
                "SELECT COUNT(*) FROM controller_checkpoint_deltas",
                [],
                |r| r.get::<_, u64>(0)
            )
            .unwrap(),
        0
    );

    // Committing the promotion binds exact baseline and head digests verifiable on cold read.
    let incremental =
        SqliteEventLog::open_with_checkpoint_policy(&path, CheckpointStoragePolicy::Incremental)
            .unwrap();
    assert!(save(&incremental, "checkpoint/v1", &next).delta);
    drop(incremental);

    let cold = Connection::open(&path).unwrap();
    let promoted = read(&cold).unwrap().unwrap();
    assert!(promoted.chain);
    assert_eq!(promoted.snapshot.checkpoint_json, next);
    assert_eq!(
        promoted.base_digest,
        digest("checkpoint/v1", 0, 0, first.as_bytes())
    );
    assert_eq!(
        promoted.digest,
        digest("checkpoint/v1", 0, 1, next.as_bytes())
    );
}

/// A warm plain write cache entry promotes directly to a verified delta chain and rejects empty chain digests.
#[test]
fn warm_plain_write_promotes_and_empty_chain_digest_is_rejected() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("events.sqlite3");
    let log = SqliteEventLog::open(&path).unwrap();
    drop(log);

    let first = snapshot(0);
    let next = snapshot(1);
    let mut sql = Connection::open(&path).unwrap();
    let tx = sql.transaction().unwrap();
    let warm_plain = write(
        &tx,
        None,
        CheckpointStoragePolicy::Full,
        "checkpoint/v1",
        &first,
        0,
        false,
    )
    .unwrap();
    assert!(!warm_plain.chain && warm_plain.digest.is_empty() && warm_plain.base_digest.is_empty());
    let promoted = write(
        &tx,
        Some(&warm_plain),
        CheckpointStoragePolicy::Incremental,
        "checkpoint/v1",
        &next,
        0,
        false,
    )
    .unwrap();
    tx.commit().unwrap();

    assert!(promoted.chain && promoted.write_stats.delta);
    let cold = read(&Connection::open(&path).unwrap()).unwrap().unwrap();
    assert_eq!(cold.snapshot.checkpoint_json, next);
    assert_eq!(
        cold.base_digest,
        digest("checkpoint/v1", 0, 0, first.as_bytes())
    );
    assert_eq!(cold.digest, digest("checkpoint/v1", 0, 1, next.as_bytes()));

    let mut broken_chain = promoted;
    broken_chain.digest.clear();
    let err = write(
        &sql,
        Some(&broken_chain),
        CheckpointStoragePolicy::Incremental,
        "checkpoint/v1",
        snapshot(2),
        0,
        false,
    )
    .err()
    .expect("chain append with empty cached digest must fail");
    assert!(err.to_string().contains("lacks required digests"));
}

/// A legacy full checkpoint migrates inside its first delta transaction, including unchanged event tails.
#[test]
fn legacy_migration_and_full_mode_preserve_the_downgrade_fence() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("events.sqlite3");
    let legacy = SqliteEventLog::open(&path).unwrap();
    save(&legacy, "checkpoint/v1", &snapshot(0));
    drop(legacy);
    let log =
        SqliteEventLog::open_with_checkpoint_policy(&path, CheckpointStoragePolicy::Incremental)
            .unwrap();
    assert!(save(&log, "checkpoint/v1", &snapshot(1)).delta);
    let sql = Connection::open(&path).unwrap();
    assert_eq!(
        sql.query_row("SELECT schema FROM controller_checkpoint", [], |row| row
            .get::<_, String>(
            0
        ))
        .unwrap(),
        CHAIN_SCHEMA
    );
    assert_eq!(log.load_checkpoint().unwrap().unwrap().event_sequence, 0);
    drop(log);
    let full = SqliteEventLog::open(&path).unwrap();
    assert!(!save(&full, "checkpoint/v2", &snapshot(2)).delta);
    assert_eq!(
        full.load_checkpoint().unwrap().unwrap().schema,
        "checkpoint/v2"
    );
    assert_eq!(
        sql.query_row("SELECT schema FROM controller_checkpoint", [], |row| row
            .get::<_, String>(
            0
        ))
        .unwrap(),
        CHAIN_SCHEMA
    );
    assert_eq!(
        sql.query_row(
            "SELECT COUNT(*) FROM controller_checkpoint_deltas",
            [],
            |row| row.get::<_, u64>(0)
        )
        .unwrap(),
        0
    );
}

/// Nested rollback restores both SQL representation and the transaction-pending complete cache.
#[test]
fn nested_savepoint_checkpoint_cache_rollback_is_exact() {
    let directory = tempfile::tempdir().unwrap();
    let log = SqliteEventLog::open_with_checkpoint_policy(
        directory.path().join("events.sqlite3"),
        CheckpointStoragePolicy::Incremental,
    )
    .unwrap();
    save(&log, "checkpoint/v1", &snapshot(0));
    let expected = snapshot(1);
    log.begin_batch().unwrap();
    log.save_checkpoint("checkpoint/v1", &expected).unwrap();
    assert!(
        log.with_input_savepoint(|| {
            log.save_checkpoint("checkpoint/v1", &snapshot(2)).unwrap();
            assert!(
                log.with_transition_savepoint(|| {
                    log.save_checkpoint("checkpoint/v1", &snapshot(3)).unwrap();
                    Err::<(), _>("Mission rollback")
                })
                .unwrap()
                .is_err()
            );
            Err::<(), _>("input rollback")
        })
        .unwrap()
        .is_err()
    );
    log.commit_batch().unwrap();
    assert_eq!(
        log.load_checkpoint().unwrap().unwrap().checkpoint_json,
        expected
    );
    log.begin_batch().unwrap();
    log.save_checkpoint("checkpoint/v1", &snapshot(4)).unwrap();
    log.rollback_batch().unwrap();
    save(&log, "checkpoint/v1", &snapshot(5));
    assert_eq!(
        log.load_checkpoint().unwrap().unwrap().checkpoint_json,
        snapshot(5)
    );
}

/// Evidence and delta rows roll back together and later commits keep the exact restored sequence.
#[test]
fn incremental_checkpoint_and_events_commit_atomically() {
    let directory = tempfile::tempdir().unwrap();
    let log = SqliteEventLog::open_with_checkpoint_policy(
        directory.path().join("events.sqlite3"),
        CheckpointStoragePolicy::Incremental,
    )
    .unwrap();
    save(&log, "checkpoint/v1", &snapshot(0));
    for commit in [false, true] {
        log.begin_batch().unwrap();
        log.clone().append(
            TimestampMs::new(1),
            &CorrelationId::new("atomic-delta").unwrap(),
            None,
            EventPayload::ExecutionGroupBlocked {
                group_id: domain::ExecutionGroupId::new("group").unwrap(),
                task_ref: domain::TaskRef::new(
                    domain::MissionId::new("mission").unwrap(),
                    domain::TaskId::new("task").unwrap(),
                ),
                reason: "retained physical ambiguity".into(),
            },
        );
        log.save_checkpoint("checkpoint/v1", &snapshot(1)).unwrap();
        if commit {
            log.commit_batch().unwrap();
        } else {
            log.rollback_batch().unwrap();
        }
        assert_eq!(
            log.load_checkpoint().unwrap().unwrap().event_sequence,
            u64::from(commit)
        );
        assert_eq!(log.latest_sequence().unwrap(), u64::from(commit));
    }
    assert_eq!(log.events().unwrap()[0].event_id, "event-1");
}

/// Compaction failure cannot publish a new baseline, erase its predecessor or retain a candidate cache.
#[test]
fn compaction_sql_failure_restores_prior_chain() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("events.sqlite3");
    let log =
        SqliteEventLog::open_with_checkpoint_policy(&path, CheckpointStoragePolicy::Incremental)
            .unwrap();
    save(&log, "checkpoint/v1", &snapshot(0));
    save(&log, "checkpoint/v1", &snapshot(1));
    let before = log.load_checkpoint().unwrap().unwrap();
    let sql = Connection::open(path).unwrap();
    sql.execute_batch("CREATE TRIGGER reject_compaction BEFORE DELETE ON controller_checkpoint_deltas BEGIN SELECT RAISE(ABORT, 'compaction failure'); END").unwrap();
    log.begin_batch().unwrap();
    assert!(log.save_checkpoint("checkpoint/v2", &snapshot(2)).is_err());
    log.rollback_batch().unwrap();
    assert_eq!(log.load_checkpoint().unwrap().unwrap(), before);
    sql.execute_batch("DROP TRIGGER reject_compaction").unwrap();
    save(&log, "checkpoint/v1", &snapshot(3));
    assert_eq!(
        log.load_checkpoint().unwrap().unwrap().checkpoint_json,
        snapshot(3)
    );
}

/// Long same-event chains compact within bounds and every intermediate result remains exactly readable.
#[test]
fn bounded_chain_compacts_without_losing_any_complete_result() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("events.sqlite3");
    let log =
        SqliteEventLog::open_with_checkpoint_policy(&path, CheckpointStoragePolicy::Incremental)
            .unwrap();
    let sql = Connection::open(path).unwrap();
    let mut full = 0;
    for revision in 0..40 {
        let next = snapshot(revision);
        full += usize::from(!save(&log, "checkpoint/v1", &next).delta);
        assert_eq!(
            log.load_checkpoint().unwrap().unwrap().checkpoint_json,
            next
        );
        assert!(
            sql.query_row(
                "SELECT COUNT(*) FROM controller_checkpoint_deltas",
                [],
                |row| row.get::<_, usize>(0)
            )
            .unwrap()
                <= MAX_DELTAS
        );
    }
    assert!(full >= 2);
}

/// Corruption of identity, sequencing, source bytes or reconstruction instructions fails closed on reopen.
#[test]
fn corrupt_checkpoint_chains_cannot_be_restored() {
    for corruption in [
        "DELETE FROM controller_checkpoint_deltas WHERE revision = 2",
        "UPDATE controller_checkpoint_deltas SET previous_revision = 0",
        "UPDATE controller_checkpoint_deltas SET schema = 'wrong/v1'",
        "UPDATE controller_checkpoint_deltas SET base_digest = 'wrong'",
        "UPDATE controller_checkpoint_deltas SET digest = 'wrong'",
        "UPDATE controller_checkpoint_head SET event_sequence = 99",
        "UPDATE controller_checkpoint_head SET revision = 99",
        "UPDATE controller_checkpoint SET checkpoint_json = checkpoint_json || 'x'",
        "UPDATE controller_checkpoint_deltas SET delta_json = '{\"codec\":\"unknown\",\"length\":0,\"pieces\":[]}'",
        "UPDATE controller_checkpoint_deltas SET delta_json = '{\"codec\":\"roboguide.checkpoint-byte-delta/v1\",\"length\":1,\"pieces\":[{\"kind\":\"copy\",\"offset\":99999999,\"length\":1}]}'",
    ] {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("events.sqlite3");
        let log = SqliteEventLog::open_with_checkpoint_policy(
            &path,
            CheckpointStoragePolicy::Incremental,
        )
        .unwrap();
        save(&log, "checkpoint/v1", &snapshot(0));
        assert!(save(&log, "checkpoint/v1", &snapshot(1)).delta);
        drop(log);
        Connection::open(&path)
            .unwrap()
            .execute_batch(corruption)
            .unwrap();
        assert!(
            SqliteEventLog::read_checkpoint(&path).is_err(),
            "{corruption}"
        );
        assert!(SqliteEventLog::open(&path).is_err(), "{corruption}");
    }
}

/// Sparse changes at several positions exercise shifted middle copies as well as exact prefix/suffix reuse.
#[test]
fn multiple_changed_fields_keep_exact_middle_reconstruction() {
    let directory = tempfile::tempdir().unwrap();
    let log = SqliteEventLog::open_with_checkpoint_policy(
        directory.path().join("events.sqlite3"),
        CheckpointStoragePolicy::Incremental,
    )
    .unwrap();
    let original = snapshot(1);
    save(&log, "checkpoint/v1", &original);
    let mut value: serde_json::Value = serde_json::from_str(&original).unwrap();
    value["records"][5]["revision"] = serde_json::json!(123456);
    value["records"][91]["data"] = serde_json::json!("不同长度的原始来源".repeat(32));
    value["records"][100]["revision"] = serde_json::json!(789);
    let next = value.to_string();
    let stats = save(&log, "checkpoint/v1", &next);
    assert!(stats.delta);
    assert_eq!(
        log.load_checkpoint().unwrap().unwrap().checkpoint_json,
        next
    );
}

/// Ownership transfers into the immutable cache; a later rollback preserves the prior allocation.
#[test]
fn owned_buffer_moves_to_pending_then_recycles_only_after_commit() {
    let dir = tempfile::tempdir().unwrap();
    let log = SqliteEventLog::open(dir.path().join("owned.sqlite3")).unwrap();
    let text = snapshot(10);
    let pointer = text.as_ptr();
    let mut command = ControlCommandJournalEntry::checkpoint("unit", &text, 0);
    command.resulting_state_digest.clear();
    log.begin_batch().unwrap();
    log.save_checkpoint_with_class_binding_digest(
        "unit",
        text,
        command,
        CommandJournalClass::Timer,
    )
    .unwrap();
    assert_eq!(
        log.pending_checkpoint_cache
            .lock()
            .unwrap()
            .as_ref()
            .unwrap()
            .snapshot
            .checkpoint_json
            .as_ptr(),
        pointer
    );
    log.commit_batch().unwrap();
    log.begin_batch().unwrap();
    log.save_checkpoint("unit", &snapshot(11)).unwrap();
    log.rollback_batch().unwrap();
    assert_eq!(
        log.load_checkpoint().unwrap().unwrap().checkpoint_json,
        snapshot(10)
    );
    assert_eq!(log.take_checkpoint_buffer().capacity(), 0);
    save(&log, "unit", &snapshot(12));
    let spare = log.take_checkpoint_buffer();
    assert!(spare.is_empty());
    assert_eq!(spare.as_ptr(), pointer);
}

/// Cached hash state follows exact candidate bytes through growth, shrinkage, rollback and cold reopen.
#[test]
fn journal_prefix_reuse_preserves_exact_state_digest() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("prefix.sqlite3");
    let mut log =
        SqliteEventLog::open_with_checkpoint_policy(&path, CheckpointStoragePolicy::Incremental)
            .unwrap();
    const CHUNK: usize = 64 * 1024;
    let mut current = String::new();
    for (i, (offset, marker, commit)) in [
        (4 * CHUNK, "甲", true),
        (4 * CHUNK, "乙", true),
        (3 * CHUNK, "甲", true),
        (3 * CHUNK, "乙", false),
        (3 * CHUNK + 1, "丙", true),
        (CHUNK - 1, "甲", true),
        (0, "短", true),
        (4 * CHUNK, "甲", true),
        (4 * CHUNK, "乙", true),
    ]
    .into_iter()
    .enumerate()
    {
        let raw = format!("{}{marker}", "a".repeat(offset));
        let mut command = ControlCommandJournalEntry::checkpoint("test/v1", &raw, 0);
        command.command_id = format!("prefix-{i}");
        let expected = std::mem::take(&mut command.resulting_state_digest);
        log.begin_batch().unwrap();
        log.save_checkpoint_with_class_binding_digest(
            "test/v1",
            raw.as_str(),
            command,
            CommandJournalClass::Timer,
        )
        .unwrap();
        if commit {
            log.commit_batch().unwrap();
            assert_eq!(
                log.control_command_journal()
                    .unwrap()
                    .last()
                    .unwrap()
                    .resulting_state_digest,
                expected
            );
            current = raw;
        } else {
            log.rollback_batch().unwrap();
        }
        assert_eq!(
            SqliteEventLog::read_checkpoint(&path)
                .unwrap()
                .unwrap()
                .checkpoint_json,
            current
        );
        if i == 4 {
            drop(log);
            log = SqliteEventLog::open_with_checkpoint_policy(
                &path,
                CheckpointStoragePolicy::Incremental,
            )
            .unwrap();
        }
    }
}
