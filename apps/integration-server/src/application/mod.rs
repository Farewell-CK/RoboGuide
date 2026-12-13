//! Durable application transitions split by orchestration responsibility.

mod actor_placement;
pub(crate) mod archive_content;
pub(crate) mod attestation;
pub(crate) mod catalog_retention;
pub(crate) mod coordinated_archive;
mod deployment_document;
mod deployment_feasibility;
pub(crate) mod deployment_management;
mod deployment_operation_admission;
mod deployment_sources;
mod dispatch;
mod fact_batch;
pub(crate) mod federation;
#[cfg(test)]
pub(crate) use fact_batch::fact_is_barrier;
pub(crate) use fact_batch::{NodeFactDriver, collect_fact_batch};
mod initial_operation_assessment;
mod initial_operation_preferences;
mod observation_preferences;
pub(crate) use initial_operation_assessment::unavailable as unavailable_initial_assessment;
mod isolation;
#[cfg(test)]
pub(crate) use isolation::revalidate_mission_resume;
pub(crate) mod actor_takeover;
pub(crate) mod hazards;
pub(crate) mod map_publication;
pub(crate) mod memory_handoff;
pub(crate) mod memory_import;
pub(crate) mod memory_preparation;
pub(crate) mod memory_query;
pub(crate) mod memory_use;
pub(crate) mod memory_use_query;
pub(crate) mod node_identity;
mod outcomes;
pub(crate) mod peer_timeout;
mod persistence;
mod physical_entity_registry;
pub(crate) mod plan_revision;
pub(crate) mod plan_timing;
pub(crate) mod plan_validation;
mod recovery;
pub(crate) mod resource_topology;
pub(crate) mod retention;
pub(crate) mod retention_worker;
pub(crate) mod safety_stop;
pub(crate) mod scoped_maps;
pub(crate) mod semantic_verifier;
pub(crate) mod state_policy;
mod task_verifier;
pub(crate) mod tenant;
mod timer;
mod verifier_source;
mod write_gate;
#[cfg(test)]
pub(crate) use isolation::resume_mission_candidate;
pub(crate) use isolation::resume_mission_candidate_with_policy;
pub(crate) use isolation::{
    flush_unisolated_commands, flush_unisolated_dispatch, run_mission_transition,
    validate_isolation_checkpoint_schema,
};
pub(crate) use write_gate::{
    ApplicationWriteGate, ApplicationWriter, WriteGuard, run_synchronous_transaction,
};

pub(crate) use actor_placement::{
    load_actor_placement_file, validate_actor_placement_coverage,
    validate_restored_actor_placement_coverage,
};
pub(crate) use deployment_feasibility::DeploymentFeasibility;
#[cfg(test)]
pub(crate) use dispatch::{deferred_dispatch, node_accepts_execution_session};
pub(crate) use dispatch::{drive_ready_tasks, drive_rebound_attempts};
pub(crate) use outcomes::{
    apply_pending_cancellation, apply_pending_cancellations, apply_runtime_outcomes,
    close_terminal_mission_coordination,
};
pub(crate) use persistence::{
    open_controller_event_log, server_checkpoint_json, validate_replication_checkpoint,
};
pub(crate) use physical_entity_registry::load_physical_entity_registry_file;
#[cfg(test)]
pub(crate) use recovery::resume_role_recovery;
pub(crate) use recovery::{
    apply_runtime_events, begin_current_ambiguity_recoveries, recovery_view,
    resume_pending_recoveries,
};
pub(crate) use task_verifier::{
    TaskVerifierFeed, apply_task_verifier, validate_restored_verifier_source,
    validate_task_verifier,
};
#[cfg(test)]
pub(crate) use timer::drive_application_timer;
pub(crate) use timer::drive_application_timer_with_clock;

/// Computes canonical `sha256:<hex>` via ring's hardware-accelerated SHA-256 implementation.
pub(crate) fn sha256_prefixed(bytes: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let digest = ring::digest::digest(&ring::digest::SHA256, bytes);
    let mut out = String::with_capacity(7 + 64);
    out.push_str("sha256:");
    for &b in digest.as_ref() {
        out.push(HEX[(b >> 4) as usize] as char);
        out.push(HEX[(b & 0x0f) as usize] as char);
    }
    out
}

/// Builds a checkpoint-bound Control journal row from the actual application mutation input.
pub(crate) fn control_command_journal_entry(
    command_id: impl Into<String>,
    causation_id: Option<String>,
    input: impl AsRef<[u8]>,
    checkpoint_json: &str,
    event_sequence: u64,
) -> state::ControlCommandJournalEntry {
    control_command_journal_entry_with_digest(
        command_id,
        causation_id,
        sha256_prefixed(input.as_ref()),
        checkpoint_json,
        event_sequence,
    )
}

