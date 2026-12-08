//! Durable execution-journal authority operations.

use super::*;

/// Ordered reconnect read supported by the partial index installed in storage::create_schema.
pub(super) const REPLAY_RECORDS_SQL: &str =
    "SELECT execution_id, invocation_content, invocation_digest, workflow_digest,
                    resource_ids, local_handle, cancellation_requested, sequence, status, reason
             FROM execution_authority_v7 WHERE status NOT IN ('completed','failed','cancelled')
             OR controller_acked_sequence < sequence ORDER BY execution_id";

impl ExecutionJournal {
    /// Durably admits one exact Controller-authorized Memory import before local side effects.
    pub fn prepare_memory_import(
        &self,
        import_id: &str,
        command_id: &str,
        identity_digest: &str,
    ) -> Result<PrepareMemoryImport, JournalError> {
        self.prepare_memory_import_continuity(import_id, command_id, identity_digest, None)
    }

    /// Atomically retains original backend identity with an import before any provider side effect.
    pub fn prepare_memory_import_continuity(
        &self,
        import_id: &str,
        command_id: &str,
        identity_digest: &str,
        continuity: Option<&ImportContinuity>,
    ) -> Result<PrepareMemoryImport, JournalError> {
        if import_id.trim().is_empty()
            || command_id.trim().is_empty()
            || identity_digest.trim().is_empty()
        {
            return Err(JournalError::InvalidSpec(
                "Memory import identity fields must not be blank".to_string(),
            ));
        }
        if let Some(evidence) = continuity {
            evidence.validate(import_id, command_id, identity_digest)?;
        }
        let mut connection = self.lock_connection()?;
        let transaction = connection.transaction_with_behavior(TransactionBehavior::Immediate)?;
        if let Some(existing) = load_memory_import(&transaction, import_id)? {
            let outcome = if existing.command_id() == command_id
                && existing.identity_digest() == identity_digest
            {
                PrepareMemoryImport::Existing(existing)
            } else {
                PrepareMemoryImport::Conflict(existing)
            };
            transaction.commit()?;
            return Ok(outcome);
        }
        if let Some(original) = continuity {
            let selector = serde_json::from_str::<serde_json::Value>(
                original.original_invocation["manifest_json"]
                    .as_str()
                    .ok_or_else(|| {
                        JournalError::InvalidSpec("original manifest is absent".into())
                    })?,
            )?["selector"]
                .clone();
            let mut statement = transaction.prepare("SELECT c.evidence_json FROM memory_import_continuity_v7 c JOIN memory_import_authority_v7 i ON i.import_id=c.import_id WHERE i.status IN ('pending','unknown')")?;
            for row in statement.query_map([], |row| row.get::<_, String>(0))? {
                let prior: ImportContinuity = serde_json::from_str(&row?)?;
                let prior_manifest: serde_json::Value = serde_json::from_str(
                    prior.original_invocation["manifest_json"]
                        .as_str()
                        .ok_or_else(|| {
                            JournalError::Corrupt("retained original manifest is absent".into())
                        })?,
                )?;
                let same_consumer =
                    ["mission_id", "group_id", "task_id", "role_id"]
                        .iter()
                        .all(|field| {
                            prior.original_invocation[*field]
                                == original.original_invocation[*field]
                        });
                if (prior.provider_id == original.provider_id || same_consumer)
                    && prior_manifest["selector"] == selector
                {
                    return Err(JournalError::InvalidSpec(
                        "unresolved original consumer/selector fences replacement import IDs/providers"
                            .into(),
                    ));
                }
            }
        }
        transaction.execute(
            "INSERT INTO memory_import_authority_v7(import_id,command_id,identity_digest,status,reason)
             VALUES (?1,?2,?3,'pending','')",
            params![import_id, command_id, identity_digest],
        )?;
        if let Some(evidence) = continuity {
            transaction.execute(
                "INSERT INTO memory_import_continuity_v7(import_id,evidence_json) VALUES (?1,?2)",
                params![import_id, serde_json::to_string(evidence)?],
            )?;
        }
        transaction.commit()?;
        Ok(PrepareMemoryImport::Start)
    }

