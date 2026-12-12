//! Proven Mission-local rollback/hold boundaries; shared and unclassified failures remain fatal.

use crate::*;
use sha2::{Digest as _, Sha256};

/// Converts one typed Orchestration rejection into stable breaker evidence.
fn typed_failure_evidence(
    error: &(dyn std::error::Error + Send + Sync + 'static),
) -> Option<(orchestration::MissionFailureClass, String)> {
    let orchestration = error.downcast_ref::<OrchestrationError>()?;
    let (class, identity) = match orchestration {
        OrchestrationError::InvalidContract(reason) => (
            orchestration::MissionFailureClass::InvalidContract,
            reason.clone(),
        ),
        OrchestrationError::RuntimeContractViolation {
            task_ref,
            violation,
        } => (
            orchestration::MissionFailureClass::RuntimeContractViolation,
            format!("{task_ref}:{violation:?}"),
        ),
        _ => return None,
    };
    Some((
        class,
        format!("sha256:{:x}", Sha256::digest(identity.as_bytes())),
    ))
}

/// Revalidates trusted authority before any local-error classification or explicit continuation.
pub(crate) fn validate_isolation_authority(
    controller: &ControllerState,
    now: domain::TimestampMs,
) -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
    controller.bridge.control().allocation_snapshot(now)?;
    controller
        .orchestrator
        .validate_control_authority(controller.bridge.control())?;
    controller
        .bridge
        .control()
        .validate_physical_entity_registry_on_restore()?;
    Ok(())
}

/// Runs one exact Mission's derived work with both memory and SQL rollback on conclusive local failure.
pub(crate) fn run_mission_transition(
    controller: &mut ControllerState,
    mission: &domain::MissionId,
    source: orchestration::MissionIsolationSource,
    now: domain::TimestampMs,
    correlation: &domain::CorrelationId,
    events: &mut state::SqliteEventLog,
    operation: impl FnOnce(
        &mut ControllerState,
        &mut state::SqliteEventLog,
    ) -> Result<(), Box<dyn std::error::Error + Send + Sync>>,
) -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
    if controller
        .orchestrator
        .execution(mission)
        .is_some_and(|execution| execution.isolation().is_some())
    {
        return Ok(());
    }
    // Global baselines are validated only when an error is about to be classified as local.
    // A successful transition follows the existing outer transaction validation/commit contract.
    let cloning = StageObservation::start(
        controller.bridge.diagnostics(),
        DiagnosticKind::Other,
        DiagnosticStage::Clone,
        None,
    );
    let mut candidate = controller.clone();
    drop(cloning);
    let result = events
        .clone()
        .with_transition_savepoint(|| operation(&mut candidate, events))?;
    if let Some(error) = events.take_error()? {
        return Err(state::SqliteEventLogError::Codec(format!(
            "Mission transition event sink failed: {error}"
        ))
        .into());
    }
    match result {
        Ok(()) => {
            *controller = candidate;
            Ok(())
        }
        Err(error)
            if matches!(
                error.downcast_ref::<OrchestrationError>(),
                Some(OrchestrationError::InvalidContract(_))
            ) || matches!(
                error.downcast_ref::<OrchestrationError>(),
                Some(OrchestrationError::RuntimeContractViolation { task_ref, .. })
                    if source == orchestration::MissionIsolationSource::TaskOutcome
                        && task_ref.mission_id() == mission
            ) =>
        {
            validate_isolation_authority(controller, now)?;
            let execution = controller
                .orchestrator
                .execution(mission)
                .ok_or("unproven Mission transition scope")?;
            controller
                .bridge
                .control()
                .validate_mission_group_plan(execution.group_id(), execution.plan())?;
            if let Some(OrchestrationError::RuntimeContractViolation {
                task_ref,
                violation,
            }) = error.downcast_ref::<OrchestrationError>()
            {
                if !execution
                    .plan()
                    .task_graph()
                    .tasks()
                    .iter()
                    .any(|task| task.requirement().task_ref() == task_ref)
                {
                    return Err("runtime contract rejection references an unproven Task".into());
                }
                use ports::EventSink;
                events.append(
                    now,
                    correlation,
                    None,
                    domain::EventPayload::MissionExecutionContractRejected {
                        task_ref: task_ref.clone(),
                        violation: violation.clone(),
                    },
                );
            }
            let (failure_class, failure_fingerprint) = typed_failure_evidence(error.as_ref())
                .ok_or("unproven Mission local failure classification")?;
            controller.orchestrator.isolate_execution_with_failure(
                mission,
                source,
                failure_class,
                failure_fingerprint,
                now,
                correlation,
                events,
            )?;
            Ok(())
        }
        Err(error) => Err(error),
    }
}

