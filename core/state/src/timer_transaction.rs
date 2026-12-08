//! Conservative rollback of an actually unchanged original internal transaction.

use super::*;

#[cfg(test)]
#[path = "timer_transaction_tests.rs"]
mod tests;

/// Exact process-local SQL evidence; no serialized flag can recreate this completed-writer witness.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct SqlWitness {
    /// Original connection writes include statements later rolled back.
    pub(super) changes: u64,
    /// External commits remain independent of original local writes.
    data_version: u64,
    /// Own DDL cannot borrow the prior authority snapshot.
    schema_version: u64,
    /// TEMP DDL also fences a trigger created and removed within one writer transaction.
    temp_schema_version: u64,
    /// Explicit storage generation remains independently sampled.
    user_version: u64,
    /// Journal locking cannot change under an unchanged witness.
    journal_mode: String,
}

impl SqlWitness {
    /// Samples original actual counters/headers; callers retain the actual connection and writer.
    pub(super) fn observe(connection: &Connection) -> Result<Self, SqliteEventLogError> {
        Ok(Self {
            changes: connection.total_changes(),
            data_version: connection.query_row("PRAGMA data_version", [], |r| r.get(0))?,
            schema_version: connection.query_row("PRAGMA schema_version", [], |r| r.get(0))?,
            temp_schema_version: connection
                .query_row("PRAGMA temp.schema_version", [], |r| r.get(0))?,
            user_version: connection.query_row("PRAGMA user_version", [], |r| r.get(0))?,
            journal_mode: connection.query_row("PRAGMA journal_mode", [], |r| r.get(0))?,
        })
    }

    /// Returns whether all non-row-count database state indicators remain unchanged.
    pub(super) fn same_metadata_as(&self, other: &Self) -> bool {
        self.data_version == other.data_version
            && self.schema_version == other.schema_version
            && self.temp_schema_version == other.temp_schema_version
            && self.user_version == other.user_version
            && self.journal_mode == other.journal_mode
    }
}

/// Returns true only when neither main nor temp schema defines any SQLite trigger.
pub(super) fn has_no_triggers(connection: &Connection) -> Result<bool, SqliteEventLogError> {
    let has_trigger: bool = connection.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type = 'trigger')
             OR EXISTS(SELECT 1 FROM sqlite_temp_master WHERE type = 'trigger')",
        [],
        |row| row.get(0),
    )?;
    Ok(!has_trigger)
}

/// Strict per-batch proof state for preserving an already-verified incremental delta chain.
pub(super) struct BatchCleanState {
    /// Exact SQL witness observed immediately after BEGIN IMMEDIATE.
    pub(super) start: SqlWitness,
    /// Expected connection.total_changes() immediately before each own SQL write in this batch.
    pub(super) expected_changes: u64,
    /// Every checkpoint continued a verified same-schema chain with exactly accounted row writes.
    pub(super) continuation: bool,
    /// Becomes true once at least one checkpoint write succeeds in this batch.
    pub(super) wrote_checkpoint: bool,
}

/// The writer's original commit counters and whether the stored bytes at that point were verified.
/// A commit alone cannot prove that a SQL trigger left the intended checkpoint and journal intact.
pub(super) struct CommittedSqlWitness {
    /// Observed inside the original transaction before unlocking the SQLite writer.
    pub(super) sql: SqlWitness,
    /// Set only by a full checkpoint reread or a strictly trigger-free clean incremental chain continuation.
    verified: bool,
}

impl CommittedSqlWitness {
    /// Constructs an already-verified witness for a strictly trigger-free incremental delta continuation.
    pub(super) fn verified(sql: SqlWitness) -> Self {
        Self {
            sql,
            verified: true,
        }
    }

    /// Returns whether stored checkpoint and journal bytes are already verified at `self.sql`.
    pub(super) fn is_verified(&self) -> bool {
        self.verified
    }
}

impl From<SqlWitness> for CommittedSqlWitness {
    fn from(sql: SqlWitness) -> Self {
        Self {
            sql,
            verified: false,
        }
    }
}