    /// Persists a selective-import outcome while retaining its exact identity fence.
    pub fn record_memory_import(
        &self,
        import_id: &str,
        command_id: &str,
        identity_digest: &str,
        status: MemoryImportStatus,
        reason: &str,
    ) -> Result<MemoryImportRecord, JournalError> {
        if reason.len() > 4_096 {
            return Err(JournalError::InvalidSpec(
                "Memory import reason exceeds 4096 bytes".to_string(),
            ));
        }
        let mut connection = self.lock_connection()?;
        let transaction = connection.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let existing = load_memory_import(&transaction, import_id)?
            .ok_or_else(|| JournalError::Corrupt("Memory import identity is missing".into()))?;
        if existing.command_id() != command_id || existing.identity_digest() != identity_digest {
            return Err(JournalError::MemoryImportConflict(import_id.to_string()));
        }
        if matches!(
            existing.status(),
            MemoryImportStatus::Completed | MemoryImportStatus::Rejected
        ) && existing.status() != status
        {
            return Err(JournalError::InvalidTransition(
                import_id.to_string(),
                "terminal Memory import outcome cannot change".to_string(),
            ));
        }
        transaction.execute(
            "UPDATE memory_import_authority_v7 SET status = ?2, reason = ?3 WHERE import_id = ?1",
            params![import_id, status.as_str(), reason],
        )?;
        let updated = load_memory_import(&transaction, import_id)?.ok_or_else(|| {
            JournalError::Corrupt("Memory import disappeared after update".into())
        })?;
        transaction.commit()?;
        Ok(updated)
    }

    /// Returns one durable selective-import identity for reconnect replay.
    pub fn memory_import(
        &self,
        import_id: &str,
    ) -> Result<Option<MemoryImportRecord>, JournalError> {
        let connection = self.lock_connection()?;
        load_memory_import(&connection, import_id)
    }

    /// Durably advances the Node's Controller epoch before a replicated command is admitted.
    ///
    /// Epochs are compared lexicographically by `(term, replica_id)`. An equal epoch is
    /// idempotent; an older epoch is rejected without changing any execution journal row.
    pub fn admit_controller_epoch(&self, encoded: &str) -> Result<(), JournalError> {
        if encoded.trim().is_empty() {
            return Ok(());
        }
        let received: ControllerEpoch = serde_json::from_str(encoded)
            .map_err(|error| JournalError::Corrupt(format!("invalid Controller epoch: {error}")))?;
        if received.replica_id == 0 {
            return Err(JournalError::Corrupt(
                "Controller epoch replica_id must be nonzero".to_string(),
            ));
        }
        let mut connection = self.lock_connection()?;
        let transaction = connection.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let current = transaction
            .query_row(
                "SELECT term, replica_id FROM controller_epoch WHERE singleton = 1",
                [],
                |row| Ok((row.get::<_, i64>(0)?, row.get::<_, i64>(1)?)),
            )
            .optional()?;
        if let Some((term, replica_id)) = current {
            let current = ControllerEpoch {
                term: u64::try_from(term).map_err(|_| {
                    JournalError::Corrupt("stored Controller epoch term is negative".into())
                })?,
                replica_id: u64::try_from(replica_id).map_err(|_| {
                    JournalError::Corrupt("stored Controller epoch replica_id is negative".into())
                })?,
            };
            if (received.term, received.replica_id) < (current.term, current.replica_id) {
                transaction.rollback()?;
                return Err(JournalError::StaleControllerEpoch {
                    current: serde_json::to_string(&current)?,
                    received: encoded.to_string(),
                });
            }
            if received == current {
                transaction.commit()?;
                return Ok(());
            }
        }
        let term = i64::try_from(received.term).map_err(|_| {
            JournalError::Corrupt("Controller epoch term exceeds SQLite range".into())
        })?;
        let replica_id = i64::try_from(received.replica_id).map_err(|_| {
            JournalError::Corrupt("Controller epoch replica_id exceeds SQLite range".into())
        })?;
        transaction.execute(
            "INSERT INTO controller_epoch(singleton,term,replica_id) VALUES (1,?1,?2)
             ON CONFLICT(singleton) DO UPDATE SET term=excluded.term, replica_id=excluded.replica_id",
            params![term, replica_id],
        )?;
        transaction.commit()?;
        Ok(())
    }

