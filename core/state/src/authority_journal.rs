//! Transactional command evidence shared by checkpoint, replication and recovery validation.

use super::*;

/// Reads one complete command row using the stable SQL projection.
pub(super) fn from_row(row: &rusqlite::Row<'_>) -> rusqlite::Result<ControlCommandJournalEntry> {
    Ok(ControlCommandJournalEntry {
        command_id: row.get(0)?,
        causation_id: row.get(1)?,
        authority_revision: row.get(2)?,
        controller_epoch: row.get(3)?,
        plan_digest: row.get(4)?,
        input_digest: row.get(5)?,
        ownership_digest: row.get(6)?,
        resulting_state_digest: row.get(7)?,
        checkpoint_event_sequence: row.get(8)?,
        checkpoint_schema: row.get(9)?,
    })
}

/// Stable column order for journal reads, including restored replica materialization.
const COLUMNS: &str = "command_id,causation_id,authority_revision,controller_epoch,plan_digest,input_digest,ownership_digest,resulting_state_digest,checkpoint_event_sequence,checkpoint_schema";

/// Returns the current authority revision independently of event count.
pub(super) fn revision(connection: &Connection) -> Result<u64, SqliteEventLogError> {
    Ok(connection.query_row(
        "SELECT COALESCE(MAX(authority_revision),0) FROM control_command_journal",
        [],
        |row| row.get(0),
    )?)
}

/// Reads a bounded transaction delta, with no relationship to possibly unchanged event sequences.
pub(super) fn since(
    connection: &Connection,
    revision: u64,
) -> Result<Vec<ControlCommandJournalEntry>, SqliteEventLogError> {
    let mut statement = connection.prepare(&format!("SELECT {COLUMNS} FROM control_command_journal WHERE authority_revision>?1 ORDER BY authority_revision"))?;
    let rows = statement
        .query_map([revision], from_row)?
        .collect::<Result<Vec<_>, _>>()?;
    Ok(rows)
}

/// Returns an exact existing identity before assigning a new monotonic revision.
pub(super) fn existing(
    connection: &Connection,
    id: &str,
) -> Result<Option<ControlCommandJournalEntry>, SqliteEventLogError> {
    Ok(connection
        .query_row(
            &format!("SELECT {COLUMNS} FROM control_command_journal WHERE command_id=?1"),
            [id],
            from_row,
        )
        .optional()?)
}

/// Inserts only exact command evidence; a conflicting identity cannot overwrite prior acceptance.
pub(super) fn insert(
    connection: &Connection,
    command: &ControlCommandJournalEntry,
) -> Result<(), SqliteEventLogError> {
    if let Some(prior) = existing(connection, &command.command_id)? {
        if &prior != command {
            return Err(SqliteEventLogError::Codec(
                "Control command identity conflicts with durable acceptance".into(),
            ));
        }
        return Ok(());
    }
    connection.execute(
        "INSERT INTO control_command_journal VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10)",
        params![
            command.command_id,
            command.causation_id,
            command.authority_revision,
            command.controller_epoch,
            command.plan_digest,
            command.input_digest,
            command.ownership_digest,
            command.resulting_state_digest,
            command.checkpoint_event_sequence,
            command.checkpoint_schema
        ],
    )?;
    Ok(())
}

/// Validates the exact checkpoint high-water; a legacy store may explicitly have no journal yet.
pub(super) fn validate(
    connection: &Connection,
    checkpoint: Option<&PersistedCheckpoint>,
) -> Result<(), SqliteEventLogError> {
    let head = connection.query_row(&format!("SELECT {COLUMNS} FROM control_command_journal ORDER BY authority_revision DESC LIMIT 1"), [], from_row).optional()?;
    let required: Option<String> = connection
        .query_row(
            "SELECT value FROM event_log_metadata WHERE key='journal_committed_revision'",
            [],
            |row| row.get(0),
        )
        .optional()?;
    match (head, checkpoint) {
        (Some(head), Some(checkpoint)) => {
            head.validate_checkpoint(checkpoint)?;
            if (crate::checkpoint_requires_authority_journal(&checkpoint.schema)
                && required.is_none())
                || required.is_some_and(|revision| revision != head.authority_revision.to_string())
            {
                return Err(SqliteEventLogError::Codec(
                    "Control journal high-water differs from committed revision".into(),
                ));
            }
        }
        (None, Some(checkpoint))
            if required.is_none()
                && !crate::checkpoint_requires_authority_journal(&checkpoint.schema) => {}
        (None, None) if required.is_none() => {}
        _ => {
            return Err(SqliteEventLogError::Codec(
                "Control journal and checkpoint authority are detached".into(),
            ));
        }
    }
    Ok(())
}