impl SqliteEventLog {
    /// Validates storage under an IMMEDIATE transaction. True means it matches an original
    /// in-process commit. A cold read or foreign write cannot grant timer elision.
    pub(super) fn verify_committed_checkpoint(
        &self,
        connection: &Connection,
    ) -> Result<bool, SqliteEventLogError> {
        let observed = SqlWitness::observe(connection)?;
        let mut witness = self
            .committed_sql_witness
            .lock()
            .map_err(|_| SqliteEventLogError::LockPoisoned)?;
        let current = witness.as_mut().filter(|w| w.sql == observed);
        if current.as_ref().is_some_and(|w| w.verified) {
            return Ok(true);
        }
        let actual = checkpoint_store::read(connection)?;
        let snapshot = actual.as_ref().map(|stored| stored.snapshot.as_ref());
        authority_journal::validate(connection, snapshot)?;
        let cached = self
            .checkpoint_cache
            .lock()
            .map_err(|_| SqliteEventLogError::LockPoisoned)?;
        if snapshot != cached.as_ref().map(|stored| stored.snapshot.as_ref()) {
            return Err(SqliteEventLogError::Codec(
                "stored checkpoint differs from committed cache".into(),
            ));
        }
        if let Some(current) = current {
            current.verified = true;
            return Ok(true);
        }
        Ok(false)
    }

    /// Rolls back only an untouched real batch with the exact original committed checkpoint.
    /// Callers retain the original application writer; external commands must keep their journals.
    /// False leaves the original transaction open for normal checkpoint/command/Commit handling.
    pub fn rollback_unchanged_internal_batch(
        &self,
        schema: &str,
        checkpoint_json: &str,
    ) -> Result<bool, SqliteEventLogError> {
        self.require_writes_enabled()?;
        self.observe_write_result(
            self.rollback_unchanged_internal_batch_inner(schema, checkpoint_json),
        )
    }

    /// Checks actual SQL changes, events, pending writes and original raw checkpoint before rollback.
    fn rollback_unchanged_internal_batch_inner(
        &self,
        schema: &str,
        checkpoint_json: &str,
    ) -> Result<bool, SqliteEventLogError> {
        let mut batch = self
            .batch_start_number
            .lock()
            .map_err(|_| SqliteEventLogError::LockPoisoned)?;
        let start = batch.ok_or_else(|| {
            SqliteEventLogError::Codec(
                "unchanged internal check requires an open original batch".into(),
            )
        })?;
        let mut changes = self
            .batch_start_changes
            .lock()
            .map_err(|_| SqliteEventLogError::LockPoisoned)?;
        let Some(original_changes) = *changes else {
            return Ok(false);
        };
        let sequence = self
            .next_event_number
            .lock()
            .map_err(|_| SqliteEventLogError::LockPoisoned)?;
        let connection = self
            .connection
            .lock()
            .map_err(|_| SqliteEventLogError::LockPoisoned)?;
        if *sequence != start
            || connection.total_changes() != original_changes
            || self
                .pending_checkpoint_cache
                .lock()
                .map_err(|_| SqliteEventLogError::LockPoisoned)?
                .is_some()
        {
            return Ok(false);
        }
        let previous = self
            .checkpoint_cache
            .lock()
            .map_err(|_| SqliteEventLogError::LockPoisoned)?
            .clone();
        let Some(previous) = previous else {
            // An events-only store must write its first complete checkpoint through normal Commit.
            return Ok(false);
        };
        // The caller's BEGIN IMMEDIATE still holds the writer. No private changes are visible.
        self.require_read_authority()?;
        if !self.verify_committed_checkpoint(&connection)?
            || previous.snapshot.schema != schema
            || previous.snapshot.event_sequence != start
            || previous.snapshot.checkpoint_json != checkpoint_json
        {
            return Ok(false);
        }
        connection.execute_batch("ROLLBACK")?;
        *self
            .batch_clean_state
            .lock()
            .map_err(|_| SqliteEventLogError::LockPoisoned)? = None;
        *changes = None;
        *batch = None;
        Ok(true)
    }
}