/// Checks current bound Nodes and exact attempt ownership without inventing stop or retry permission.
pub(crate) fn revalidate_mission_resume(
    controller: &ControllerState,
    mission_id: &domain::MissionId,
    now: domain::TimestampMs,
) -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
    validate_isolation_authority(controller, now)?;
    if super::plan_revision::blocks_mission(controller, mission_id)
        || super::federation::execution::blocks_mission(controller, mission_id)
    {
        return Err("Mission resume cannot bypass its original pending revision intent".into());
    }
    if safety_stop::blocks_release(controller, mission_id) {
        return Err(
            "Mission resume requires confirmed stop evidence for every retained attempt".into(),
        );
    }
    if super::memory_use::blocks_release(controller, mission_id) {
        return Err(
            "Mission resume requires original context and provider revoke acknowledgements".into(),
        );
    }
    let execution = controller
        .orchestrator
        .execution(mission_id)
        .ok_or("unknown Mission")?;
    orchestration::SupportedMechanismProfile::current().validate(execution.plan())?;
    controller.bridge.control().validate_bound_mission_nodes(
        controller.bridge.state(),
        execution.plan(),
        execution.group_id(),
        now,
    )?;
    let group = controller
        .bridge
        .control()
        .group(execution.group_id())
        .ok_or("missing Mission Group")?;
    for task in group.task_executions() {
        for assignment in task.assignments() {
            if let Some(attempt) = controller.bridge.current_task_attempt_id(
                execution.group_id(),
                task.task_ref(),
                assignment.role_id(),
            ) && !controller.bridge.current_attempt_matches_binding(
                execution.group_id(),
                task.task_ref(),
                assignment.role_id(),
                assignment.node_id(),
            ) {
                return Err(
                    format!("current attempt {attempt} differs from retained binding").into(),
                );
            }
        }
    }
    Ok(())
}

/// Clears an exact hold and reconstructs its pending work only on an application-owned private candidate.
#[cfg(test)]
pub(crate) fn resume_mission_candidate(
    controller: &mut ControllerState,
    mission_id: &domain::MissionId,
    generation: u64,
    now: domain::TimestampMs,
    correlation: &domain::CorrelationId,
    events: &mut state::SqliteEventLog,
) -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
    resume_mission_candidate_with_policy(
        controller,
        mission_id,
        generation,
        now,
        correlation,
        events,
        false,
        "local-test",
        "explicit test resume",
    )
}

/// Clears a crash-loop quarantine only when an operator explicitly opts into that action.
#[allow(clippy::too_many_arguments)]
pub(crate) fn resume_mission_candidate_with_policy(
    controller: &mut ControllerState,
    mission_id: &domain::MissionId,
    generation: u64,
    now: domain::TimestampMs,
    correlation: &domain::CorrelationId,
    events: &mut state::SqliteEventLog,
    acknowledge_crash_loop: bool,
    operator_role: &str,
    operator_reason: &str,
) -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
    revalidate_mission_resume(controller, mission_id, now)?;
    if acknowledge_crash_loop {
        controller.orchestrator.clear_crash_loop_quarantine(
            mission_id,
            generation,
            now,
            correlation,
            events,
            operator_role.to_string(),
            operator_reason.to_string(),
        )?;
    }
    controller.orchestrator.resume_isolated_execution(
        mission_id,
        generation,
        now,
        correlation,
        events,
    )?;
    super::outcomes::apply_resumed_outcomes(controller, mission_id, now, correlation, events)?;
    super::dispatch::drive_ready_mission(controller, mission_id, now, correlation, events)?;
    if controller
        .orchestrator
        .execution(mission_id)
        .is_some_and(|execution| execution.isolation().is_some())
    {
        return Err("Mission remains isolated after explicit revalidation".into());
    }
    Ok(())
}

/// Delivers only already-persisted Execute intents allowed by current Orchestration holds.
pub(crate) fn flush_unisolated_dispatch(
    controller: &mut ControllerState,
    clock: &impl Clock,
) -> Result<usize, IntegrationRuntimeError> {
    if !controller.bridge.has_pending_dispatch_intents() {
        return Ok(0);
    }
    let mut held = controller
        .orchestrator
        .mission_ids()
        .into_iter()
        .filter_map(|mission| {
            controller
                .orchestrator
                .execution(&mission)
                .filter(|execution| {
                    execution.isolation().is_some()
                        || super::plan_revision::blocks_mission(controller, &mission)
                        || super::federation::execution::blocks_mission(controller, &mission)
                        || super::memory_handoff::holds_dispatch(controller, execution.group_id())
                        || super::hazards::requires_delivery_check(controller, execution.group_id())
                            && !super::hazards::delivery_permitted(
                                controller,
                                execution.group_id(),
                                clock.now(),
                            )
                        || execution.is_crash_loop_quarantined()
                        || !super::semantic_verifier::delivery_permitted(
                            controller,
                            execution.group_id(),
                        )
                })
                .map(|execution| execution.group_id().clone())
        })
        .collect::<BTreeSet<_>>();
    // A retired configuration remains fenced even after its current Mission hold is cleared.
    for mission in controller.orchestrator.mission_ids() {
        if let Some(execution) = controller.orchestrator.execution(&mission) {
            held.extend(
                execution
                    .plan_revisions()
                    .iter()
                    .map(|version| version.source_group_id.clone()),
            );
        }
    }
    let mut preparations = if controller.memory_preparation.records.is_empty() {
        BTreeMap::new()
    } else {
        super::memory_preparation::ready(controller, clock.now())
    };
    super::memory_handoff::constrain_permits(controller, &mut preparations);
    controller
        .bridge
        .flush_dispatch_outbox_with_memory(clock, &held, &preparations)
}

/// Flushes Cancel independently while a persisted Orchestration hold fences new Execute delivery.
pub(crate) fn flush_unisolated_commands(
    controller: &mut ControllerState,
    clock: &impl Clock,
) -> Result<usize, IntegrationRuntimeError> {
    let dispatch = flush_unisolated_dispatch(controller, clock);
    let cancel = controller
        .bridge
        .flush_cancellation_outbox_with_clock(clock);
    dispatch.and_then(|sent| cancel.map(|cancelled| sent.saturating_add(cancelled)))
}