/// A process-local midstate bound to the original bytes in the containing immutable snapshot.
pub(super) struct JournalPrefix {
    /// Number of exact input bytes absorbed by this SHA-256 context.
    length: usize,
    /// Journal hash before appending the changing suffix and final SHA-256 padding.
    context: ring::digest::Context,
}

impl JournalPrefix {
    /// Reuses a SHA-256 midstate only after directly comparing the original and candidate bytes.
    pub(super) fn bind(
        previous: Option<&StoredCheckpoint>,
        bytes: &[u8],
    ) -> (String, Option<Arc<Self>>) {
        const CHUNK: usize = 64 * 1024;
        let Some(previous) = previous else {
            return (
                ControlCommandJournalEntry::state_digest_for_bytes(bytes),
                None,
            );
        };
        let length = previous
            .snapshot
            .checkpoint_json
            .as_bytes()
            .as_chunks::<CHUNK>()
            .0
            .iter()
            .zip(bytes.as_chunks::<CHUNK>().0)
            .take_while(|(left, right)| left == right)
            .count()
            * CHUNK;
        if length == 0 {
            return (
                ControlCommandJournalEntry::state_digest_for_bytes(bytes),
                None,
            );
        }
        let cached = previous
            .journal_prefix
            .as_ref()
            .filter(|prefix| prefix.length <= length);
        let prefix = match cached {
            Some(prefix) if prefix.length == length => Arc::clone(prefix),
            _ => {
                let (mut context, offset) = cached.map_or_else(
                    || (ring::digest::Context::new(&ring::digest::SHA256), 0),
                    |prefix| (prefix.context.clone(), prefix.length),
                );
                #[cfg(feature = "bench-checkpoint-bytes")]
                crate::checkpoint_hash_measurement::JOURNAL.fetch_add(
                    (length - offset) as u64,
                    std::sync::atomic::Ordering::Relaxed,
                );
                context.update(&bytes[offset..length]);
                Arc::new(Self { context, length })
            }
        };
        let mut hash = prefix.context.clone();
        #[cfg(feature = "bench-checkpoint-bytes")]
        crate::checkpoint_hash_measurement::JOURNAL.fetch_add(
            (bytes.len() - length) as u64,
            std::sync::atomic::Ordering::Relaxed,
        );
        hash.update(&bytes[length..]);
        (format_state_digest(hash.finish()), Some(prefix))
    }
}

/// Encodes the legacy journal digest exactly as a sha256-prefixed lowercase hex string.
fn format_state_digest(digest: ring::digest::Digest) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(71);
    out.push_str("sha256:");
    for &byte in digest.as_ref() {
        out.push(HEX[(byte >> 4) as usize] as char);
        out.push(HEX[(byte & 15) as usize] as char);
    }
    out
}

impl ControlCommandJournalEntry {
    /// Confirms that the journal head describes these exact authority bytes and codec.
    pub fn validate_checkpoint(
        &self,
        checkpoint: &PersistedCheckpoint,
    ) -> Result<(), SqliteEventLogError> {
        self.validate_checkpoint_parts(
            &checkpoint.schema,
            checkpoint.event_sequence,
            &checkpoint.checkpoint_json,
        )
    }

    /// Computes the canonical `sha256:<hex>` digest of raw checkpoint bytes.
    pub(crate) fn state_digest_for_bytes(bytes: &[u8]) -> String {
        #[cfg(feature = "bench-checkpoint-bytes")]
        crate::checkpoint_hash_measurement::JOURNAL
            .fetch_add((bytes.len()) as u64, std::sync::atomic::Ordering::Relaxed);
        format_state_digest(ring::digest::digest(&ring::digest::SHA256, bytes))
    }

    /// Confirms exact authority bytes and codec without cloning the checkpoint buffer.
    pub(crate) fn validate_checkpoint_parts(
        &self,
        schema: &str,
        event_sequence: u64,
        checkpoint_json: &str,
    ) -> Result<(), SqliteEventLogError> {
        if self.command_id.trim().is_empty()
            || self.input_digest.trim().is_empty()
            || self.checkpoint_schema != schema
            || self.checkpoint_event_sequence != event_sequence
            || self.resulting_state_digest
                != Self::state_digest_for_bytes(checkpoint_json.as_bytes())
        {
            return Err(SqliteEventLogError::Codec(
                "Control journal does not match the complete checkpoint".into(),
            ));
        }
        Ok(())
    }
}
