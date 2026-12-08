//! Transport-neutral quorum acceptance and exact materialized event/checkpoint import.

use super::*;
#[cfg(test)]
#[path = "application_replication/tests.rs"]
mod tests;

/// Versioned exact application batch, independent of Node Protocol and physical lifecycle.
pub const APPLICATION_COMMIT_SCHEMA: &str = "roboguide.application-commit/v2";
/// Explicit original compacted-source snapshot; ordinary incremental validation refuses this codec.
pub const APPLICATION_CONTENT_INITIALIZATION_SCHEMA: &str = "roboguide.application-snapshot/v0.1";

/// Exact transaction candidate requiring one durable quorum decision before local Commit.
#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ApplicationCommitBatch {
    /// Immutable DTO codec identity.
    pub schema: String,
    /// Previously accepted event tail.
    pub previous_event_sequence: u64,
    /// Digest of the preceding complete checkpoint, absent only for empty bootstrap.
    pub previous_checkpoint_digest: Option<String>,
    /// Complete authority target, covering every supplied event.
    pub checkpoint: PersistedCheckpoint,
    /// Exact consecutive immutable event rows accepted by existing application authorities.
    pub events: Vec<PersistedEvent>,
    /// Exact new authority command rows, including changes producing no domain event.
    #[serde(default)]
    pub commands: Vec<ControlCommandJournalEntry>,
}

/// Composition-owned durability port; it grants no Task, matching or resource policy authority.
pub trait ApplicationBatchReplicator: Send + Sync {
    /// Supplies the immutable issuing epoch for audit and restore, independent of Node delivery.
    fn controller_epoch(&self) -> Option<String> {
        None
    }
    /// Identifies the startup-frozen cluster/profile whose acceptance is required.
    fn profile_identity(&self) -> &str;
    /// Requires current epoch and quorum before the caller starts a private write transaction.
    fn assert_write_authority(&self) -> Result<(), String>;
    /// Confirms durable quorum acceptance of the exact validated candidate.
    fn confirm_batch(&self, batch: ApplicationCommitBatch) -> Result<(), String>;
    /// Explicitly negotiates the original complete recovery projection; legacy ports keep v2 semantics.
    fn requires_recovery_projection(&self) -> bool {
        false
    }
    /// Requires an explicit deployment/parent generation before online Archive may change its floor.
    fn supports_coordinated_archive(&self) -> bool {
        false
    }
    /// Returns actual accepted qualified dependencies without relabelling their original owners.
    fn archive_inputs(&self) -> Result<Vec<ArchiveContentKey>, String> {
        Err("replica port does not support coordinated original Archive".into())
    }
    /// Accepts the complete original auxiliary authority beside the unchanged semantic v2 batch.
    /// A port which did not implement the explicit new profile must refuse rather than discard it.
    fn confirm_recovery_batch(
        &self,
        _batch: ApplicationCommitBatch,
        _recovery: ReplicaRecoveryProjection,
    ) -> Result<(), String> {
        Err("replica port has no negotiated complete original recovery profile".into())
    }
}

/// Hashes the complete application identity without coupling it to local storage representation.
pub fn checkpoint_identity(checkpoint: &PersistedCheckpoint) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut hash = ring::digest::Context::new(&ring::digest::SHA256);
    // This hash domain is immutable across DTO versions so old accepted identities remain valid.
    hash.update(b"roboguide.application-commit/v1");
    hash.update(&(checkpoint.schema.len() as u64).to_le_bytes());
    hash.update(checkpoint.schema.as_bytes());
    hash.update(&checkpoint.event_sequence.to_le_bytes());
    hash.update(&(checkpoint.checkpoint_json.len() as u64).to_le_bytes());
    hash.update(checkpoint.checkpoint_json.as_bytes());
    let digest = hash.finish();
    let mut out = String::with_capacity(64);
    for &b in digest.as_ref() {
        out.push(HEX[(b >> 4) as usize] as char);
        out.push(HEX[(b & 0x0f) as usize] as char);
    }
    out
}