/// Minimal wrapper fields required for control-journal digests without DOM-parsing the full wrapper.
#[derive(serde::Deserialize)]
struct JournalCheckpointFields {
    /// Escaped integration checkpoint JSON.
    integration_json: String,
    /// Escaped orchestration checkpoint JSON.
    orchestration_json: String,
}

/// Borrows only the raw `"control"` slice from `integration_json`, skipping the multi-MB `"runtime"`.
#[derive(serde::Deserialize)]
struct IntegrationControlRaw<'a> {
    /// Raw JSON slice for `integration["control"]`.
    #[serde(borrow)]
    control: &'a serde_json::value::RawValue,
}

/// Extracts only each accepted Mission's `"plan"` value from `orchestration_json`.
#[derive(serde::Deserialize)]
struct MissionPlanOnly {
    /// Canonical Mission plan JSON value.
    plan: serde_json::Value,
}

/// Pure exact-bytes 1-entry cache for `plan_digest(orchestration_json)`.
static LAST_PLAN_DIGEST: std::sync::Mutex<Option<(String, String)>> = std::sync::Mutex::new(None);
/// Pure exact-bytes 1-entry cache for `ownership_digest(integration["control"])`.
static LAST_OWNERSHIP_DIGEST: std::sync::Mutex<Option<(String, String)>> =
    std::sync::Mutex::new(None);

/// Computes the exact `plan_digest` with pure byte-equality memoization across unchanged batches.
fn cached_plan_digest(orchestration_json: &str) -> String {
    if let Ok(guard) = LAST_PLAN_DIGEST.lock()
        && let Some((cached_input, cached_digest)) = guard.as_ref()
        && cached_input == orchestration_json
    {
        return cached_digest.clone();
    }
    let missions: Vec<MissionPlanOnly> =
        serde_json::from_str(orchestration_json).expect("generated orchestration JSON");
    let plans = missions
        .iter()
        .map(|mission| &mission.plan)
        .collect::<Vec<_>>();
    let digest = sha256_prefixed(&serde_json::to_vec(&plans).expect("JSON plans"));
    if let Ok(mut guard) = LAST_PLAN_DIGEST.lock() {
        *guard = Some((orchestration_json.to_string(), digest.clone()));
    }
    digest
}

/// Computes the exact `ownership_digest` with pure byte-equality memoization across unchanged batches.
fn cached_ownership_digest(control_raw: &str) -> String {
    if let Ok(guard) = LAST_OWNERSHIP_DIGEST.lock()
        && let Some((cached_input, cached_digest)) = guard.as_ref()
        && cached_input == control_raw
    {
        return cached_digest.clone();
    }
    let control: serde_json::Value =
        serde_json::from_str(control_raw).expect("generated Control JSON");
    let digest = sha256_prefixed(&serde_json::to_vec(&control).expect("JSON Control snapshot"));
    if let Ok(mut guard) = LAST_OWNERSHIP_DIGEST.lock() {
        *guard = Some((control_raw.to_string(), digest.clone()));
    }
    digest
}

/// Builds a journal row directly from cached Control and Orchestration JSON without re-parsing the wrapper.
/// The caller must pair this with `save_checkpoint_with_class_binding_digest`, which derives `resulting_state_digest`.
pub(crate) fn control_command_journal_entry_for_state(
    command_id: impl Into<String>,
    causation_id: Option<String>,
    input_digest: impl Into<String>,
    controller: &crate::ControllerState,
    event_sequence: u64,
) -> Result<state::ControlCommandJournalEntry, Box<dyn std::error::Error + Send + Sync>> {
    let control_raw = controller
        .bridge
        .control_checkpoint_raw_json()
        .map_err(|error| format!("control checkpoint digest failure: {error}"))?;
    let orchestration_json = controller
        .orchestrator
        .checkpoint_json_str()
        .map_err(|error| format!("orchestration checkpoint digest failure: {error}"))?;
    Ok(state::ControlCommandJournalEntry {
        command_id: command_id.into(),
        causation_id,
        authority_revision: event_sequence,
        controller_epoch: None,
        plan_digest: Some(cached_plan_digest(orchestration_json)),
        input_digest: input_digest.into(),
        ownership_digest: Some(cached_ownership_digest(control_raw)),
        resulting_state_digest: String::new(),
        checkpoint_event_sequence: event_sequence,
        checkpoint_schema: crate::SERVER_CHECKPOINT_SCHEMA.to_string(),
    })
}