/// Rejects old wrappers carrying hold/generation fields that an older binary would silently ignore.
pub(crate) fn validate_isolation_checkpoint_schema(saved: &ServerCheckpoint) -> Result<(), String> {
    if saved.schema != SERVER_CHECKPOINT_SCHEMA {
        let integration: serde_json::Value =
            serde_json::from_str(&saved.integration_json).map_err(|error| error.to_string())?;
        if integration["runtime"]["recovery_stops"]
            .as_object()
            .is_some_and(|rows| rows.values().any(|row| row.get("actor_takeover").is_some()))
        {
            return Err(
                "historical Controller wrapper cannot carry scoped Actor takeover stops".into(),
            );
        }
    }
    if saved.schema != SERVER_CHECKPOINT_SCHEMA
        && saved
            .safety_stops
            .values()
            .any(|purpose| purpose.uses_task_settlement_contract())
    {
        return Err(
            "historical wrapper cannot carry task cancellation settlement authority".into(),
        );
    }
    if matches!(
        saved.schema.as_str(),
        SERVER_CHECKPOINT_SCHEMA | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
    ) && saved.hazards.is_none()
    {
        return Err("current wrapper lacks mandatory active hazard history".into());
    }
    if !matches!(
        saved.schema.as_str(),
        SERVER_CHECKPOINT_SCHEMA | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
    ) {
        let integration: serde_json::Value =
            serde_json::from_str(&saved.integration_json).map_err(|error| error.to_string())?;
        let history = integration["control"]["decision_policy_history"].as_object();
        if saved
            .hazards
            .as_ref()
            .is_some_and(application::hazards::HazardState::has_authority)
            || saved
                .runtime_revisions
                .values()
                .any(|state| state.uses_coordination_authority())
            || history.is_some_and(|history| {
                history.values().any(|registry| {
                    matches!(
                        registry["schema_version"].as_str(),
                        Some(
                            "roboguide.decision-policy-registry/v0.3"
                                | "roboguide.decision-policy-registry/v0.4"
                        )
                    )
                })
            })
        {
            return Err(
                "legacy wrapper cannot carry cohort coordination or active hazard authority".into(),
            );
        }
    }
    if matches!(
        saved.schema.as_str(),
        SERVER_CHECKPOINT_SCHEMA
            | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
            | PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA
    ) {
        let integration: serde_json::Value =
            serde_json::from_str(&saved.integration_json).map_err(|error| error.to_string())?;
        let control = integration
            .get("control")
            .and_then(serde_json::Value::as_object)
            .ok_or("current wrapper lacks complete Control authority")?;
        if !control.contains_key("resource_topology_registry")
            || !control.contains_key("resource_topology_history")
        {
            return Err("current wrapper lacks mandatory spatial/calendar reference tables".into());
        }
    }
    if !matches!(
        saved.schema.as_str(),
        SERVER_CHECKPOINT_SCHEMA
            | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
            | PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA
    ) {
        let integration: serde_json::Value =
            serde_json::from_str(&saved.integration_json).map_err(|error| error.to_string())?;
        let control = &integration["control"];
        if !control["resource_topology_registry"].is_null()
            || control["resource_topology_history"]
                .as_object()
                .is_some_and(|history| !history.is_empty())
            || control["reservations"]
                .as_object()
                .is_some_and(|held| held.values().any(|held| !held["topology"].is_null()))
            || control["scheduled_tasks"]
                .as_array()
                .is_some_and(|records| {
                    records.iter().any(|record| {
                        record["topology_recovery_assignments"]
                            .as_object()
                            .is_some_and(|assignments| !assignments.is_empty())
                    })
                })
        {
            return Err("legacy wrapper cannot carry spatial/calendar resource authority".into());
        }
    }
    if !matches!(
        saved.schema.as_str(),
        SERVER_CHECKPOINT_SCHEMA
            | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
            | PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_TOPOLOGY_SERVER_CHECKPOINT_SCHEMA
    ) {
        let integration: serde_json::Value =
            serde_json::from_str(&saved.integration_json).map_err(|error| error.to_string())?;
        let orchestration: serde_json::Value =
            serde_json::from_str(&saved.orchestration_json).map_err(|error| error.to_string())?;
        let preparations =
            serde_json::to_value(&saved.memory_preparation).map_err(|error| error.to_string())?;
        let handoffs =
            serde_json::to_value(&saved.memory_handoffs).map_err(|error| error.to_string())?;
        if saved
            .runtime_revisions
            .values()
            .any(|state| state.uses_scoped_revision_memory_authority())
            || [&integration, &orchestration, &preparations, &handoffs]
                .into_iter()
                .any(contains_scoped_map_authority)
        {
            return Err("legacy wrapper cannot carry scoped typed-map lifecycle authority".into());
        }
    }
    // Wrappers v45-v51 add infrastructure/content/quota authority while retaining exactly the
    // original v45 scoped revision, safety and Memory isolation contract checked by this function.
    // Their independent SQL/checkpoint journals remain subject to their own strict storage gates.
    if !matches!(
        saved.schema.as_str(),
        SERVER_CHECKPOINT_SCHEMA
            | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
            | PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_TOPOLOGY_SERVER_CHECKPOINT_SCHEMA
            | PRE_SCOPED_MAP_SERVER_CHECKPOINT_SCHEMA
            | PRE_CAPACITY_SERVER_CHECKPOINT_SCHEMA
    ) && saved
        .runtime_revisions
        .values()
        .any(|state| state.uses_typed_revision_memory_authority())
    {
        return Err("legacy wrapper cannot carry typed-map revision Memory authority".into());
    }
    let integration: serde_json::Value =
        serde_json::from_str(&saved.integration_json).map_err(|error| error.to_string())?;
    let control = integration
        .get("control")
        .ok_or("Controller wrapper lacks original Control authority")?;
    let ledger = control.get("capacity_ledger");
    let has_capacity_contract = matches!(
        saved.schema.as_str(),
        SERVER_CHECKPOINT_SCHEMA
            | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
            | PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_TOPOLOGY_SERVER_CHECKPOINT_SCHEMA
            | PRE_SCOPED_MAP_SERVER_CHECKPOINT_SCHEMA
    );
    if has_capacity_contract && ledger.is_none() {
        return Err("current wrapper lacks mandatory quantitative capacity ledger".into());
    }
    if !has_capacity_contract {
        let active_ledger = ledger.is_some_and(|ledger| {
            ledger.get("generation").and_then(serde_json::Value::as_u64) != Some(0)
                || ledger
                    .get("allocations")
                    .and_then(serde_json::Value::as_object)
                    .is_none_or(|rows| !rows.is_empty())
        });
        let orchestration: serde_json::Value =
            serde_json::from_str(&saved.orchestration_json).map_err(|error| error.to_string())?;
        if active_ledger
            || contains_capacity_authority(&integration)
            || contains_capacity_authority(&orchestration)
        {
            return Err(
                "legacy wrapper cannot carry quantitative resource or MissionPlan v0.10 authority"
                    .into(),
            );
        }
    }
    let current_isolation_contract = matches!(
        saved.schema.as_str(),
        SERVER_CHECKPOINT_SCHEMA
            | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
            | PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_TOPOLOGY_SERVER_CHECKPOINT_SCHEMA
            | PRE_SCOPED_MAP_SERVER_CHECKPOINT_SCHEMA
            | PRE_CAPACITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_TYPED_REVISION_SERVER_CHECKPOINT_SCHEMA
            | PRE_FEDERATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_UPLOAD_RECOVERY_SERVER_CHECKPOINT_SCHEMA
            | PRE_UPLOAD_RETIREMENT_SERVER_CHECKPOINT_SCHEMA
            | PRE_CATALOG_ADOPTION_SERVER_CHECKPOINT_SCHEMA
            | PRE_ARCHIVE_ABORT_SERVER_CHECKPOINT_SCHEMA
            | PRE_CATALOG_ARCHIVE_SERVER_CHECKPOINT_SCHEMA
            | PRE_ARTIFACT_REFERENCE_SERVER_CHECKPOINT_SCHEMA
            | PRE_QUOTA_POLICY_SERVER_CHECKPOINT_SCHEMA
            | PRE_RESOURCE_COMMIT_SERVER_CHECKPOINT_SCHEMA
    );

    let isolation_schema = if current_isolation_contract {
        SERVER_CHECKPOINT_SCHEMA
    } else {
        saved.schema.as_str()
    };

    if !matches!(
        isolation_schema,
        SERVER_CHECKPOINT_SCHEMA
            | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
            | PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_REVISION_MEMORY_SERVER_CHECKPOINT_SCHEMA
            | PRE_GENERATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_RUNTIME_REVISION_SERVER_CHECKPOINT_SCHEMA
            | PRE_OBSERVABILITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_INTEGRATION_SERVER_CHECKPOINT_SCHEMA
    ) && !saved.memory_handoffs.is_empty()
    {
        return Err("legacy wrapper contains Group Memory handoff authority".into());
    }
    if !matches!(
        isolation_schema,
        SERVER_CHECKPOINT_SCHEMA
            | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
            | PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_REVISION_MEMORY_SERVER_CHECKPOINT_SCHEMA
            | PRE_GENERATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_RUNTIME_REVISION_SERVER_CHECKPOINT_SCHEMA
            | PRE_OBSERVABILITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_INTEGRATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_HANDOFF_SERVER_CHECKPOINT_SCHEMA
    ) && saved
        .memory_use
        .records
        .values()
        .flat_map(|record| record.controls.values())
        .any(|delivery| delivery.reconciliation.is_some())
    {
        return Err("legacy wrapper contains independent Memory use observation authority".into());
    }
    if !matches!(
        isolation_schema,
        SERVER_CHECKPOINT_SCHEMA
            | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
            | PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_REVISION_MEMORY_SERVER_CHECKPOINT_SCHEMA
            | PRE_GENERATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_RUNTIME_REVISION_SERVER_CHECKPOINT_SCHEMA
            | PRE_OBSERVABILITY_SERVER_CHECKPOINT_SCHEMA
    ) && saved
        .safety_stops
        .values()
        .any(|purpose| purpose.uses_process_exit_contract())
    {
        return Err("ambiguous legacy wrapper contains fork process-exit stop authority; explicit source migration required".into());
    }
    if !matches!(
        isolation_schema,
        SERVER_CHECKPOINT_SCHEMA | PRE_REVISION_MEMORY_SERVER_CHECKPOINT_SCHEMA
    ) && saved
        .runtime_revisions
        .values()
        .any(|state| state.uses_generation_authority())
    {
        return Err("legacy wrapper cannot carry runtime generation authority".into());
    }
    if !current_isolation_contract
        && saved
            .runtime_revisions
            .values()
            .any(|state| state.uses_revision_memory_authority())
    {
        return Err("legacy wrapper cannot carry scoped revision Memory authority".into());
    }
    let missions: Vec<serde_json::Value> =
        serde_json::from_str(&saved.orchestration_json).map_err(|error| error.to_string())?;
    let integration: serde_json::Value =
        serde_json::from_str(&saved.integration_json).map_err(|error| error.to_string())?;
    if isolation_schema != SERVER_CHECKPOINT_SCHEMA
        && integration
            .get("control")
            .and_then(|control| control.get("operator_authorization"))
            .is_some_and(|profile| {
                profile["schema_version"] == "roboguide.operator-authorization/v0.3"
                    || profile
                        .get("grants")
                        .and_then(serde_json::Value::as_object)
                        .is_some_and(|grants| {
                            grants.values().any(|grant| grant["role"] == "verifier")
                        })
            })
    {
        return Err("legacy wrapper cannot contain restricted verifier authorization".into());
    }
    if !matches!(
        isolation_schema,
        SERVER_CHECKPOINT_SCHEMA
            | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
            | PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_REVISION_MEMORY_SERVER_CHECKPOINT_SCHEMA
            | PRE_GENERATION_SERVER_CHECKPOINT_SCHEMA
    ) && (!saved.runtime_revisions.is_empty()
        || missions.iter().any(|mission| {
            ["goal_gate", "goal_receipt", "goal_completed_at"]
                .iter()
                .any(|field| mission.get(field).is_some_and(|value| !value.is_null()))
                || mission.get("plan_revisions").is_some_and(|versions| {
                    versions
                        .as_array()
                        .is_none_or(|versions| !versions.is_empty())
                })
        })
        || integration.get("control").is_some_and(|control| {
            ["mission_goal_contracts", "mission_goal_receipts"]
                .iter()
                .any(|field| {
                    control.get(field).is_some_and(|value| {
                        value.as_object().is_none_or(|object| !object.is_empty())
                    })
                })
        })
        || integration
            .get("control")
            .and_then(|control| control.get("groups"))
            .and_then(serde_json::Value::as_array)
            .is_some_and(|groups| {
                groups.iter().any(|group| {
                    group
                        .get("superseded_by")
                        .is_some_and(|value| !value.is_null())
                })
            }))
    {
        return Err(
            "legacy wrapper cannot carry runtime plan revision permission or history".into(),
        );
    }
    if !matches!(
        isolation_schema,
        SERVER_CHECKPOINT_SCHEMA
            | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
            | PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_REVISION_MEMORY_SERVER_CHECKPOINT_SCHEMA
            | PRE_GENERATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_RUNTIME_REVISION_SERVER_CHECKPOINT_SCHEMA
    ) && integration
        .get("control")
        .and_then(|control| control.get("operator_authorization"))
        .is_some_and(|profile| {
            profile["schema_version"] == "roboguide.operator-authorization/v0.2"
                || profile
                    .get("grants")
                    .and_then(serde_json::Value::as_object)
                    .is_some_and(|grants| {
                        grants
                            .values()
                            .any(|grant| grant["role"] == "metrics-reader")
                    })
        })
    {
        return Err("legacy wrapper cannot contain metrics-only authorization authority".into());
    }
    if !matches!(
        isolation_schema,
        SERVER_CHECKPOINT_SCHEMA
            | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
            | PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_REVISION_MEMORY_SERVER_CHECKPOINT_SCHEMA
            | PRE_GENERATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_RUNTIME_REVISION_SERVER_CHECKPOINT_SCHEMA
            | PRE_OBSERVABILITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_INTEGRATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_HANDOFF_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_QUERY_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_RELEASE_SERVER_CHECKPOINT_SCHEMA
    ) && !saved.memory_use.records.is_empty()
    {
        return Err("legacy wrapper contains current Memory use authority".into());
    }
    if !matches!(
        isolation_schema,
        SERVER_CHECKPOINT_SCHEMA
            | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
            | PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_REVISION_MEMORY_SERVER_CHECKPOINT_SCHEMA
            | PRE_GENERATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_RUNTIME_REVISION_SERVER_CHECKPOINT_SCHEMA
            | PRE_OBSERVABILITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_INTEGRATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_HANDOFF_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_QUERY_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_RELEASE_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_USE_SERVER_CHECKPOINT_SCHEMA
            | PRE_TYPED_MEMORY_REPLICA_SERVER_CHECKPOINT_SCHEMA
    ) && !saved.memory_preparation.records.is_empty()
    {
        return Err("legacy wrapper contains pre-execution Memory authority".into());
    }
    if !matches!(
        isolation_schema,
        SERVER_CHECKPOINT_SCHEMA
            | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
            | PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_REVISION_MEMORY_SERVER_CHECKPOINT_SCHEMA
            | PRE_GENERATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_RUNTIME_REVISION_SERVER_CHECKPOINT_SCHEMA
            | PRE_OBSERVABILITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_INTEGRATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_HANDOFF_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_QUERY_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_RELEASE_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_USE_SERVER_CHECKPOINT_SCHEMA
            | PRE_TYPED_MEMORY_REPLICA_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_PREPARATION_SERVER_CHECKPOINT_SCHEMA
    ) && integration.get("control").is_some_and(|control| {
        [
            "memory_authorization_registry",
            "memory_authorization_history",
        ]
        .iter()
        .filter_map(|key| control.get(key))
        .any(contains_typed_map_policy)
    }) {
        return Err("legacy wrapper contains complete typed-map content authority".into());
    }
    if !matches!(
        isolation_schema,
        SERVER_CHECKPOINT_SCHEMA
            | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
            | PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_REVISION_MEMORY_SERVER_CHECKPOINT_SCHEMA
            | PRE_GENERATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_RUNTIME_REVISION_SERVER_CHECKPOINT_SCHEMA
            | PRE_OBSERVABILITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_INTEGRATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_HANDOFF_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_QUERY_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_RELEASE_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_USE_SERVER_CHECKPOINT_SCHEMA
            | PRE_TYPED_MEMORY_REPLICA_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_PREPARATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_TYPED_MAP_POLICY_SERVER_CHECKPOINT_SCHEMA
            | PRE_SPATIAL_PROVIDER_SERVER_CHECKPOINT_SCHEMA
    ) && (integration.get("control").is_some_and(|c| {
        [
            "memory_authorization_registry",
            "artifact_authorization_registry",
        ]
        .iter()
        .any(|k| c.get(k).is_some_and(|v| !v.is_null()))
    }) || saved
        .memory_imports
        .values()
        .any(|i| i.authority.is_some() || i.authorized_by.is_some()))
    {
        return Err("legacy wrapper contains distributed Memory content authority".into());
    }
    if !matches!(
        isolation_schema,
        SERVER_CHECKPOINT_SCHEMA
            | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
            | PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_REVISION_MEMORY_SERVER_CHECKPOINT_SCHEMA
            | PRE_GENERATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_RUNTIME_REVISION_SERVER_CHECKPOINT_SCHEMA
            | PRE_OBSERVABILITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_INTEGRATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_HANDOFF_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_QUERY_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_RELEASE_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_USE_SERVER_CHECKPOINT_SCHEMA
            | PRE_TYPED_MEMORY_REPLICA_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_PREPARATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_TYPED_MAP_POLICY_SERVER_CHECKPOINT_SCHEMA
            | PRE_SPATIAL_PROVIDER_SERVER_CHECKPOINT_SCHEMA
    ) && integration
        .get("control")
        .and_then(|control| control.get("groups"))
        .and_then(serde_json::Value::as_array)
        .is_some_and(|groups| {
            groups.iter().any(|group| {
                group
                    .get("membership_version")
                    .is_some_and(|version| !version.is_null())
            })
        })
    {
        return Err("legacy wrapper contains Group Memory membership authority".into());
    }
    if !matches!(
        isolation_schema,
        SERVER_CHECKPOINT_SCHEMA
            | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
            | PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_REVISION_MEMORY_SERVER_CHECKPOINT_SCHEMA
            | PRE_GENERATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_RUNTIME_REVISION_SERVER_CHECKPOINT_SCHEMA
            | PRE_OBSERVABILITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_INTEGRATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_HANDOFF_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_QUERY_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_RELEASE_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_USE_SERVER_CHECKPOINT_SCHEMA
            | PRE_TYPED_MEMORY_REPLICA_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_PREPARATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_TYPED_MAP_POLICY_SERVER_CHECKPOINT_SCHEMA
            | PRE_SPATIAL_PROVIDER_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_AUTHORITY_SERVER_CHECKPOINT_SCHEMA
    ) && saved
        .memory_imports
        .values()
        .any(|intent| intent.reconciliation.is_some())
    {
        return Err("legacy wrapper contains Memory reconciliation authority".into());
    }
    if !matches!(
        isolation_schema,
        SERVER_CHECKPOINT_SCHEMA
            | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
            | PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_REVISION_MEMORY_SERVER_CHECKPOINT_SCHEMA
            | PRE_GENERATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_RUNTIME_REVISION_SERVER_CHECKPOINT_SCHEMA
            | PRE_OBSERVABILITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_INTEGRATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_HANDOFF_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_QUERY_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_RELEASE_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_USE_SERVER_CHECKPOINT_SCHEMA
            | PRE_TYPED_MEMORY_REPLICA_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_PREPARATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_TYPED_MAP_POLICY_SERVER_CHECKPOINT_SCHEMA
            | PRE_SPATIAL_PROVIDER_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_AUTHORITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_SERVER_CHECKPOINT_SCHEMA
    ) && integration.get("control").is_some_and(|control| {
        control
            .get("decision_policy_registry")
            .is_some_and(|registry| !registry.is_null())
            || control
                .get("semantic_verifier_registry")
                .is_some_and(|registry| !registry.is_null())
            || control
                .get("belief_policy_registry")
                .is_some_and(|registry| !registry.is_null())
            || control
                .get("belief_policy_registry")
                .is_some_and(|registry| !registry.is_null())
            || [
                "semantic_verifier_history",
                "semantic_verifier_receipts",
                "mission_verifier_sources",
                "semantic_verifier_watches",
                "registry_command_receipts",
                "belief_policy_history",
            ]
            .iter()
            .any(|key| {
                control
                    .get(key)
                    .and_then(serde_json::Value::as_object)
                    .is_some_and(|map| !map.is_empty())
            })
            || control
                .get("decision_policy_history")
                .and_then(serde_json::Value::as_object)
                .is_some_and(|history| !history.is_empty())
    }) {
        return Err("legacy wrapper contains State policy authority".into());
    }
    if !matches!(
        isolation_schema,
        SERVER_CHECKPOINT_SCHEMA
            | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
            | PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_REVISION_MEMORY_SERVER_CHECKPOINT_SCHEMA
            | PRE_GENERATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_RUNTIME_REVISION_SERVER_CHECKPOINT_SCHEMA
            | PRE_OBSERVABILITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_INTEGRATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_HANDOFF_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_QUERY_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_RELEASE_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_USE_SERVER_CHECKPOINT_SCHEMA
            | PRE_TYPED_MEMORY_REPLICA_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_PREPARATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_TYPED_MAP_POLICY_SERVER_CHECKPOINT_SCHEMA
            | PRE_SPATIAL_PROVIDER_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_AUTHORITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_SERVER_CHECKPOINT_SCHEMA
            | PRE_POLICY_SERVER_CHECKPOINT_SCHEMA
    ) && integration.get("control").is_some_and(|control| {
        ["node_identity_registry", "operator_authorization"]
            .iter()
            .any(|key| {
                control
                    .get(key)
                    .is_some_and(|authority| !authority.is_null())
            })
            || ["mission_tenants", "tenant_migrations"].iter().any(|key| {
                control
                    .get(key)
                    .and_then(serde_json::Value::as_object)
                    .is_some_and(|authority| !authority.is_empty())
            })
    }) {
        return Err("legacy wrapper contains identity/tenant lifecycle authority".into());
    }
    if !matches!(
        isolation_schema,
        SERVER_CHECKPOINT_SCHEMA
            | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
            | PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_REVISION_MEMORY_SERVER_CHECKPOINT_SCHEMA
            | PRE_GENERATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_RUNTIME_REVISION_SERVER_CHECKPOINT_SCHEMA
            | PRE_OBSERVABILITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_INTEGRATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_HANDOFF_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_QUERY_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_RELEASE_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_USE_SERVER_CHECKPOINT_SCHEMA
            | PRE_TYPED_MEMORY_REPLICA_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_PREPARATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_TYPED_MAP_POLICY_SERVER_CHECKPOINT_SCHEMA
            | PRE_SPATIAL_PROVIDER_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_AUTHORITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_SERVER_CHECKPOINT_SCHEMA
            | PRE_POLICY_SERVER_CHECKPOINT_SCHEMA
            | PRE_IDENTITY_SERVER_CHECKPOINT_SCHEMA
    ) && (missions.iter().any(|mission| {
        mission
            .get("isolation")
            .and_then(|hold| hold.get("source"))
            .and_then(serde_json::Value::as_str)
            == Some("SafetyStop")
    }) || saved
        .safety_stops
        .values()
        .any(|purpose| purpose.is_current_authority()))
    {
        return Err("legacy wrapper contains typed stop authority".into());
    }
    if matches!(
        isolation_schema,
        SERVER_CHECKPOINT_SCHEMA
            | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
            | PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_REVISION_MEMORY_SERVER_CHECKPOINT_SCHEMA
            | PRE_GENERATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_RUNTIME_REVISION_SERVER_CHECKPOINT_SCHEMA
            | PRE_OBSERVABILITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_INTEGRATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_HANDOFF_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_QUERY_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_RELEASE_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_USE_SERVER_CHECKPOINT_SCHEMA
            | PRE_TYPED_MEMORY_REPLICA_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_PREPARATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_TYPED_MAP_POLICY_SERVER_CHECKPOINT_SCHEMA
            | PRE_SPATIAL_PROVIDER_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_AUTHORITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_SERVER_CHECKPOINT_SCHEMA
            | PRE_POLICY_SERVER_CHECKPOINT_SCHEMA
            | PRE_IDENTITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_STOP_AUTHORITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_JOURNAL_SERVER_CHECKPOINT_SCHEMA
    ) {
        if missions.iter().any(|mission| {
            mission.get("failure_state").is_none()
                || mission
                    .get("failure_state")
                    .filter(|failure| !failure.is_null())
                    .is_some_and(|failure| failure.get("recent_failed_at").is_none())
                || mission
                    .get("isolation")
                    .filter(|hold| !hold.is_null())
                    .is_some_and(|hold| {
                        hold.get("failure")
                            .and_then(|failure| failure.get("recent_failed_at"))
                            .is_none()
                    })
        }) {
            return Err("current controller wrapper misses breaker window authority".into());
        }
    } else if missions.iter().any(|mission| {
        mission
            .get("failure_state")
            .and_then(|failure| failure.get("recent_failed_at"))
            .is_some()
            || mission
                .get("isolation")
                .and_then(|hold| hold.get("failure"))
                .and_then(|failure| failure.get("recent_failed_at"))
                .is_some()
    }) {
        return Err("legacy wrapper contains new breaker window authority".into());
    }
    if !matches!(
        isolation_schema,
        SERVER_CHECKPOINT_SCHEMA
            | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
            | PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_REVISION_MEMORY_SERVER_CHECKPOINT_SCHEMA
            | PRE_GENERATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_RUNTIME_REVISION_SERVER_CHECKPOINT_SCHEMA
            | PRE_OBSERVABILITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_INTEGRATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_HANDOFF_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_QUERY_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_RELEASE_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_USE_SERVER_CHECKPOINT_SCHEMA
            | PRE_TYPED_MEMORY_REPLICA_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_PREPARATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_TYPED_MAP_POLICY_SERVER_CHECKPOINT_SCHEMA
            | PRE_SPATIAL_PROVIDER_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_AUTHORITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_SERVER_CHECKPOINT_SCHEMA
            | PRE_POLICY_SERVER_CHECKPOINT_SCHEMA
            | PRE_IDENTITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_STOP_AUTHORITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_JOURNAL_SERVER_CHECKPOINT_SCHEMA
            | PRE_BREAKER_SERVER_CHECKPOINT_SCHEMA
    ) && missions.iter().any(|mission| {
        mission
            .get("failure_state")
            .is_some_and(|failure| !failure.is_null())
            || mission
                .get("isolation")
                .and_then(|hold| hold.get("failure"))
                .is_some()
    }) {
        return Err("pre-breaker wrapper contains typed failure authority".into());
    }
    if matches!(
        isolation_schema,
        SERVER_CHECKPOINT_SCHEMA
            | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
            | PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_REVISION_MEMORY_SERVER_CHECKPOINT_SCHEMA
            | PRE_GENERATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_RUNTIME_REVISION_SERVER_CHECKPOINT_SCHEMA
            | PRE_OBSERVABILITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_INTEGRATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_HANDOFF_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_QUERY_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_RELEASE_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_USE_SERVER_CHECKPOINT_SCHEMA
            | PRE_TYPED_MEMORY_REPLICA_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_PREPARATION_SERVER_CHECKPOINT_SCHEMA
            | PRE_TYPED_MAP_POLICY_SERVER_CHECKPOINT_SCHEMA
            | PRE_SPATIAL_PROVIDER_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_AUTHORITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_MEMORY_SERVER_CHECKPOINT_SCHEMA
            | PRE_POLICY_SERVER_CHECKPOINT_SCHEMA
            | PRE_IDENTITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_STOP_AUTHORITY_SERVER_CHECKPOINT_SCHEMA
            | PRE_JOURNAL_SERVER_CHECKPOINT_SCHEMA
            | PRE_BREAKER_SERVER_CHECKPOINT_SCHEMA
            | PRE_REPLICATION_SERVER_CHECKPOINT_SCHEMA
    ) {
        if missions
            .iter()
            .any(|mission| mission.get("dispatch_policy").is_none())
        {
            return Err("current controller wrapper misses dispatch policy authority".into());
        }
        return Ok(());
    }
    if missions
        .iter()
        .any(|mission| mission.get("dispatch_policy").is_some())
    {
        return Err("legacy controller wrapper contains new dispatch policy authority".into());
    }
    if saved.schema == PRE_DISPATCH_SERVER_CHECKPOINT_SCHEMA {
        return Ok(());
    }
    let integration: serde_json::Value =
        serde_json::from_str(&saved.integration_json).map_err(|error| error.to_string())?;
    if integration
        .get("schema")
        .and_then(serde_json::Value::as_str)
        == Some(orchestration::CONTROLLER_CHECKPOINT_SCHEMA)
    {
        return Err("legacy wrapper contains new terminal receive-time authority".into());
    }
    if saved.schema == PRE_TIMING_SERVER_CHECKPOINT_SCHEMA {
        return Ok(());
    }
    if missions.iter().any(|mission| {
        mission.get("isolation").is_some_and(|hold| !hold.is_null())
            || mission
                .get("isolation_generation")
                .and_then(serde_json::Value::as_u64)
                .is_some_and(|generation| generation != 0)
    }) {
        return Err("legacy controller wrapper contains isolation authority".into());
    }
    Ok(())
}