impl ApplicationCommitBatch {
    /// Validates only the complete original compacted source, returning its unchanged metadata digest.
    /// The caller must separately prove an empty receiver, negotiated authority, bytes and quorum.
    pub fn validate_content_initialization(
        &self,
        recovery: &ReplicaRecoveryProjection,
    ) -> Result<String, SqliteEventLogError> {
        if self.schema != APPLICATION_CONTENT_INITIALIZATION_SCHEMA
            || self.previous_event_sequence != 0
            || self.previous_checkpoint_digest.is_some()
            || recovery.history_floor()? == 0
            || self.events.len() > 8192
            || self.commands.len() > 8192
            || self
                .commands
                .first()
                .is_none_or(|head| head.authority_revision != 1)
            || self.checkpoint.checkpoint_json.len() > 64 * 1024 * 1024
        {
            return Err(SqliteEventLogError::Codec(
                "initial content snapshot requires its explicit codec, an empty predecessor and complete original compacted source".into(),
            ));
        }
        CompleteReplicaState {
            schema: "roboguide.complete-replica-state/v0.1".into(),
            checkpoint: self.checkpoint.clone(),
            events: self.events.clone(),
            commands: self.commands.clone(),
            recovery: recovery.clone(),
        }
        .identity()
    }

    /// Rejects wrong codecs, unbounded input, discontinuous evidence or an incomplete target.
    pub fn validate(&self) -> Result<(), SqliteEventLogError> {
        if !matches!(
            self.schema.as_str(),
            APPLICATION_COMMIT_SCHEMA | "roboguide.application-commit/v1"
        ) || self.events.len() > 8192
            || self.checkpoint.checkpoint_json.len() > 64 * 1024 * 1024
            || self.checkpoint.schema.trim().is_empty()
            || self
                .previous_event_sequence
                .checked_add(self.events.len() as u64)
                != Some(self.checkpoint.event_sequence)
        {
            return Err(SqliteEventLogError::Codec(
                "invalid application replication batch bounds/tail".into(),
            ));
        }
        for (offset, event) in self.events.iter().enumerate() {
            if event.sequence != self.previous_event_sequence + offset as u64 + 1 {
                return Err(SqliteEventLogError::Codec(
                    "replica batch evidence is not consecutive".into(),
                ));
            }
            validate_persisted_event(event)?;
        }
        if self.schema == "roboguide.application-commit/v1" {
            if !self.commands.is_empty()
                || crate::checkpoint_requires_authority_journal(&self.checkpoint.schema)
            {
                return Err(SqliteEventLogError::Codec(
                    "legacy replica codec cannot hide command authority".into(),
                ));
            }
            return Ok(());
        }
        if self.commands.is_empty()
            && self.previous_checkpoint_digest.as_deref()
                == Some(checkpoint_identity(&self.checkpoint).as_str())
            && self.events.is_empty()
        {
            return Ok(());
        }
        if self.commands.is_empty() || self.commands.len() > 8192 {
            return Err(SqliteEventLogError::Codec(
                "replica batch lacks bounded command authority".into(),
            ));
        }
        for commands in self.commands.windows(2) {
            if commands[0].authority_revision.checked_add(1) != Some(commands[1].authority_revision)
            {
                return Err(SqliteEventLogError::Codec(
                    "replica command revisions are discontinuous".into(),
                ));
            }
        }
        self.commands
            .last()
            .expect("checked nonempty")
            .validate_checkpoint(&self.checkpoint)?;
        Ok(())
    }
}

/// Checks immutable event envelope and typed codec without interpreting its authority semantics.
pub fn validate_persisted_event(event: &PersistedEvent) -> Result<(), SqliteEventLogError> {
    decode_persisted_event(event).map(|_| ())
}

/// Decodes one original envelope once, retaining the same identity and typed-schema validation.
pub(super) fn decode_persisted_event(
    event: &PersistedEvent,
) -> Result<EventRecord, SqliteEventLogError> {
    let event_id = EventId::new(event.event_id.clone())
        .map_err(|error| SqliteEventLogError::Codec(error.to_string()))?;
    let correlation_id = CorrelationId::new(event.correlation_id.clone())
        .map_err(|error| SqliteEventLogError::Codec(error.to_string()))?;
    let causation_id = event
        .causation_id
        .as_ref()
        .map(|cause| EventId::new(cause.clone()))
        .transpose()
        .map_err(|error| SqliteEventLogError::Codec(error.to_string()))?;
    let payload: EventPayload = serde_json::from_str(&event.payload_json)
        .map_err(|error| SqliteEventLogError::Codec(error.to_string()))?;
    validate_payload_schema(&event.payload_schema, &payload)?;
    Ok(EventRecord::new(
        event_id,
        TimestampMs::new(event.timestamp_ms),
        correlation_id,
        causation_id,
        payload,
    ))
}