    /// Opens or creates a journal and fences incomplete dispatches from replay.
    ///
    /// Opening the same database represents a new Node Service process lifetime. Any
    /// `Dispatching` row is durably fenced before replay. Rows without a local handle are either
    /// known pre-dispatch failures or ambiguous calls; rows with a handle are also fenced until a
    /// status fact confirms what happened after the acceptance fact's crash window.
    pub fn open(path: impl AsRef<Path>) -> Result<Self, JournalError> {
        let (path, writer) = acquire_writer(path.as_ref())?;
        let mut connection = Connection::open(path)?;
        configure_connection(&connection)?;
        create_schema(&mut connection)?;
        recover_ambiguous_dispatches(&connection)?;
        Ok(Self {
            connection: Mutex::new(connection),
            _writer: writer,
        })
    }

    /// Commits a new `Dispatching` identity before granting permission to call local execute.
    ///
    /// Repeating the same immutable tuple returns `Existing`; changing invocation bytes,
    /// workflow digest, or committed resources returns `Conflict`. Neither case grants a
    /// second dispatch permission.
    pub fn prepare_dispatch(
        &self,
        execution_id: &str,
        spec: &ExecutionSpec,
    ) -> Result<PrepareDispatch, JournalError> {
        if execution_id.is_empty() {
            return Err(JournalError::InvalidExecutionId);
        }
        let mut connection = self.lock_connection()?;
        let transaction = connection.transaction_with_behavior(TransactionBehavior::Immediate)?;
        if let Some(existing) = load_execution(&transaction, execution_id)? {
            let outcome = if existing.spec == *spec {
                PrepareDispatch::Existing(existing)
            } else {
                PrepareDispatch::Conflict(existing)
            };
            transaction.commit()?;
            return Ok(outcome);
        }
        let resource_ids = serde_json::to_string(&spec.resource_ids)?;
        transaction.execute(
            "INSERT INTO execution_authority_v7 (
                execution_id, invocation_content, invocation_digest, workflow_digest,
                resource_ids, local_handle, cancellation_requested, sequence, status, reason
             ) VALUES (?1, ?2, ?3, ?4, ?5, NULL, 0, 0, 'dispatching', '')",
            params![
                execution_id,
                &spec.invocation_content,
                &spec.invocation_digest,
                &spec.workflow_digest,
                resource_ids,
            ],
        )?;
        let cancelled: bool = transaction.query_row(
            "SELECT EXISTS(SELECT 1 FROM cancellation_intents WHERE execution_id = ?1)",
            [execution_id],
            |row| row.get(0),
        )?;
        if cancelled {
            transaction.execute("UPDATE execution_authority_v7 SET status = 'cancelled', sequence = 1, reason = 'cancelled before local dispatch' WHERE execution_id = ?1", [execution_id])?;
        }
        let record = load_execution(&transaction, execution_id)?.ok_or_else(|| {
            JournalError::Corrupt("new dispatch record could not be read".to_string())
        })?;
        transaction.commit()?;
        Ok(if cancelled {
            PrepareDispatch::Existing(record)
        } else {
            PrepareDispatch::Start(record)
        })
    }

    /// Persists a cancellation tombstone even when Execute has not reached this Node yet.
    pub fn request_cancellation(&self, execution_id: &str) -> Result<(), JournalError> {
        if execution_id.trim().is_empty() {
            return Err(JournalError::InvalidExecutionId);
        }
        let mut connection = self.lock_connection()?;
        let transaction = connection.transaction_with_behavior(TransactionBehavior::Immediate)?;
        transaction.execute(
            "INSERT OR IGNORE INTO cancellation_intents(execution_id) VALUES (?1)",
            [execution_id],
        )?;
        transaction.execute("UPDATE execution_authority_v7 SET status = 'cancelled', sequence = sequence + 1, reason = 'cancelled before local dispatch' WHERE execution_id = ?1 AND status = 'dispatching' AND NOT EXISTS(SELECT 1 FROM local_dispatch_authorizations WHERE execution_id = ?1)", [execution_id])?;
        transaction.commit()?;
        Ok(())
    }

    /// Reports durable cancellation demand without implying Local EAIOS accepted or completed it.
    pub fn cancellation_pending(&self, execution_id: &str) -> Result<bool, JournalError> {
        Ok(self.lock_connection()?.query_row(
            "SELECT EXISTS(SELECT 1 FROM cancellation_intents WHERE execution_id = ?1)",
            [execution_id],
            |row| row.get(0),
        )?)
    }

    /// Reads durable pre-admission cancels, excluding every admitted or dispatch-authorized identity.
    pub fn unadmitted_cancellations(&self) -> Result<Vec<String>, JournalError> {
        let connection = self.lock_connection()?;
        let mut statement = connection.prepare(
            "SELECT c.execution_id FROM cancellation_intents c
             WHERE NOT EXISTS(SELECT 1 FROM execution_authority_v7 e
                              WHERE e.execution_id = c.execution_id)
               AND NOT EXISTS(SELECT 1 FROM local_dispatch_authorizations d
                              WHERE d.execution_id = c.execution_id)
             ORDER BY c.execution_id",
        )?;
        Ok(statement
            .query_map([], |row| row.get(0))?
            .collect::<Result<Vec<String>, _>>()?)
    }

    /// Persists the local handle returned by the single permitted physical dispatch.
    ///
    /// Repeating the same handle is idempotent. A different handle or a handle arriving
    /// after the execution became ambiguous is rejected rather than changing identity.
    pub fn record_local_handle(
        &self,
        execution_id: &str,
        local_handle: &str,
    ) -> Result<JournalExecution, JournalError> {
        if local_handle.is_empty() {
            return Err(JournalError::InvalidLocalHandle);
        }
        let mut connection = self.lock_connection()?;
        let transaction = connection.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let existing = required_execution(&transaction, execution_id)?;
        match existing.local_handle.as_deref() {
            Some(handle) if handle == local_handle => {
                transaction.commit()?;
                return Ok(existing);
            }
            Some(_) => return Err(JournalError::LocalHandleConflict(execution_id.to_string())),
            None if existing.status != JournalStatus::Dispatching => {
                return Err(JournalError::AmbiguousDispatch(execution_id.to_string()));
            }
            None => {}
        }
        transaction.execute(
            "UPDATE execution_authority_v7 SET local_handle = ?2 WHERE execution_id = ?1",
            params![execution_id, local_handle],
        )?;
        let updated = required_execution(&transaction, execution_id)?;
        transaction.commit()?;
        Ok(updated)
    }

    /// Durably marks the exact point after preparation when local dispatch may begin.
    ///
    /// The marker is idempotent and must be written immediately before invoking Local EAIOS. A
    /// restart can then distinguish a known pre-dispatch interruption from an ambiguous call.
    pub fn authorize_local_dispatch(&self, execution_id: &str) -> Result<(), JournalError> {
        let mut connection = self.lock_connection()?;
        let transaction = connection.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let execution = required_execution(&transaction, execution_id)?;
        if execution.status != JournalStatus::Dispatching || execution.local_handle.is_some() {
            return Err(JournalError::InvalidTransition(
                execution_id.to_string(),
                "local dispatch may only be authorized before the first handle is recorded"
                    .to_string(),
            ));
        }
        transaction.execute(
            "INSERT OR IGNORE INTO local_dispatch_authorizations (execution_id) VALUES (?1)",
            [execution_id],
        )?;
        transaction.commit()?;
        Ok(())
    }

    /// Durably records acceptance of a local cancellation request without changing status.
    ///
    /// This operation is idempotent. It deliberately does not synthesize `Cancelled`;
    /// only a later execution fact may establish that terminal business state.
    pub fn record_cancellation_requested(
        &self,
        execution_id: &str,
    ) -> Result<JournalExecution, JournalError> {
        let mut connection = self.lock_connection()?;
        let transaction = connection.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let existing = required_execution(&transaction, execution_id)?;
        if existing.cancellation_requested || existing.status.is_terminal() {
            transaction.commit()?;
            return Ok(existing);
        }
        transaction.execute(
            "UPDATE execution_authority_v7 SET cancellation_requested = 1 WHERE execution_id = ?1",
            [execution_id],
        )?;
        let updated = required_execution(&transaction, execution_id)?;
        transaction.commit()?;
        Ok(updated)
    }

    /// Persists one progressive execution fact with monotonic sequence enforcement.
    ///
    /// An exact duplicate is idempotent. Stale sequences, sequence reuse with different
    /// content, and transitions away from a terminal fact are rejected.
    pub fn record_status(
        &self,
        execution_id: &str,
        sequence: u64,
        status: JournalStatus,
        reason: impl Into<String>,
    ) -> Result<JournalExecution, JournalError> {
        if status == JournalStatus::Dispatching {
            return Err(JournalError::InvalidTransition(
                execution_id.to_string(),
                "Dispatching may only be created by prepare_dispatch".to_string(),
            ));
        }
        let reason = reason.into();
        let sequence_i64 = i64::try_from(sequence).map_err(|_| JournalError::SequenceOverflow)?;
        let mut connection = self.lock_connection()?;
        let transaction = connection.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let existing = required_execution(&transaction, execution_id)?;
        if sequence == existing.sequence && status == existing.status && reason == existing.reason {
            transaction.commit()?;
            return Ok(existing);
        }
        if sequence <= existing.sequence {
            return Err(JournalError::StaleSequence {
                execution_id: execution_id.to_string(),
                current: existing.sequence,
                received: sequence,
            });
        }
        if existing.status.is_terminal() {
            return Err(JournalError::InvalidTransition(
                execution_id.to_string(),
                "terminal execution facts are immutable".to_string(),
            ));
        }
        transaction.execute(
            "UPDATE execution_authority_v7 SET sequence = ?2, status = ?3, reason = ?4
             WHERE execution_id = ?1",
            params![execution_id, sequence_i64, status.as_str(), reason],
        )?;
        let updated = required_execution(&transaction, execution_id)?;
        transaction.commit()?;
        Ok(updated)
    }

    /// Persists one immutable prepared artifact or confirms an exact prior record.
    ///
    /// Reusing a binding or map revision with different bytes, metadata, provenance, or path is
    /// rejected. A new record requires the exact durable preparation fence created before the
    /// mutable source was read; an exact already-stored record remains idempotent after that fence
    /// has been atomically cleared.
    pub fn record_prepared_artifact(
        &self,
        artifact: &PreparedArtifactRecord,
    ) -> Result<PreparedArtifactRecord, JournalError> {
        let frozen_path = artifact.frozen_path.to_str().ok_or_else(|| {
            JournalError::InvalidPreparedArtifact(
                "frozen artifact path must be valid UTF-8".to_string(),
            )
        })?;
        let manifest_json = serde_json::to_string(&artifact.manifest)?;
        let map_id = artifact.manifest.selector().map_id().as_str();
        let revision_id = artifact.manifest.selector().revision_id().as_str();
        let mut connection = self.lock_connection()?;
        let transaction = connection.transaction_with_behavior(TransactionBehavior::Immediate)?;
        required_execution(&transaction, &artifact.producer_execution_id)?;
        if let Some(existing) =
            load_prepared_artifact_by_binding(&transaction, &artifact.binding_id)?
        {
            if existing == *artifact {
                clear_matching_artifact_preparation(&transaction, artifact)?;
                transaction.commit()?;
                return Ok(existing);
            }
            return Err(JournalError::PreparedArtifactConflict(
                artifact.binding_id.clone(),
            ));
        }
        if let Some(existing) =
            load_prepared_artifact_by_selector(&transaction, map_id, revision_id)?
        {
            if existing == *artifact {
                transaction.commit()?;
                return Ok(existing);
            }
            return Err(JournalError::PreparedArtifactConflict(format!(
                "{map_id}/{revision_id}"
            )));
        }
        validate_artifact_preparation_owner(&transaction, artifact)?;
        transaction.execute(
            "INSERT INTO prepared_artifacts (
                binding_id, map_id, revision_id, producer_execution_id, frozen_path, manifest_json
             ) VALUES (?1, ?2, ?3, ?4, ?5, ?6)",
            params![
                &artifact.binding_id,
                map_id,
                revision_id,
                &artifact.producer_execution_id,
                frozen_path,
                manifest_json,
            ],
        )?;
        let stored = load_prepared_artifact_by_binding(&transaction, &artifact.binding_id)?
            .ok_or_else(|| {
                JournalError::Corrupt(
                    "prepared artifact could not be read after insert".to_string(),
                )
            })?;
        clear_matching_artifact_preparation(&transaction, artifact)?;
        transaction.commit()?;
        Ok(stored)
    }

    /// Grants exactly one durable attempt to freeze a mutable output for an execution.
    ///
    /// The first exact execution/binding tuple returns [`PrepareArtifactFreeze::Start`]. Any
    /// repeated call returns `Pending` and therefore cannot authorize a second source read. A
    /// different execution or binding cannot take over an unresolved preparation.
    pub fn prepare_artifact_freeze(
        &self,
        execution_id: &str,
        binding_id: &str,
    ) -> Result<PrepareArtifactFreeze, JournalError> {
        if execution_id.trim().is_empty() || binding_id.trim().is_empty() {
            return Err(JournalError::InvalidPreparedArtifact(
                "artifact preparation identities must be nonblank".to_string(),
            ));
        }
        let mut connection = self.lock_connection()?;
        let transaction = connection.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let execution = required_execution(&transaction, execution_id)?;
        if execution.status.is_terminal() {
            return Err(JournalError::InvalidTransition(
                execution_id.to_string(),
                "terminal execution cannot start artifact preparation".to_string(),
            ));
        }
        if let Some(existing_binding) = load_artifact_preparation(&transaction, execution_id)? {
            if existing_binding == binding_id {
                transaction.commit()?;
                return Ok(PrepareArtifactFreeze::Pending);
            }
            return Err(JournalError::ArtifactPreparationConflict(
                execution_id.to_string(),
            ));
        }
        if let Some(existing_execution) = load_artifact_preparation_owner(&transaction, binding_id)?
        {
            return Err(JournalError::ArtifactPreparationConflict(format!(
                "{binding_id} is owned by {existing_execution}"
            )));
        }
        transaction.execute(
            "INSERT INTO artifact_preparations (execution_id, binding_id) VALUES (?1, ?2)",
            params![execution_id, binding_id],
        )?;
        transaction.commit()?;
        Ok(PrepareArtifactFreeze::Start)
    }

    /// Returns the unresolved output binding whose mutable bytes this execution already read.
    pub fn artifact_preparation(&self, execution_id: &str) -> Result<Option<String>, JournalError> {
        let connection = self.lock_connection()?;
        load_artifact_preparation(&connection, execution_id)
    }

    /// Loads the immutable artifact prepared for one static output binding.
    pub fn prepared_artifact(
        &self,
        binding_id: &str,
    ) -> Result<Option<PreparedArtifactRecord>, JournalError> {
        let connection = self.lock_connection()?;
        load_prepared_artifact_by_binding(&connection, binding_id)
    }

    /// Durably marks artifact-only finalization before the first possible remote write.
    ///
    /// An exact repeated marker is idempotent. A different action for the same execution is an
    /// identity conflict and is never silently replaced.
    pub fn prepare_artifact_finalization(
        &self,
        execution_id: &str,
        kind: ArtifactFinalizationKind,
    ) -> Result<(), JournalError> {
        let mut connection = self.lock_connection()?;
        let transaction = connection.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let execution = required_execution(&transaction, execution_id)?;
        if execution.status.is_terminal() {
            return Err(JournalError::InvalidTransition(
                execution_id.to_string(),
                "terminal execution cannot start artifact finalization".to_string(),
            ));
        }
        let existing = transaction
            .query_row(
                "SELECT kind FROM artifact_finalizations WHERE execution_id = ?1",
                [execution_id],
                |row| row.get::<_, String>(0),
            )
            .optional()?;
        if let Some(existing) = existing {
            if ArtifactFinalizationKind::parse(&existing)? == kind {
                transaction.commit()?;
                return Ok(());
            }
            return Err(JournalError::ArtifactFinalizationConflict(
                execution_id.to_string(),
            ));
        }
        transaction.execute(
            "INSERT INTO artifact_finalizations (execution_id, kind) VALUES (?1, ?2)",
            params![execution_id, kind.as_str()],
        )?;
        transaction.commit()?;
        Ok(())
    }

    /// Returns pending artifact-only finalization for an execution, when present.
    pub fn artifact_finalization(
        &self,
        execution_id: &str,
    ) -> Result<Option<ArtifactFinalizationKind>, JournalError> {
        let connection = self.lock_connection()?;
        connection
            .query_row(
                "SELECT kind FROM artifact_finalizations WHERE execution_id = ?1",
                [execution_id],
                |row| row.get::<_, String>(0),
            )
            .optional()?
            .map(|value| ArtifactFinalizationKind::parse(&value))
            .transpose()
    }

    /// Persists the exact strong localization evidence before any remote delivery attempt.
    ///
    /// Evidence must match the durable canonical invocation, local node and attempt, and staged
    /// artifact manifest. The execution must already be fenced for Verify finalization. Exact
    /// repetition is idempotent; different evidence for the same execution is an identity conflict.
    pub fn prepare_localization_evidence(
        &self,
        execution_id: &str,
        local_node_id: &NodeId,
        manifest: &MapArtifactManifest,
        evidence: &LocalizationVerificationEvidence,
    ) -> Result<(), JournalError> {
        let mut connection = self.lock_connection()?;
        let transaction = connection.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let execution = required_execution(&transaction, execution_id)?;
        validate_localization_evidence_binding(&execution, local_node_id, manifest, evidence)?;
        let finalization = transaction
            .query_row(
                "SELECT kind FROM artifact_finalizations WHERE execution_id = ?1",
                [execution_id],
                |row| row.get::<_, String>(0),
            )
            .optional()?;
        if finalization.as_deref() != Some(ArtifactFinalizationKind::Verify.as_str()) {
            return Err(JournalError::InvalidTransition(
                execution_id.to_string(),
                "strong localization evidence requires pending Verify finalization".to_string(),
            ));
        }
        let encoded = serde_json::to_string(evidence)?;
        let existing = transaction
            .query_row(
                "SELECT evidence_json FROM localization_evidence WHERE execution_id = ?1",
                [execution_id],
                |row| row.get::<_, String>(0),
            )
            .optional()?;
        if let Some(existing) = existing {
            if existing == encoded {
                transaction.commit()?;
                return Ok(());
            }
            return Err(JournalError::LocalizationEvidenceConflict(
                execution_id.to_string(),
            ));
        }
        transaction.execute(
            "INSERT INTO localization_evidence (execution_id, evidence_json) VALUES (?1, ?2)",
            params![execution_id, encoded],
        )?;
        transaction.commit()?;
        Ok(())
    }

    /// Loads durable strong localization evidence for exact finalization retry.
    pub fn localization_evidence(
        &self,
        execution_id: &str,
    ) -> Result<Option<LocalizationVerificationEvidence>, JournalError> {
        let connection = self.lock_connection()?;
        connection
            .query_row(
                "SELECT evidence_json FROM localization_evidence WHERE execution_id = ?1",
                [execution_id],
                |row| row.get::<_, String>(0),
            )
            .optional()?
            .map(|encoded| serde_json::from_str(&encoded).map_err(JournalError::from))
            .transpose()
    }

    /// Clears a completed or deterministically failed artifact finalization marker.
    pub fn clear_artifact_finalization(&self, execution_id: &str) -> Result<(), JournalError> {
        let connection = self.lock_connection()?;
        connection.execute(
            "DELETE FROM artifact_finalizations WHERE execution_id = ?1",
            [execution_id],
        )?;
        Ok(())
    }

    /// Reads one execution identity and latest state.
    pub fn get(&self, execution_id: &str) -> Result<Option<JournalExecution>, JournalError> {
        let connection = self.lock_connection()?;
        load_execution(&connection, execution_id)
    }

    /// Reads bounded current capacity holders; uncertain and cancellation-pending attempts remain included.
    pub(crate) fn capacity_records(&self) -> Result<Vec<JournalExecution>, JournalError> {
        let records = self.query_records("SELECT execution_id, invocation_content, invocation_digest, workflow_digest, resource_ids, local_handle, cancellation_requested, sequence, status, reason FROM execution_authority_v7 WHERE status NOT IN ('completed','failed','cancelled') ORDER BY execution_id LIMIT 16385")?;
        if records.len() > 16384 {
            return Err(JournalError::Corrupt(
                "live resource capacity record bound exceeded".into(),
            ));
        }
        Ok(records)
    }

    /// Records delivery of this exact terminal fact without modifying execution identity or status.
    pub(crate) fn acknowledge_terminal(
        &self,
        execution_id: &str,
        sequence: u64,
        status: JournalStatus,
    ) -> Result<(), JournalError> {
        if status.is_terminal() {
            let sequence = i64::try_from(sequence).map_err(|_| JournalError::SequenceOverflow)?;
            self.lock_connection()?.execute(
                "UPDATE execution_authority_v7 SET controller_acked_sequence=?2
                 WHERE execution_id=?1 AND sequence=?2 AND status=?3 AND controller_acked_sequence<?2",
                params![execution_id, sequence, status.as_str()],
            )?;
        }
        Ok(())
    }

    /// Returns active executions and terminal facts still awaiting Controller commit, in stable order.
    pub fn replay_records(&self) -> Result<Vec<JournalExecution>, JournalError> {
        self.query_records(REPLAY_RECORDS_SQL)
    }

    /// Reads a bounded live producer set without reviving terminal execution history.
    pub(crate) fn live_memory_export_records(&self) -> Result<Vec<JournalExecution>, JournalError> {
        let records = self.query_records(
            "SELECT execution_id, invocation_content, invocation_digest, workflow_digest,
                    resource_ids, local_handle, cancellation_requested, sequence, status, reason
             FROM execution_authority_v7 WHERE status IN ('accepted','running')
             AND cancellation_requested=0 ORDER BY execution_id LIMIT 1025",
        )?;
        if records.len() > 1024 {
            return Err(JournalError::InvalidSpec(
                "live Memory producer record bound exceeded".into(),
            ));
        }
        Ok(records)
    }

    /// Returns terminal business facts in stable execution-ID order for reconnect replay.
    pub fn terminal_records(&self) -> Result<Vec<JournalExecution>, JournalError> {
        self.query_records(
            "SELECT execution_id, invocation_content, invocation_digest, workflow_digest,
                    resource_ids, local_handle, cancellation_requested, sequence, status, reason
             FROM execution_authority_v7
             WHERE status IN ('completed', 'failed', 'cancelled')
             ORDER BY execution_id",
        )
    }

    /// Executes a stable record query and decodes all rows before releasing the connection.
    pub(super) fn query_records(&self, sql: &str) -> Result<Vec<JournalExecution>, JournalError> {
        let connection = self.lock_connection()?;
        let mut statement = connection.prepare(sql)?;
        let rows = statement.query_map([], record_from_row)?;
        rows.collect::<Result<Vec<_>, _>>()
            .map_err(JournalError::from)
    }

    /// Locks the process-local connection or reports poisoned shared state.
    pub(super) fn lock_connection(&self) -> Result<MutexGuard<'_, Connection>, JournalError> {
        self.connection.lock().map_err(|_| JournalError::Poisoned)
    }
}