/// Finds new policy authority in current registries and their retained immutable history.
fn contains_typed_map_policy(value: &serde_json::Value) -> bool {
    match value {
        serde_json::Value::Object(fields) => fields.iter().any(|(key, value)| {
            key == "typed_map_manifest_digest" && !value.is_null()
                || key == "schema_version"
                    && value.as_str() == Some(domain::MEMORY_AUTHORIZATION_SCHEMA)
                || contains_typed_map_policy(value)
        }),
        serde_json::Value::Array(values) => values.iter().any(contains_typed_map_policy),
        _ => false,
    }
}

/// Detects explicit new authority in bounded checkpoint values without interpreting model parameters.
fn contains_capacity_authority(value: &serde_json::Value) -> bool {
    match value {
        serde_json::Value::Object(fields) => fields.iter().any(|(key, value)| match key.as_str() {
            "allocation_mode" => value.as_str() == Some("divisible"),
            "resource_grants" | "resource_envelope" | "context_resource_envelopes" => {
                value.as_array().is_none_or(|items| !items.is_empty())
            }
            "resource_grants_json" => value.as_str().is_none_or(|text| !text.is_empty()),
            "schema_version" => matches!(
                value.as_str(),
                Some(
                    domain::MISSION_PLAN_SCHEMA_V0_10
                        | domain::MISSION_PLAN_SCHEMA_V0_11
                        | domain::MISSION_PLAN_SCHEMA_V0_12
                )
            ),
            "contract_version" | "node_contract_version" => {
                matches!(
                    value.as_str(),
                    Some(domain::NODE_CONTRACT_VERSION_V0_13 | domain::NODE_CONTRACT_VERSION_V0_14)
                )
            }
            "parameters" => false,
            _ => contains_capacity_authority(value),
        }),
        serde_json::Value::Array(items) => items.iter().any(contains_capacity_authority),
        _ => false,
    }
}

/// Detects scoped authority recursively while keeping arbitrary operation parameters opaque.
fn contains_scoped_map_authority(value: &serde_json::Value) -> bool {
    match value {
        serde_json::Value::Object(fields) => fields.iter().any(|(key, value)| match key.as_str() {
            "parameters" => false,
            "source_contract" => !value.is_null(),
            "declared_scoped_memory_contract" | "declared_observation_view_contract" => {
                value.as_bool() != Some(false)
            }
            "schema"
            | "schema_version"
            | "contract_version"
            | "node_contract_version"
            | "preparation_contract" => {
                matches!(
                    value.as_str(),
                    Some(
                        "roboguide.memory-preparation/v0.3"
                            | "roboguide.memory-handoff/v0.3"
                            | domain::MISSION_PLAN_SCHEMA_V0_11
                            | domain::MISSION_PLAN_SCHEMA_V0_12
                            | domain::NODE_CONTRACT_VERSION_V0_14
                            | "roboguide.memory-provider-availability/v0.2"
                    )
                )
            }
            _ => contains_scoped_map_authority(value),
        }),
        serde_json::Value::Array(items) => items.iter().any(contains_scoped_map_authority),
        _ => false,
    }
}
