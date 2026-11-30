//! Controller writer fencing and checkpoint serialization.

use crate::*;

/// Selects an explicit storage generation and moves the actual inode/path leases into the SQL lifetime.
pub(crate) fn open_controller_event_log(
    event_path: &Path,
    policy: state::CheckpointStoragePolicy,
) -> Result<state::SqliteEventLog, Box<dyn std::error::Error>> {
    let format = match std::env::var("ROBOGUIDE_CONTROLLER_STORAGE_SCHEMA").as_deref() {
        Ok("legacy") | Err(std::env::VarError::NotPresent) => {
            state::ControllerStorageFormat::Legacy
        }
        Ok("1") => state::ControllerStorageFormat::V1,
        Ok(version @ ("2" | "3")) => {
            if std::env::vars_os()
                .any(|(key, _)| key.to_string_lossy().starts_with("ROBOGUIDE_REPLICA_"))
            {
                return Err(
                    "storage v2 is standalone; replica recovery projection is not negotiated"
                        .into(),
                );
            }
            if version == "3" {
                state::ControllerStorageFormat::V3
            } else {
                state::ControllerStorageFormat::V2
            }
        }
        _ => return Err("ROBOGUIDE_CONTROLLER_STORAGE_SCHEMA must be legacy, 1, 2 or 3".into()),
    };
    Ok(state::SqliteEventLog::open_controller_with_checkpoint_policy(event_path, policy, format)?)
}

/// Borrowed write view of `ServerCheckpoint`. Keep field order and omission rules byte-identical;
/// the restore-side type remains owned so a restored process cannot depend on the input buffer.
#[derive(Serialize)]
struct CheckpointView<'a> {
    /// Optional deployment authority, omitted on legacy deployments.
    #[serde(skip_serializing_if = "Option::is_none")]
    published_deployments: Option<&'a application::deployment_management::PublishedDeployments>,
    /// The current writer always includes the hazard projection.
    hazards: &'a application::hazards::HazardState,
    /// Original federation participant receipts.
    federation: &'a application::federation::FederationState,
    /// Empty runtime revision history is omitted.
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    runtime_revisions: &'a BTreeMap<String, application::plan_revision::RevisionState>,
    /// Replication profile, or null for standalone storage.
    replication_profile: Option<&'a str>,
    /// Original Mission admission identities and digests.
    mission_admissions: &'a BTreeMap<String, controller_http::MissionAdmission>,
    /// Frozen preparation contexts and receipts.
    memory_preparation: &'a application::memory_preparation::MemoryPreparationState,
    /// Original memory-use grants and fences.
    memory_use: &'a application::memory_use::MemoryUseState,
    /// Stopped-group exchanges.
    memory_handoffs: &'a BTreeMap<String, application::memory_handoff::HandoffRecord>,
    /// Pending selective imports.
    memory_imports: &'a BTreeMap<String, application::memory_import::MemoryImportIntent>,
    /// Exact stop purposes and settlement history.
    safety_stops: &'a BTreeMap<String, application::safety_stop::SafetyStopPurpose>,
    /// Server wrapper version.
    schema: &'a str,
    /// Encoded Integration authority, retained as a JSON string on wire.
    integration_json: &'a str,
    /// Encoded Mission authority, retained as a JSON string on wire.
    orchestration_json: &'a str,
    /// Independently recorded verdict identities.
    verifier_seen: &'a BTreeSet<(String, String, String)>,
    /// Source identity pinned for verifier restore.
    verifier_source_digest: Option<&'a str>,
}

/// Serializes Integration and Mission orchestration into one versioned durable wrapper.
pub(crate) fn server_checkpoint_json(
    controller: &ControllerState,
) -> Result<String, Box<dyn std::error::Error + Send + Sync>> {
    let integration_json = controller
        .bridge
        .checkpoint_json_for_schema(INTEGRATION_CHECKPOINT_SCHEMA)
        .map_err(|error| format!("integration checkpoint failure: {error}"))?;
    let orchestration_json = controller
        .orchestrator
        .checkpoint_json()
        .map_err(|error| format!("orchestration checkpoint failure: {error}"))?;
    serde_json::to_string(&CheckpointView {
        published_deployments: controller.published_deployments.as_ref(),
        federation: &controller.federation,
        replication_profile: controller.bridge.event_sink().replication_profile(),
        mission_admissions: &controller.mission_admissions,
        memory_imports: &controller.memory_imports,
        memory_preparation: &controller.memory_preparation,
        memory_use: &controller.memory_use,
        memory_handoffs: &controller.memory_handoffs,
        runtime_revisions: &controller.runtime_revisions,
        hazards: &controller.hazards,
        safety_stops: &controller.safety_stops,
        schema: SERVER_CHECKPOINT_SCHEMA,
        integration_json: &integration_json,
        orchestration_json: &orchestration_json,
        verifier_seen: &controller.verifier_seen,
        verifier_source_digest: controller.verifier_source_digest.as_deref(),
    })
    .map_err(|error| format!("controller checkpoint wrapper failure: {error}").into())
}

/// Rejects cluster history under standalone/different profiles and legacy wrappers hiding quorum authority.
pub(crate) fn validate_replication_checkpoint(
    saved: &ServerCheckpoint,
    profile: Option<&str>,
) -> Result<(), String> {
    if saved.replication_profile.as_deref() != profile
        || (saved.schema != SERVER_CHECKPOINT_SCHEMA && saved.replication_profile.is_some())
    {
        return Err(
            "controller checkpoint replication profile differs from startup authority".into(),
        );
    }
    Ok(())
}