/// Resolves one real database and locks both its canonical sibling and inode before any SQL.
fn acquire_writer(path: &Path) -> Result<(PathBuf, JournalWriterLease), JournalError> {
    let acquire = || -> std::io::Result<(PathBuf, JournalWriterLease)> {
        let path = if path.exists() {
            path.canonicalize()?
        } else {
            let parent = path
                .parent()
                .filter(|value| !value.as_os_str().is_empty())
                .unwrap_or_else(|| Path::new("."));
            parent.canonicalize()?.join(
                path.file_name()
                    .ok_or_else(|| std::io::Error::other("journal database must name a file"))?,
            )
        };
        let mut name = path.as_os_str().to_os_string();
        name.push(".writer.lock");
        let mut options = std::fs::OpenOptions::new();
        options.read(true).write(true).create(true).truncate(false);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.custom_flags(libc::O_NOFOLLOW);
        }
        let lock = options.open(PathBuf::from(name))?;
        if !lock.metadata()?.is_file() {
            return Err(std::io::Error::other(
                "journal lease must be a regular file",
            ));
        }
        lock.try_lock().map_err(std::io::Error::other)?;
        let database = options.open(&path)?;
        if !database.metadata()?.is_file() {
            return Err(std::io::Error::other(
                "journal database must be a regular file",
            ));
        }
        database.try_lock().map_err(std::io::Error::other)?;
        Ok((path, JournalWriterLease { lock, database }))
    };
    acquire().map_err(|source| JournalError::WriterLease {
        path: path.to_path_buf(),
        source,
    })
}
