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

/// Borrowed prefix fields of `ServerCheckpoint` before `integration_json`.
/// Keep exact field order and omission rules byte-identical to `ServerCheckpoint`.
#[derive(Serialize)]
struct CheckpointHeadView<'a> {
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
}

/// Borrowed suffix fields of `ServerCheckpoint` after `orchestration_json`.
#[derive(Serialize)]
struct CheckpointTailView<'a> {
    /// Independently recorded verdict identities.
    verifier_seen: &'a BTreeSet<(String, String, String)>,
    /// Source identity pinned for verifier restore.
    verifier_source_digest: Option<&'a str>,
}

/// Serializes Integration and Mission orchestration into one versioned durable wrapper.
pub(crate) fn server_checkpoint_json(
    controller: &ControllerState,
) -> Result<String, Box<dyn std::error::Error + Send + Sync>> {
    server_checkpoint_into(controller, String::new())
}

/// Appends the current candidate into exclusively owned scratch space reclaimed after Commit.
pub(crate) fn server_checkpoint_into(
    controller: &ControllerState,
    mut out: String,
) -> Result<String, Box<dyn std::error::Error + Send + Sync>> {
    out.clear();
    let orchestration_escaped = controller
        .orchestrator
        .checkpoint_json_escaped_raw()
        .map_err(|error| format!("orchestration checkpoint failure: {error}"))?
        .get();
    let head = serde_json::to_string(&CheckpointHeadView {
        published_deployments: controller.published_deployments.as_ref(),
        hazards: &controller.hazards,
        federation: &controller.federation,
        runtime_revisions: &controller.runtime_revisions,
        replication_profile: controller.bridge.event_sink().replication_profile(),
        mission_admissions: &controller.mission_admissions,
        memory_preparation: &controller.memory_preparation,
        memory_use: &controller.memory_use,
        memory_handoffs: &controller.memory_handoffs,
        memory_imports: &controller.memory_imports,
        safety_stops: &controller.safety_stops,
        schema: SERVER_CHECKPOINT_SCHEMA,
    })
    .map_err(|error| format!("controller checkpoint wrapper failure: {error}"))?;
    let tail = serde_json::to_string(&CheckpointTailView {
        verifier_seen: &controller.verifier_seen,
        verifier_source_digest: controller.verifier_source_digest.as_deref(),
    })
    .map_err(|error| format!("controller checkpoint wrapper failure: {error}"))?;
    let head_prefix = head
        .strip_suffix('}')
        .ok_or("controller checkpoint wrapper head encoding malformed")?;
    let tail_suffix = tail
        .strip_prefix('{')
        .ok_or("controller checkpoint wrapper tail encoding malformed")?;
    out.reserve(head.len() + orchestration_escaped.len() + tail.len() + 64);
    out.push_str(head_prefix);
    out.push_str(r#","integration_json":"#);
    controller
        .bridge
        .write_checkpoint_json_escaped(INTEGRATION_CHECKPOINT_SCHEMA, &mut out)
        .map_err(|error| format!("integration checkpoint failure: {error}"))?;
    out.reserve(
        r#","orchestration_json":"#.len() + orchestration_escaped.len() + 1 + tail_suffix.len(),
    );
    out.push_str(r#","orchestration_json":"#);
    out.push_str(orchestration_escaped);
    out.push(',');
    out.push_str(tail_suffix);
    #[cfg(all(test, target_os = "linux"))]
    crate::tests::terminal_fields::project(&mut out);
    Ok(out)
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

#[cfg(test)]
mod checkpoint_serialization_tests {
    use super::*;

    #[test]
    fn borrowed_server_checkpoint_and_state_journal_match_owned_serialization() {
        let dir = tempfile::tempdir().unwrap();
        let log = state::SqliteEventLog::open(dir.path().join("persist.sqlite3")).unwrap();
        let mut controller = ControllerState {
            published_deployments: None,
            hazards: application::hazards::HazardState::default(),
            federation: application::federation::FederationState::default(),
            runtime_revisions: BTreeMap::new(),
            mission_admissions: Default::default(),
            memory_preparation: application::memory_preparation::MemoryPreparationState::default(),
            memory_use: application::memory_use::MemoryUseState::default(),
            memory_handoffs: BTreeMap::new(),
            memory_imports: BTreeMap::new(),
            safety_stops: BTreeMap::new(),
            bridge: IntegrationRuntimeBridge::new(
                control::ControlPlane::new(),
                state::InMemorySharedNodeState::new(),
                log,
                integration::GrpcNodeRouter::default(),
            ),
            orchestrator: MissionOrchestrator::new(),
            verifier_seen: BTreeSet::from([(
                "mission-1".to_string(),
                "task-1".to_string(),
                "verdict-1".to_string(),
            )]),
            verifier_artifact_store: None,
            verifier_source_digest: Some("sha256:source".to_string()),
        };
        controller
            .bridge
            .control_mut()
            .register_mission_tenant(domain::MissionId::new("mission-1").unwrap(), "tenant-alpha")
            .unwrap();

        let borrowed = server_checkpoint_json(&controller).unwrap();
        let owned = serde_json::to_string(&ServerCheckpoint {
            published_deployments: controller.published_deployments.clone(),
            hazards: Some(controller.hazards.clone()),
            federation: controller.federation.clone(),
            runtime_revisions: controller.runtime_revisions.clone(),
            replication_profile: controller
                .bridge
                .event_sink()
                .replication_profile()
                .map(str::to_string),
            mission_admissions: (*controller.mission_admissions).clone(),
            memory_preparation: controller.memory_preparation.clone(),
            memory_use: controller.memory_use.clone(),
            memory_handoffs: controller.memory_handoffs.clone(),
            memory_imports: controller.memory_imports.clone(),
            safety_stops: controller.safety_stops.clone(),
            schema: SERVER_CHECKPOINT_SCHEMA.to_string(),
            integration_json: controller
                .bridge
                .checkpoint_json_for_schema(INTEGRATION_CHECKPOINT_SCHEMA)
                .unwrap(),
            orchestration_json: controller.orchestrator.checkpoint_json().unwrap(),
            verifier_seen: controller.verifier_seen.clone(),
            verifier_source_digest: controller.verifier_source_digest.clone(),
        })
        .unwrap();
        assert_eq!(borrowed, owned);

        let from_state = application::control_command_journal_entry_for_state(
            "cmd-parity",
            Some("cause-1".to_string()),
            "sha256:input",
            &controller,
            7,
        )
        .unwrap();
        let from_json = application::control_command_journal_entry_with_digest(
            "cmd-parity",
            Some("cause-1".to_string()),
            "sha256:input",
            &borrowed,
            7,
        );
        assert!(from_state.resulting_state_digest.is_empty());
        assert_eq!(from_state.plan_digest, from_json.plan_digest);
        assert_eq!(from_state.ownership_digest, from_json.ownership_digest);
        assert_eq!(
            from_state.checkpoint_event_sequence,
            from_json.checkpoint_event_sequence
        );
        assert_eq!(from_state.checkpoint_schema, from_json.checkpoint_schema);
    }
}