/// Builds the same journal row when a caller already computed the canonical input digest.
pub(crate) fn control_command_journal_entry_with_digest(
    command_id: impl Into<String>,
    causation_id: Option<String>,
    input_digest: impl Into<String>,
    checkpoint_json: &str,
    event_sequence: u64,
) -> state::ControlCommandJournalEntry {
    let input_digest = input_digest.into();
    let resulting_state_digest = sha256_prefixed(checkpoint_json.as_bytes());
    let wrapper: JournalCheckpointFields =
        serde_json::from_str(checkpoint_json).expect("server checkpoint is generated JSON");
    let integration: IntegrationControlRaw<'_> =
        serde_json::from_str(&wrapper.integration_json).expect("generated integration JSON");
    let plan_digest = cached_plan_digest(&wrapper.orchestration_json);
    let ownership_digest = cached_ownership_digest(integration.control.get());
    state::ControlCommandJournalEntry {
        command_id: command_id.into(),
        causation_id,
        authority_revision: event_sequence,
        controller_epoch: None,
        plan_digest: Some(plan_digest),
        input_digest,
        ownership_digest: Some(ownership_digest),
        resulting_state_digest,
        checkpoint_event_sequence: event_sequence,
        checkpoint_schema: crate::SERVER_CHECKPOINT_SCHEMA.to_string(),
    }
}

/// Journals every Controller HTTP/startup/localization mutation through the same authority transaction.
pub(crate) fn save_controller_checkpoint(
    log: &state::SqliteEventLog,
    checkpoint: &str,
) -> Result<(), state::SqliteEventLogError> {
    let sequence = log.current_batch_event_sequence()?;
    let digest = sha256_prefixed(checkpoint.as_bytes());
    let command = control_command_journal_entry_with_digest(
        format!("controller:{sequence}:{digest}"),
        None,
        digest,
        checkpoint,
        sequence,
    );
    log.save_checkpoint_with_command(crate::SERVER_CHECKPOINT_SCHEMA, checkpoint, command)
}

/// Checks the original write availability latch before scheduling a timer turn.
pub(crate) fn timer_writer_enabled(log: &state::SqliteEventLog) -> bool {
    log.require_writes_enabled().is_ok()
}

#[cfg(test)]
mod journal_digest_tests {
    use super::*;
    use sha2::{Digest as _, Sha256};

    #[test]
    fn fast_control_journal_digests_match_full_dom_extraction() {
        let make_checkpoint = |plan_rev: u64, control_epoch: u64, state_ts: u64| {
            let integration = serde_json::json!({
                "schema": "roboguide.integration-checkpoint/v1",
                "control": {"epoch": control_epoch, "nodes": ["a", "b"], "nested": {"z": 1, "a": 2}},
                "nodes": [{"id": "a", "ts": state_ts}],
                "state_records": [{"ts": state_ts}],
                "task_satisfaction": [],
                "runtime": {"large_unused": "x".repeat(4096)}
            })
            .to_string();
            let orchestration = serde_json::json!([
                {"group_id": "g1", "plan": {"mission_id": "m1", "rev": plan_rev, "z": 1, "a": 2}},
                {"group_id": "g2", "plan": {"mission_id": "m2", "rev": plan_rev + 1}}
            ])
            .to_string();
            serde_json::json!({
                "schema": crate::SERVER_CHECKPOINT_SCHEMA,
                "integration_json": integration,
                "orchestration_json": orchestration,
                "extra": {"ignored": true}
            })
            .to_string()
        };

        for (plan_rev, control_epoch, state_ts) in
            [(1, 10, 100), (1, 10, 200), (2, 10, 300), (2, 11, 400)]
        {
            let raw = make_checkpoint(plan_rev, control_epoch, state_ts);
            let fast =
                control_command_journal_entry_with_digest("cmd-1", None, "sha256:input", &raw, 42);
            let wrapper: serde_json::Value = serde_json::from_str(&raw).unwrap();
            let integ: serde_json::Value =
                serde_json::from_str(wrapper["integration_json"].as_str().unwrap()).unwrap();
            let orch: serde_json::Value =
                serde_json::from_str(wrapper["orchestration_json"].as_str().unwrap()).unwrap();
            let plans: Vec<_> = orch
                .as_array()
                .unwrap()
                .iter()
                .map(|m| m["plan"].clone())
                .collect();
            let expected_plan = format!(
                "sha256:{:x}",
                Sha256::digest(serde_json::to_vec(&plans).unwrap())
            );
            let expected_ownership = format!(
                "sha256:{:x}",
                Sha256::digest(serde_json::to_vec(&integ["control"]).unwrap())
            );
            let expected_state = format!("sha256:{:x}", Sha256::digest(raw.as_bytes()));
            assert_eq!(fast.plan_digest.as_deref(), Some(expected_plan.as_str()));
            assert_eq!(
                fast.ownership_digest.as_deref(),
                Some(expected_ownership.as_str())
            );
            assert_eq!(fast.resulting_state_digest, expected_state);
        }
    }
}