impl SqliteEventLog {
    /// Returns the current immutable issuing epoch for transaction-bound evidence.
    pub fn issuing_controller_epoch(&self) -> String {
        self.replicator
            .as_ref()
            .and_then(|replicator| replicator.controller_epoch())
            .unwrap_or_else(|| "standalone".into())
    }
    /// Returns the required cluster identity without exposing its network or consensus state.
    pub fn replication_profile(&self) -> Option<&str> {
        self.replicator
            .as_ref()
            .map(|replicator| replicator.profile_identity())
    }
    /// Installs an optional quorum port before the application shares this store or creates authority.
    pub fn with_replicator(mut self, replicator: Arc<dyn ApplicationBatchReplicator>) -> Self {
        if self.catalog_checkpoint_enabled {
            let _ = self.disable_writes(
                "storage v2 requires a standalone writer; replica projection not negotiated",
                false,
            );
        }
        self.replicator = Some(replicator);
        self
    }

    /// Atomically installs already-quorum-accepted history into an inactive materialized Controller store.
    ///
    /// The supervisor holds the existing process writer lease and fences its child before this call.
    /// This never runs Control/Runtime reducers or delivers a command; ordinary startup must validate
    /// the imported application schema and restore all physical ambiguity conservatively.
    pub fn install_replica_view(
        &self,
        events: &[PersistedEvent],
        checkpoint: &PersistedCheckpoint,
    ) -> Result<(), SqliteEventLogError> {
        self.install_replica_view_with_history_floor(events, checkpoint, None)
    }

    /// Installs a checkpoint plus a retained event tail after a verified replication-history anchor.
    ///
    /// The complete checkpoint remains the recovery authority.  A nonzero history floor means
    /// older immutable event rows were compacted and therefore cannot be replayed from this local
    /// copy; subsequent event sequences continue from the checkpoint without being renumbered.
    pub fn install_replica_view_with_history_floor(
        &self,
        events: &[PersistedEvent],
        checkpoint: &PersistedCheckpoint,
        history_floor: Option<u64>,
    ) -> Result<(), SqliteEventLogError> {
        self.install_replica_authority(events, checkpoint, history_floor, &[])
    }

    /// Atomically materializes quorum-accepted command history beside its complete checkpoint.
    pub fn install_replica_authority(
        &self,
        events: &[PersistedEvent],
        checkpoint: &PersistedCheckpoint,
        history_floor: Option<u64>,
        commands: &[ControlCommandJournalEntry],
    ) -> Result<(), SqliteEventLogError> {
        self.install_replica_authority_inner(events, checkpoint, history_floor, commands, None)
    }

    /// Atomically materializes the complete original State/Catalog/Archive projection and authority.
    /// The composition must first drain its original managed writers and supply actual accepted bytes.
    pub fn install_replica_authority_with_recovery(
        &self,
        events: &[PersistedEvent],
        checkpoint: &PersistedCheckpoint,
        commands: &[ControlCommandJournalEntry],
        recovery: &ReplicaRecoveryProjection,
    ) -> Result<(), SqliteEventLogError> {
        let floor = recovery.history_floor()?;
        self.install_replica_authority_inner(
            events,
            checkpoint,
            (floor > 0).then_some(floor),
            commands,
            Some(recovery),
        )
    }

    /// Shares inactive atomic import while refusing hidden modern auxiliary authority on the old path.
    fn install_replica_authority_inner(
        &self,
        events: &[PersistedEvent],
        checkpoint: &PersistedCheckpoint,
        history_floor: Option<u64>,
        commands: &[ControlCommandJournalEntry],
        recovery: Option<&ReplicaRecoveryProjection>,
    ) -> Result<(), SqliteEventLogError> {
        if self.catalog_checkpoint_enabled {
            return Err(SqliteEventLogError::Codec(
                "storage v2 replica materialization is not negotiated".into(),
            ));
        }
        self.require_writes_enabled()?;
        self.ensure_no_open_batch()?;
        if let Some(recovery) = recovery {
            recovery.validate_for(events, checkpoint)?;
        } else if crate::checkpoint_requires_complete_recovery(&checkpoint.schema) {
            return Err(SqliteEventLogError::Codec(
                "modern replica materialization requires its original complete recovery projection"
                    .into(),
            ));
        }
        if self.replicator.is_some()
            || history_floor.is_some_and(|floor| floor > checkpoint.event_sequence)
        {
            return Err(SqliteEventLogError::Codec(
                "replica materialization requires an inactive complete history".into(),
            ));
        }
        let first_sequence = events.first().map_or(0, |event| event.sequence);
        let expected_first = history_floor.map_or(1, |floor| floor.saturating_add(1));
        if !(events.is_empty()
            && ((checkpoint.event_sequence == 0 && history_floor.is_none())
                || history_floor == Some(checkpoint.event_sequence)))
            && (first_sequence != expected_first
                || history_floor.is_none() && checkpoint.event_sequence != events.len() as u64)
        {
            return Err(SqliteEventLogError::Codec(
                "replica view has missing evidence without a valid history floor".into(),
            ));
        }
        for (index, event) in events.iter().enumerate() {
            if event.sequence != expected_first + index as u64
                || event.sequence > checkpoint.event_sequence
            {
                return Err(SqliteEventLogError::Codec(
                    "replica view has missing evidence".into(),
                ));
            }
            validate_persisted_event(event)?;
        }
        let mut connection = self
            .connection
            .lock()
            .map_err(|_| SqliteEventLogError::LockPoisoned)?;
        let transaction = connection.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let previous = checkpoint_store::read(&transaction)?;
        authority_journal::validate(
            &transaction,
            previous.as_ref().map(|stored| stored.snapshot.as_ref()),
        )?;
        let original_commands = authority_journal::since(&transaction, 0)?;
        if !commands.starts_with(&original_commands)
            || previous
                .as_ref()
                .is_some_and(|stored| stored.snapshot.event_sequence > checkpoint.event_sequence)
            || original_commands.last().is_some_and(|old| {
                commands
                    .last()
                    .is_some_and(|new| new.authority_revision == old.authority_revision)
                    && previous
                        .as_ref()
                        .is_some_and(|stored| *stored.snapshot != *checkpoint)
            })
        {
            return Err(SqliteEventLogError::Codec(
                "replica installation cannot discard original commands or regress/fork their checkpoint".into(),
            ));
        }
        if let Some(recovery) = recovery {
            super::replica_recovery::install(&transaction, recovery)?;
        }
        transaction.execute("DELETE FROM control_command_journal", [])?;
        transaction.execute(
            "DELETE FROM event_log_metadata WHERE key='journal_committed_revision'",
            [],
        )?;
        for command in commands {
            authority_journal::insert(&transaction, command)?;
        }
        if let Some(command) = commands.last() {
            command.validate_checkpoint(checkpoint)?;
            transaction.execute("INSERT INTO event_log_metadata(key,value) VALUES ('journal_committed_revision',?1)", [command.authority_revision.to_string()])?;
        }
        authority_journal::validate(&transaction, Some(checkpoint))?;
        transaction.execute(&format!("DELETE FROM {}", self.events_table), [])?;
        transaction.execute("DELETE FROM controller_checkpoint_deltas", [])?;
        transaction.execute("DELETE FROM controller_checkpoint_head", [])?;
        for event in events {
            transaction.execute(&format!("INSERT INTO {}(sequence,event_id,timestamp_ms,correlation_id,causation_id,payload_schema,payload_json)
                VALUES (?1,?2,?3,?4,?5,?6,?7)", self.events_table), params![event.sequence,event.event_id,event.timestamp_ms,event.correlation_id,
                event.causation_id,event.payload_schema,event.payload_json])?;
        }
        transaction.execute("INSERT INTO controller_checkpoint(singleton,event_sequence,schema,checkpoint_json) VALUES (1,?1,?2,?3)
            ON CONFLICT(singleton) DO UPDATE SET event_sequence=excluded.event_sequence,schema=excluded.schema,checkpoint_json=excluded.checkpoint_json",
            params![checkpoint.event_sequence,checkpoint.schema,checkpoint.checkpoint_json])?;
        transaction.execute(
            "INSERT INTO event_log_metadata(key,value) VALUES ('next_event_number',?1)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            [checkpoint.event_sequence.to_string()],
        )?;
        if let Some(floor) = history_floor {
            transaction.execute(
                "INSERT INTO event_log_metadata(key,value) VALUES ('history_floor',?1)
                 ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                [floor.to_string()],
            )?;
        } else {
            transaction.execute(
                "DELETE FROM event_log_metadata WHERE key='history_floor'",
                [],
            )?;
        }
        let imported = checkpoint_store::read(&transaction)?;
        if recovery.is_some() {
            super::catalog_archive::current(&transaction)?;
        }
        transaction.commit()?;
        *self
            .committed_authority_revision
            .lock()
            .map_err(|_| SqliteEventLogError::LockPoisoned)? =
            authority_journal::revision(&connection)?;
        *self
            .next_event_number
            .lock()
            .map_err(|_| SqliteEventLogError::LockPoisoned)? = checkpoint.event_sequence;
        *self
            .checkpoint_cache
            .lock()
            .map_err(|_| SqliteEventLogError::LockPoisoned)? = imported;
        *self
            .pending_checkpoint_cache
            .lock()
            .map_err(|_| SqliteEventLogError::LockPoisoned)? = None;
        *self
            .last_error
            .lock()
            .map_err(|_| SqliteEventLogError::LockPoisoned)? = None;
        Ok(())
    }
}
