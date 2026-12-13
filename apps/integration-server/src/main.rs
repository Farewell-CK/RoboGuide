#![deny(clippy::missing_docs_in_private_items)]
#![deny(missing_docs)]
#![forbid(unsafe_code)]

//! RoboGuide Integration Server process.

mod application;
mod artifact_http;
mod controller_http;
mod diagnostics;
mod listener_capacity;
mod observability;

use diagnostics::StageObservation;
use integration::grpc::v0_2::robo_guide_node_protocol_server::RoboGuideNodeProtocolServer as LegacyRoboGuideNodeProtocolServer;
use integration::grpc::v0_4::robo_guide_node_protocol_server::RoboGuideNodeProtocolServer;
use integration::{
    GrpcIntegrationService, GrpcLegacyV02Service, GrpcNodeEvent, NodeIdentityPolicy,
};
#[cfg(test)]
use orchestration::CONTROLLER_CHECKPOINT_SCHEMA as INTEGRATION_CHECKPOINT_SCHEMA;
use orchestration::{
    IntegrationRuntimeBridge, IntegrationRuntimeError, ObservedTaskExecutionResult,
};
use orchestration::{MissionOrchestrator, OrchestrationError, decode_mission_plan};
use ports::{Clock, NodeLeasePolicy, NodeProtocolPolicy, SharedNodeStateReader, StateRecordReader};
use ports::{DiagnosticKind, DiagnosticStage};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use tonic::transport::{Certificate, Identity, ServerTlsConfig};

/// Schema marker for the Controller wrapper including deployment candidate restrictions.
///
/// The wrapper advances when a previous binary would silently ignore a new
/// authority field, fencing downgrade even though the inner JSON is compatible.
const SERVER_CHECKPOINT_SCHEMA: &str = state::CONTROLLER_AUTHORITY_CHECKPOINT_SCHEMA;
/// Original topology generation has no additional cohort/hazard authority.
const PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v58";
/// Original reviewed execution coordination generation, before resource-bearing Federation authority.
const PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA: &str =
    "roboguide.controller-checkpoint/v59";
/// Previous wrapper without original spatial/calendar declaration and reservation authority.
const PRE_TOPOLOGY_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v57";
/// Previous wrapper without scoped typed-map preparations and transitive lifecycle authority.
const PRE_SCOPED_MAP_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v56";
/// Previous wrapper without exact quantitative parent and borrower capacity authority.
const PRE_CAPACITY_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v55";
/// Previous wrapper without complete typed-map runtime revision authority.
const PRE_TYPED_REVISION_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v54";
/// Previous wrapper without durable Federation participant policy and original receipts.
const PRE_FEDERATION_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v53";
/// Previous wrapper before independent Prepared recovery authority.
const PRE_UPLOAD_RECOVERY_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v52";
/// Previous wrapper before independent original completed-upload retention release.
const PRE_UPLOAD_RETIREMENT_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v51";
/// Previous wrapper before explicit current-administrator adoption of unaccounted legacy Catalog.
const PRE_CATALOG_ADOPTION_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v50";
/// Previous wrapper before independent original unpublished-Archive cleanup authority.
const PRE_ARCHIVE_ABORT_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v49";
/// Previous wrapper before independent Catalog archive recovery authority.
const PRE_CATALOG_ARCHIVE_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v48";
/// Previous wrapper without original Artifact Catalog/lineage content reference authority.
const PRE_ARTIFACT_REFERENCE_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v47";
/// Interim wrapper with Control resource claims but no revisioned quota policy history.
const PRE_QUOTA_POLICY_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v46";
/// Previous main wrapper before Control resource commitment accounting was wired.
const PRE_RESOURCE_COMMIT_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v45";
/// Last wrapper before original-owner scoped Memory permissions for plan revisions.
const PRE_REVISION_MEMORY_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v44";
/// Previous wrapper before explicit fault-triggered Mission Intelligence generation permission.
const PRE_GENERATION_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v43";
/// Previous wrapper without versioned runtime candidate/Review and stopped-configuration authority.
const PRE_RUNTIME_REVISION_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v42";
/// Last Memory wrapper before generation-bound process-exit authority was integrated.
const PRE_INTEGRATION_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v40";
/// Prior integrated wrapper before the explicit metrics-only authorization role.
const PRE_OBSERVABILITY_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v41";
/// Previous wrapper without durable stopped-Group Memory handoff authority.
const PRE_MEMORY_HANDOFF_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v39";
/// Prior wrapper without independent readonly Memory-use evidence.
const PRE_MEMORY_QUERY_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v38";
/// Previous wrapper without scoped context/provider revoke and per-send expiry gates.
const PRE_MEMORY_RELEASE_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v37";
/// Previous wrapper without continuous Group Memory-use authority.
const PRE_MEMORY_USE_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v36";
/// Previous wrapper without provider-qualified byte evidence for the sole Spatial source.
const PRE_TYPED_MEMORY_REPLICA_SERVER_CHECKPOINT_SCHEMA: &str =
    "roboguide.controller-checkpoint/v35";
/// Last wrapper without durable pre-execution Memory contexts and current backend observations.
const PRE_MEMORY_PREPARATION_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v34";
/// Last wrapper without complete typed-map content policy digests.
const PRE_TYPED_MAP_POLICY_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v33";
/// Last wrapper without registered typed-map producer and current publishing-attempt authority.
const PRE_SPATIAL_PROVIDER_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v32";
/// Last wrapper without Control-owned Memory membership and content authorization authority.
const PRE_MEMORY_AUTHORITY_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v31";
/// Last wrapper without explicit original-provider Memory reconciliation authority.
const PRE_MEMORY_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v30";
/// Previous wrapper had identity authority but no persistent State policy and generic verifier registry.
const PRE_POLICY_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v29";
/// Previous wrapper had typed stop authority but no durable Node identity lifecycle.
const PRE_IDENTITY_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v28";
/// Previous wrapper carried unverified relation stop strings without complete evidence authority.
const PRE_STOP_AUTHORITY_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v27";
/// Previous wrapper did not require quorum-replicated authority command evidence.
const PRE_JOURNAL_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v26";
/// Previous wrapper has legacy breaker counters but cannot carry the new rolling-window authority.
const PRE_BREAKER_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v25";
/// Prior wrapper with durable scheduling policy but no required replication profile.
const PRE_REPLICATION_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v24";
/// Prior wrapper with immutable terminal times but without persistent dispatch policy.
const PRE_DISPATCH_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v23";
/// Previous wrapper supports isolation but has no original terminal receive-time authority.
const PRE_TIMING_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v22";
/// Prior wrapper without persisted Orchestration isolation authority.
const PRE_ISOLATION_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v21";
/// Previous wrapper has progress/stop intents but no immutable stop/continuation declarations.
const PRE_RECOVERY_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v20";
/// Wrapper with exact HTTP admission records but no operation progress monitor.
const ADMISSION_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v19";

/// Immediately previous wrapper accepted with no deployment candidate restrictions.
const PREVIOUS_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v18";
/// Historical wrapper with verifier source identity but no HTTP admission digests.
const VERIFIER_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v17";
/// Historical wrapper before deployment candidate restrictions.
const LEGACY_SERVER_CHECKPOINT_SCHEMA: &str = "roboguide.controller-checkpoint/v16";

/// Version marker for the optional deployment-owned actor placement file.
const ACTOR_PLACEMENT_SCHEMA: &str = "roboguide.actor-placement/v0.1";
/// Schema identity for the mission-independent deployment entity registry file.
const PHYSICAL_ENTITY_REGISTRY_SCHEMA: &str = "roboguide.physical-entity-registry/v0.1";

/// Maximum HTTP header block accepted by the Mission/operator API.
const MAX_CONTROL_HTTP_HEADER_BYTES: usize = 64 * 1024;

/// Maximum JSON body accepted by the Mission/operator API.
const MAX_CONTROL_HTTP_BODY_BYTES: usize = 1024 * 1024;

/// Maximum wall time allowed for one complete control HTTP request.
const CONTROL_HTTP_REQUEST_TIMEOUT: Duration = Duration::from_secs(30);

/// One fully framed request accepted by the bounded control HTTP listener.
#[derive(Debug)]
struct ControlHttpRequest {
    /// Uppercase HTTP method.
    method: String,
    /// Raw origin-form request target, including an optional query.
    target: String,
    /// Lowercase bounded headers used by the operator authorization layer.
    headers: BTreeMap<String, String>,
    /// Exactly the number of body bytes declared by Content-Length.
    body: Vec<u8>,
}

/// Live process state sharing one Control authority with Mission orchestration.
#[derive(Clone)]
struct ControllerState {
    /// Explicit original online deployment documents; current physical routing is never restored here.
    published_deployments: Option<application::deployment_management::PublishedDeployments>,
    /// Original continuous hazard gates and their irreversible stop intents.
    hazards: application::hazards::HazardState,
    /// Durable participant policy and original Federation receipts, separate from remote decisions.
    federation: application::federation::FederationState,
    /// Original bounded runtime candidate/Review/stop-switch authority, separate from execution facts.
    runtime_revisions: BTreeMap<String, application::plan_revision::RevisionState>,
    /// Immutable HTTP receipts; Orchestration still owns complete plan and Mission lifecycle.
    mission_admissions: Arc<BTreeMap<String, controller_http::MissionAdmission>>,
    /// Memory prerequisite authority plus a startup-reacquired read-only catalog federation.
    memory_preparation: application::memory_preparation::MemoryPreparationState,
    /// Renewable current content permission, separate from immutable preparation/import budgets.
    memory_use: application::memory_use::MemoryUseState,
    /// Original Group exchange intents and complete lineage, never a second binding registry.
    memory_handoffs: BTreeMap<String, application::memory_handoff::HandoffRecord>,
    /// Exact authorized selective-import intents and durable Node receipts.
    memory_imports: BTreeMap<String, application::memory_import::MemoryImportIntent>,
    /// Application safety policy over existing exact Runtime cancellation intents and raw evidence.
    safety_stops: BTreeMap<String, application::safety_stop::SafetyStopPurpose>,
    /// Integration, Runtime, Control, and horizontal State projections.
    bridge: IntegrationRuntimeBridge<state::SqliteEventLog>,
    /// Complete MissionPlan and explicit Mission lifecycle authority.
    orchestrator: MissionOrchestrator,
    /// Durable exact verdict/Task receipts preventing replay after restart.
    verifier_seen: BTreeSet<(String, String, String)>,
    /// CAS handle used to verify independent evidence bytes; never serialized into authority.
    verifier_artifact_store: Option<artifact_store::FileSystemArtifactStore>,
    /// Startup-frozen verifier source identity, fenced across checkpoint restore.
    verifier_source_digest: Option<String>,
}

/// Restores the persisted application wrapper into the new process's actual handles and clock.
fn restore_application_wrapper(
    saved: ServerCheckpoint,
    event_log: &state::SqliteEventLog,
    router: integration::GrpcNodeRouter,
    now: domain::TimestampMs,
    node_lease_policy: ports::NodeLeasePolicy,
    artifact_store: Option<artifact_store::FileSystemArtifactStore>,
    verifier_source_digest: Option<String>,
) -> Result<ControllerState, Box<dyn std::error::Error>> {
    application::validate_isolation_checkpoint_schema(&saved)?;
    application::deployment_management::validate_wrapper(&saved)?;
    application::federation::validate_wrapper(&saved)?;
    Ok(ControllerState {
        published_deployments: saved.published_deployments,
        federation: saved.federation,
        mission_admissions: saved.mission_admissions.into(),
        memory_imports: saved.memory_imports,
        memory_preparation: saved.memory_preparation,
        memory_use: saved.memory_use,
        memory_handoffs: saved.memory_handoffs,
        runtime_revisions: saved.runtime_revisions,
        hazards: saved.hazards.unwrap_or_default(),
        safety_stops: saved.safety_stops,
        bridge: IntegrationRuntimeBridge::restore_from_checkpoint_with_lease_policy(
            &saved.integration_json,
            event_log.clone(),
            router,
            now,
            node_lease_policy,
        )?,
        orchestrator: MissionOrchestrator::restore_json(&saved.orchestration_json)?,
        verifier_seen: saved.verifier_seen,
        verifier_artifact_store: artifact_store,
        verifier_source_digest,
    })
}

/// Read-only admission adapter from Artifact HTTP into current Controller registration facts.
struct ControllerMemoryAdmission {
    /// Same Controller receive clock used by original Memory intent deadlines.
    clock: Arc<runtime::SystemMonotonicClock>,
    /// Shared Controller composition whose State projection owns registration snapshots.
    controller: Arc<Mutex<ControllerState>>,
    /// Current gRPC routes used to bind Node-authored evidence to an active Node session.
    router: integration::GrpcNodeRouter,
}

/// Composition adapter that admits durable localization evidence to current Runtime attempts.
struct ControllerLocalizationObserver {
    /// Shared Controller state installed only after its checkpoint commits.
    controller: Arc<Mutex<ControllerState>>,
    /// Durable event/checkpoint store shared with the Integration path.
    event_log: state::SqliteEventLog,
    /// Process-local writer ordering shared by every Controller mutation path.
    write_gate: Arc<crate::application::ApplicationWriter>,
}

impl artifact_http::LocalizationEvidenceObserver for ControllerLocalizationObserver {
    /// Persists Runtime relation transitions and the resulting checkpoint before publishing state.
    fn observe(
        &self,
        evidence: &domain::LocalizationVerificationEvidence,
        received_at: domain::TimestampMs,
    ) -> Result<(), String> {
        let _write_guard = self
            .write_gate
            .lock()
            .map_err(|_| "event-log write gate is poisoned".to_string())?;
        let log = self.event_log.clone();
        log.begin_batch()
            .map_err(|error| format!("localization Runtime projection is busy: {error}"))?;
        let mut live = self.controller.lock().map_err(|_| {
            let _ = log.rollback_batch();
            "integration bridge lock is poisoned".to_string()
        })?;
        let mut candidate = live.clone();
        let correlation = domain::CorrelationId::new("localization-runtime-projection")
            .expect("static localization correlation identity is valid");
        if let Err(error) =
            candidate
                .bridge
                .observe_localization_evidence(evidence, received_at, &correlation)
        {
            let _ = log.rollback_batch();
            return Err(format!("Runtime rejected localization evidence: {error}"));
        }
        match log.take_error() {
            Ok(Some(error)) => {
                let _ = log.rollback_batch();
                return Err(format!(
                    "localization Runtime evidence persistence failed: {error}"
                ));
            }
            Ok(None) => {}
            Err(error) => {
                let _ = log.rollback_batch();
                return Err(format!(
                    "localization Runtime event sink is unavailable: {error}"
                ));
            }
        }
        let checkpoint_json = match server_checkpoint_json(&candidate) {
            Ok(checkpoint) => checkpoint,
            Err(error) => {
                let _ = log.rollback_batch();
                return Err(format!(
                    "localization checkpoint serialization failed: {error}"
                ));
            }
        };
        if let Err(error) = application::save_controller_checkpoint(&log, &checkpoint_json) {
            let _ = log.rollback_batch();
            return Err(format!(
                "localization checkpoint persistence failed: {error}"
            ));
        }
        if let Err(error) = log.commit_batch() {
            let _ = log.rollback_batch();
            return Err(format!(
                "localization Runtime projection commit failed: {error}"
            ));
        }
        *live = candidate;
        Ok(())
    }
}

impl artifact_http::MemoryProviderAdmission for ControllerMemoryAdmission {
    /// Requires complete original context/provider retirement proof under the actual application writer.
    fn catalog_retirement_proof(
        &self,
        record: &domain::ArtifactCatalogReference,
    ) -> Result<String, String> {
        let controller = self
            .controller
            .lock()
            .map_err(|_| "Controller authority unavailable")?;
        application::catalog_retention::retirement_proof(&controller, record)
    }
    /// Revalidates the actual current route and provider before exact original/current attempt checks.
    fn admit_map_publication(
        &self,
        manifest: &domain::MapArtifactManifest,
        publisher: Option<&artifact_http::MemoryPublicationIdentity>,
        execution_id: Option<&str>,
    ) -> Result<(), String> {
        if manifest.producer_provider_id().is_none() {
            return Ok(());
        }
        self.admit_publisher(publisher, manifest.producer_node_id())?;
        self.admit_manifest(&artifact_http::map_authorization_manifest(manifest)?)?;
        let controller = self
            .controller
            .lock()
            .map_err(|_| "map publication authority unavailable")?;
        application::map_publication::validate(
            &controller,
            manifest,
            execution_id.ok_or("current publication attempt is unavailable")?,
        )
    }
    /// Typed-map reads retain original Node tenant; missing old LocalSystem never becomes new policy evidence.
    fn authorize_map_access(
        &self,
        principal: &artifact_http::ArtifactPrincipal,
        manifest: &domain::MapArtifactManifest,
        operation: domain::MemoryAccessOperation,
        import_id: Option<&str>,
    ) -> Result<(), String> {
        self.revalidate_artifact_principal(principal)?;
        if let Some(id) = import_id {
            let selected = {
                let live = self
                    .controller
                    .lock()
                    .map_err(|_| "typed Memory purpose authority is unavailable")?;
                if live
                    .memory_imports
                    .get(id)
                    .and_then(|import| import.request.typed_map.as_ref())
                    != Some(manifest)
                {
                    return Err(
                        "typed Memory purpose lacks this complete original map manifest".into(),
                    );
                }
                let original = &live.memory_imports[id].request.manifest;
                let projected = domain::map_memory_manifest(manifest)?;
                if original != &projected
                    && application::scoped_maps::permits_ancestor_reference(&live, &projected, id)?
                {
                    original.clone()
                } else {
                    projected
                }
            };
            return self.authorize_memory_access(principal, &selected, operation, Some(id));
        }
        let live = self
            .controller
            .lock()
            .map_err(|_| "typed map authority unavailable")?;
        let control = live.bridge.control();
        if control.node_identity_registry().is_some_and(|r| {
            r.records
                .get(manifest.producer_node_id().as_str())
                .is_none_or(|id| id.tenant_id != principal.tenant_id)
        }) {
            return Err("typed-map producer belongs to another tenant".into());
        }
        if control.memory_authorization_registry().is_some() {
            control
                .authorize_typed_map_principal(
                    manifest,
                    &principal.tenant_id,
                    principal.subject(),
                    operation,
                )
                .map_err(|e| e.to_string())?;
        }
        Ok(())
    }
    /// Rechecks one explicit stopped-parent lineage plus the actual current child import per chunk.
    fn authorize_handoff_blob_reference(
        &self,
        principal: &artifact_http::ArtifactPrincipal,
        protected: &domain::MemoryArtifactManifest,
        import_id: Option<&str>,
    ) -> Result<bool, String> {
        let Some(import_id) = import_id else {
            return Ok(false);
        };
        let child = {
            let live = self
                .controller
                .lock()
                .map_err(|_| "handoff content authority unavailable")?;
            if !application::memory_handoff::permits_parent_reference(
                &live,
                protected,
                import_id,
                ports::Clock::now(self.clock.as_ref()),
            )? && !application::plan_revision::permits_parent_reference(
                &live, protected, import_id,
            )? && !application::scoped_maps::permits_ancestor_reference(
                &live, protected, import_id,
            )? {
                return Ok(false);
            }
            live.memory_imports[import_id].request.manifest.clone()
        };
        self.authorize_memory_access(
            principal,
            &child,
            domain::MemoryAccessOperation::Read,
            Some(import_id),
        )?;
        Ok(true)
    }
    /// Resolves an opaque original import through current Control instead of treating headers as grants.
    fn authorize_memory_access(
        &self,
        principal: &artifact_http::ArtifactPrincipal,
        manifest: &domain::MemoryArtifactManifest,
        operation: domain::MemoryAccessOperation,
        import_id: Option<&str>,
    ) -> Result<(), String> {
        self.revalidate_artifact_principal(principal)?;
        let live = self
            .controller
            .lock()
            .map_err(|_| "Memory content authority unavailable")?;
        if operation != domain::MemoryAccessOperation::Discover
            && let Some(catalog) = &live.memory_preparation.catalog
        {
            catalog.require_live_publication(manifest.selector())?;
        }
        let control = live.bridge.control();
        if operation != domain::MemoryAccessOperation::Discover
            && matches!(manifest.scope(), domain::MemoryScope::Local)
            && !matches!(manifest.owner(),domain::MemoryOwner::Node{node_id,..} if principal.node_id()==Some(node_id))
        {
            return Err("Local Memory consumption is confined to its original Node".into());
        }
        if control.memory_authorization_registry().is_none() {
            if operation != domain::MemoryAccessOperation::Discover
                && matches!(manifest.scope(), domain::MemoryScope::ExecutionGroup(_))
            {
                return Err("Group content requires explicit current Control authorization".into());
            }
            if let domain::MemoryOwner::Node { node_id, .. } = manifest.owner()
                && control.node_identity_registry().is_some_and(|r| {
                    r.records
                        .get(node_id.as_str())
                        .is_none_or(|id| id.tenant_id != principal.tenant_id)
                })
            {
                return Err("Memory content belongs to another tenant".into());
            }
            return Ok(());
        }
        if let Some(import_id) = import_id {
            let original = live
                .memory_imports
                .get(import_id)
                .ok_or("content request has no original durable Memory purpose")?;
            if &original.request.manifest != manifest
                || principal.node_id() != Some(&original.request.node_id)
                || !principal.provider_allowed(&original.request.consumer_provider_id)
            {
                return Err("Memory purpose differs from actual certificate Node/provider or immutable manifest".into());
            }
            let now = ports::Clock::now(self.clock.as_ref());
            if now.as_millis() >= original.request.deadline_ms {
                return Err("original Memory content access budget expired".into());
            }
            application::memory_import::authorize(&live, &original.request, now)?;
            let provider = live
                .bridge
                .state()
                .node(&original.request.node_id)
                .and_then(|node| {
                    node.registration()
                        .memory_providers()
                        .iter()
                        .find(|p| p.provider_id() == original.request.consumer_provider_id)
                })
                .ok_or("Memory consumer provider unavailable")?;
            let expected = if original.request.preparation_id.is_some() {
                None
            } else {
                original.authority.as_ref().map(|a| &a.membership)
            };
            if let Some(map) = original.request.typed_map.as_ref() {
                if domain::map_memory_manifest(map)? != *manifest {
                    control
                        .authorize_scoped_typed_map_consumer(
                            map,
                            manifest,
                            &principal.tenant_id,
                            &original.request.group_id,
                            &original.request.task_ref,
                            &original.request.role_id,
                            &original.request.node_id,
                            provider,
                            operation,
                            expected,
                        )
                        .map_err(|error| error.to_string())?;
                } else {
                    control
                        .authorize_typed_map_consumer(
                            map,
                            &principal.tenant_id,
                            &original.request.group_id,
                            &original.request.task_ref,
                            &original.request.role_id,
                            &original.request.node_id,
                            provider,
                            operation,
                            expected,
                        )
                        .map_err(|e| e.to_string())?;
                }
            } else {
                control
                    .authorize_memory_consumer(
                        manifest,
                        &principal.tenant_id,
                        &original.request.group_id,
                        &original.request.task_ref,
                        &original.request.role_id,
                        &original.request.node_id,
                        provider,
                        operation,
                        expected,
                    )
                    .map_err(|e| e.to_string())?;
            }
            return Ok(());
        }
        control
            .authorize_memory_principal(
                manifest,
                &principal.tenant_id,
                principal.subject(),
                operation,
            )
            .map_err(|e| e.to_string())
    }
    /// Authorizes a source-bound immutable handoff through the current tenant/policy registry.
    fn authorize_memory_handoff(
        &self,
        principal: &artifact_http::ArtifactPrincipal,
        parent: &domain::MemoryArtifactManifest,
        child: &domain::MemoryArtifactManifest,
    ) -> Result<(), String> {
        self.revalidate_artifact_principal(principal)?;
        let live = self
            .controller
            .lock()
            .map_err(|_| "Memory handoff authority unavailable")?;
        live.bridge
            .control()
            .authorize_memory_handoff(parent, child, &principal.tenant_id, principal.subject())
            .map_err(|error| error.to_string())
    }
    /// Resolves current stable principal and exact actual certificate validity without role headers.
    fn refresh_artifact_principal(
        &self,
        principal: &artifact_http::ArtifactPrincipal,
    ) -> Result<artifact_http::ArtifactPrincipal, String> {
        let live = self
            .controller
            .lock()
            .map_err(|_| "Artifact identity authority is unavailable")?;
        let control = live.bridge.control();
        if let Some(registry) = control.artifact_authorization_registry() {
            let leaf = principal
                .certificate_digest
                .as_deref()
                .ok_or("enrolled Artifact authority requires actual mTLS")?;
            let now = domain::TimestampMs::new(
                u64::try_from(
                    SystemTime::now()
                        .duration_since(UNIX_EPOCH)
                        .map_err(|e| e.to_string())?
                        .as_millis(),
                )
                .map_err(|e| e.to_string())?,
            );
            let grant = control
                .authorize_artifact_certificate(leaf, principal.certificate_expires_at_ms, now)
                .map_err(|e| e.to_string())?;
            return Ok(principal.with_committed_grant(registry, grant));
        }
        if principal.registry_id.is_some() {
            return Err("Artifact authority cannot downgrade to static grants".into());
        }
        principal.validate_transport()?;
        Ok(principal.clone())
    }
    /// Requires a Node-owned manifest to match one exact provider in its registration snapshot.
    fn admit_manifest(&self, manifest: &domain::MemoryArtifactManifest) -> Result<(), String> {
        let domain::MemoryOwner::Node { node_id, .. } = manifest.owner() else {
            return Err(
                "RoboGuide-owned Memory requires a composition-owned publisher, not the node data-plane endpoint"
                    .to_string(),
            );
        };
        let controller = self
            .controller
            .lock()
            .map_err(|_| "Controller registration State is unavailable".to_string())?;
        let registration = controller
            .bridge
            .state()
            .node(node_id)
            .ok_or_else(|| format!("Memory owner node {node_id} is not registered"))?
            .registration();
        let provider = registration
            .memory_providers()
            .iter()
            .find(|provider| provider.provider_id() == manifest.provider_id())
            .ok_or_else(|| {
                format!(
                    "Memory provider {} is not declared by node {node_id}",
                    manifest.provider_id()
                )
            })?;
        if let domain::MemoryScope::ExecutionGroup(group_id) = manifest.scope() {
            let group = controller
                .bridge
                .control()
                .group(group_id)
                .ok_or("Group-scoped Memory owner Group is absent")?;
            if group.lifecycle() == control::GroupLifecycle::Released
                || group.membership_version().is_none()
                || !group
                    .task_executions()
                    .any(|task| task.assignments().iter().any(|a| a.node_id() == node_id))
                || manifest
                    .source_mission_id()
                    .is_some_and(|mission| mission != group.mission_id())
            {
                return Err(
                    "Group-scoped Memory producer is not a current exact participant".into(),
                );
            }
        }
        provider
            .admit_manifest(manifest)
            .map_err(|error| error.to_string())
    }

    /// Requires replica evidence to name one compatible provider on the receiving node.
    fn admit_replica(
        &self,
        node_id: &domain::NodeId,
        consumer_provider_id: &str,
        manifest: &domain::MemoryArtifactManifest,
    ) -> Result<(), String> {
        let controller = self
            .controller
            .lock()
            .map_err(|_| "Controller registration State is unavailable".to_string())?;
        let registration = controller
            .bridge
            .state()
            .node(node_id)
            .ok_or_else(|| format!("Memory replica node {node_id} is not registered"))?
            .registration();
        let provider = registration
            .memory_providers()
            .iter()
            .find(|provider| provider.provider_id() == consumer_provider_id)
            .ok_or_else(|| {
                format!(
                    "Memory consumer provider {consumer_provider_id} is not declared by node {node_id}"
                )
            })?;
        provider
            .admit_import(manifest, node_id)
            .map_err(|error| error.to_string())
    }

    /// Requires new replica provenance to match the original durable prepared import.
    fn admit_replica_provenance(
        &self,
        provenance: Option<&domain::MemoryReplicaProvenance>,
        import_id: Option<&str>,
    ) -> Result<(), String> {
        match (provenance, import_id) {
            (None, None) => Ok(()),
            (None, Some(_)) => Err("prepared Memory replica is missing consumer provenance".into()),
            (Some(_), None) => {
                Err("consumer provenance requires its original import identity".into())
            }
            (Some(provenance), Some(import_id)) => {
                let controller = self
                    .controller
                    .lock()
                    .map_err(|_| "Controller Memory import authority is unavailable".to_string())?;
                let intent = controller.memory_imports.get(import_id).ok_or_else(|| {
                    "consumer provenance names an unknown Memory import".to_string()
                })?;
                if intent.request.task_ref != *provenance.task_ref()
                    || intent.request.execution_id != provenance.execution_id()
                {
                    return Err(
                        "consumer provenance differs from the original Memory import attempt"
                            .into(),
                    );
                }
                Ok(())
            }
        }
    }

    /// Requires the declared publisher to own the active, unexpired route for the expected Node.
    fn admit_publisher(
        &self,
        publisher: Option<&artifact_http::MemoryPublicationIdentity>,
        expected_node_id: &domain::NodeId,
    ) -> Result<(), String> {
        let publisher = publisher.ok_or_else(|| {
            "Node-authored mutation requires current Node/session identity".to_string()
        })?;
        if publisher.node_id() != expected_node_id {
            return Err(format!(
                "publisher node {} does not match semantic owner {expected_node_id}",
                publisher.node_id()
            ));
        }
        self.router
            .session_is_current(expected_node_id.as_str(), publisher.session_id())
            .map_err(|error| error.to_string())?
            .then_some(())
            .ok_or_else(|| format!("publisher session is not current for node {expected_node_id}"))
    }

    /// Requires typed evidence to name Runtime's exact current logical-slot attempt and owner.
    fn admit_localization_evidence(
        &self,
        evidence: &domain::LocalizationVerificationEvidence,
    ) -> Result<(), String> {
        let controller = self
            .controller
            .lock()
            .map_err(|_| "Controller Runtime authority is unavailable".to_string())?;
        controller
            .bridge
            .localization_evidence_is_current(evidence)
            .then_some(())
            .ok_or_else(|| {
                "localization evidence does not name the current physical attempt and Node owner"
                    .to_string()
            })
    }
}

/// Durable Phase 1 process checkpoint saved in the same event-log transaction.
#[derive(Clone, Serialize, Deserialize)]
struct ServerCheckpoint {
    /// Original online feasibility publications, required whenever Control retains their receipts.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    published_deployments: Option<application::deployment_management::PublishedDeployments>,
    /// Complete active-hazard history; only legacy wrappers may omit this table.
    #[serde(default)]
    hazards: Option<application::hazards::HazardState>,
    /// Original Federation participant policy history and command receipts.
    #[serde(default)]
    federation: application::federation::FederationState,
    /// Original policy, candidate, Review and switch receipts; historical absence grants no authority.
    #[serde(
        default,
        deserialize_with = "application::plan_revision::deserialize_states",
        skip_serializing_if = "BTreeMap::is_empty"
    )]
    runtime_revisions: BTreeMap<String, application::plan_revision::RevisionState>,
    /// Required cluster/profile identity; standalone restore cannot bypass quorum authority.
    #[serde(default)]
    replication_profile: Option<String>,
    /// Actual accepted body digests; old checkpoints retain unavailable receipt evidence.
    #[serde(default)]
    mission_admissions: BTreeMap<String, controller_http::MissionAdmission>,
    /// Original prerequisite contexts, budgets, pending commands and immutable Node receipts.
    #[serde(default)]
    memory_preparation: application::memory_preparation::MemoryPreparationState,
    /// Original use commands and fences; historical absence remains unavailable.
    #[serde(default)]
    memory_use: application::memory_use::MemoryUseState,
    /// Durable stopped-Group exchanges; historical absence creates no handoff authority.
    #[serde(default)]
    memory_handoffs: BTreeMap<String, application::memory_handoff::HandoffRecord>,
    /// Exact authorized selective-import intents and durable Node receipts.
    #[serde(default)]
    memory_imports: BTreeMap<String, application::memory_import::MemoryImportIntent>,
    /// Application safety policy over existing exact Runtime cancellation intents and raw evidence.
    #[serde(
        default,
        deserialize_with = "application::safety_stop::deserialize_purposes"
    )]
    safety_stops: BTreeMap<String, application::safety_stop::SafetyStopPurpose>,
    /// Exact wrapper schema marker.
    schema: String,
    /// Existing Integration/Control/State/Runtime checkpoint JSON.
    integration_json: String,
    /// Complete Mission orchestration checkpoint JSON.
    orchestration_json: String,
    /// Verdict receipts already processed, including negative final verdicts.
    #[serde(default)]
    verifier_seen: BTreeSet<(String, String, String)>,
    /// Source digest used by this database; a restart cannot silently change it.
    #[serde(default)]
    verifier_source_digest: Option<String>,
}

/// Explicit deployment policy for constraining logical actors to physical nodes.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct ActorPlacementFile {
    /// Schema marker preventing accidental interpretation of another configuration format.
    schema: String,
    /// Mission-scoped placement entries applied to Control before requests are accepted.
    constraints: Vec<ActorPlacementEntry>,
}

/// One serialized mission actor placement entry.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct ActorPlacementEntry {
    /// Mission namespace for the logical actor.
    mission_id: String,
    /// Logical actor declared by the MissionPlan.
    actor_id: String,
    /// Physical node permitted for first-use matching.
    node_id: String,
}

/// Rejects a remotely bound Artifact listener unless its mTLS profile is complete.
fn require_secure_artifact_binding(
    address: std::net::SocketAddr,
    mtls_configured: bool,
) -> Result<(), Box<dyn std::error::Error>> {
    if !address.ip().is_loopback() && !mtls_configured {
        return Err(
            "Artifact HTTP must remain loopback unless the opt-in mTLS identity profile is enabled"
                .into(),
        );
    }
    Ok(())
}

/// Loads the shared Node transport lease policy from startup-owned configuration.
///
/// Defaults use a one-second heartbeat and the original fifteen-second lease. Core crates do
/// not read process environment variables; this composition root resolves them once and passes the
/// immutable policy to both transport and application authorities.
fn configured_node_protocol_policy() -> Result<NodeProtocolPolicy, Box<dyn std::error::Error>> {
    let heartbeat = configured_duration(
        "ROBOGUIDE_NODE_HEARTBEAT_INTERVAL_MS",
        ports::DEFAULT_NODE_HEARTBEAT_INTERVAL_MS,
    )?;
    let lease = configured_duration(
        "ROBOGUIDE_NODE_LEASE_DURATION_MS",
        ports::DEFAULT_NODE_LEASE_DURATION_MS,
    )?;
    let acceptance = configured_duration(
        "ROBOGUIDE_NODE_APPLICATION_ACCEPTANCE_TIMEOUT_MS",
        ports::DEFAULT_NODE_APPLICATION_ACCEPTANCE_TIMEOUT_MS,
    )?;
    let lease_policy = NodeLeasePolicy::try_new(heartbeat, lease)?;
    Ok(NodeProtocolPolicy::try_new(lease_policy, acceptance)?)
}

/// Loads the opt-in mutual-TLS identity profile; unset variables retain trusted loopback mode.
fn configured_node_identity()
-> Result<(NodeIdentityPolicy, Option<ServerTlsConfig>), Box<dyn std::error::Error>> {
    let names = [
        "ROBOGUIDE_NODE_MTLS_SERVER_CERT",
        "ROBOGUIDE_NODE_MTLS_SERVER_KEY",
        "ROBOGUIDE_NODE_MTLS_CLIENT_CA",
        "ROBOGUIDE_NODE_MTLS_NODE_CERT_DIGESTS",
    ];
    let values = names
        .iter()
        .map(|name| std::env::var(name).ok())
        .collect::<Vec<_>>();
    if values.iter().all(Option::is_none) {
        return Ok((NodeIdentityPolicy::TrustedLoopback, None));
    }
    if values.iter().any(Option::is_none) {
        return Err(
            "mTLS requires server cert, server key, client CA and Node certificate digest map"
                .into(),
        );
    }
    let [server_cert, server_key, client_ca, digest_json] = values
        .try_into()
        .expect("four mTLS variables are collected");
    let server_cert = std::fs::read(server_cert.expect("validated mTLS cert path"))?;
    let server_key = std::fs::read(server_key.expect("validated mTLS key path"))?;
    let client_ca = std::fs::read(client_ca.expect("validated mTLS CA path"))?;
    let policy =
        NodeIdentityPolicy::from_json(&digest_json.expect("validated mTLS identity profile"))?;
    let tls = ServerTlsConfig::new()
        .identity(Identity::from_pem(server_cert, server_key))
        .client_ca_root(Certificate::from_pem(client_ca));
    Ok((policy, Some(tls)))
}

/// Parses an optional unsigned duration without silently treating malformed configuration as absent.
fn parsed_duration(name: &str, value: Option<&str>, default: u64) -> Result<u64, String> {
    value
        .map(|value| {
            value
                .parse::<u64>()
                .map_err(|error| format!("{name} must be an unsigned integer: {error}"))
        })
        .transpose()
        .map(|value| value.unwrap_or(default))
}

/// Reads one startup-owned duration; non-Unicode values fail closed without exposing their bytes.
fn configured_duration(name: &str, default: u64) -> Result<u64, Box<dyn std::error::Error>> {
    let value = match std::env::var(name) {
        Ok(value) => Some(value),
        Err(std::env::VarError::NotPresent) => None,
        Err(std::env::VarError::NotUnicode(_)) => {
            return Err(format!("{name} must be UTF-8").into());
        }
    };
    parsed_duration(name, value.as_deref(), default).map_err(Into::into)
}

/// Selects an explicit Artifact format before listeners can use an unrecognized storage owner.
fn configured_artifact_store(
    root: &Path,
) -> Result<artifact_store::FileSystemArtifactStore, Box<dyn std::error::Error>> {
    let profile = match std::env::var("ROBOGUIDE_ARTIFACT_STORAGE_SCHEMA") {
        Ok(value) => value,
        Err(std::env::VarError::NotPresent) => "legacy".to_string(),
        Err(error) => return Err(error.into()),
    };
    match profile.as_str() {
        "legacy" => Ok(artifact_store::FileSystemArtifactStore::new(root)?),
        artifact_store::ARTIFACT_LAYOUT_SCHEMA => Ok(
            artifact_store::FileSystemArtifactStore::new_with_retention(root)?,
        ),
        artifact_store::ARTIFACT_REFERENCE_LAYOUT_SCHEMA => {
            Ok(artifact_store::FileSystemArtifactStore::new_with_reference_journal(root)?)
        }
        artifact_store::ARTIFACT_ARCHIVE_LAYOUT_SCHEMA => {
            Ok(artifact_store::FileSystemArtifactStore::new_with_archive_references(root)?)
        }
        artifact_store::ARTIFACT_GC_LAYOUT_SCHEMA => {
            Ok(artifact_store::FileSystemArtifactStore::new_with_reclamation(root)?)
        }
        _ => Err("unsupported explicit Artifact storage schema".into()),
    }
}

/// Binds the configured integration listener and keeps accepting connector sessions.
#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    // The workspace may enable multiple rustls crypto backends; choose ring before any TLS builder.
    let _ = rustls::crypto::ring::default_provider().install_default();
    let mut arguments = std::env::args().skip(1).peekable();
    if arguments
        .peek()
        .is_some_and(|argument| argument == "--application-upgrade-contract")
    {
        arguments.next();
        if arguments.next().is_some() {
            return Err("upgrade contract inspection accepts no storage or configuration".into());
        }
        println!("roboguide.application-upgrade/v0.1");
        return Ok(());
    }
    if arguments
        .peek()
        .is_some_and(|argument| argument == "--replica-initialization-contract")
    {
        arguments.next();
        if arguments.next().is_some() {
            return Err(
                "initialization contract inspection accepts no configuration or storage path"
                    .into(),
            );
        }
        println!("{}", controller_replication::CONTENT_INITIALIZATION_SCHEMA);
        return Ok(());
    }
    if arguments
        .peek()
        .is_some_and(|argument| argument == "--application-schema")
    {
        arguments.next();
        if arguments.next().is_some() {
            return Err("schema inspection accepts no configuration or storage path".into());
        }
        println!("{SERVER_CHECKPOINT_SCHEMA}");
        return Ok(());
    }
    if arguments
        .peek()
        .is_some_and(|argument| argument == "--inspect-checkpoint")
    {
        arguments.next();
        let path = arguments
            .next()
            .ok_or("checkpoint inspection requires one existing database path")?;
        if arguments.next().is_some() {
            return Err("checkpoint inspection accepts exactly one database path".into());
        }
        let saved =
            state::SqliteEventLog::read_checkpoint(path)?.ok_or("database has no checkpoint")?;
        println!(
            "{}",
            serde_json::json!({
                "event_sequence": saved.event_sequence, "schema": saved.schema, "checkpoint_json": saved.checkpoint_json,
            })
        );
        return Ok(());
    }
    let address: std::net::SocketAddr = arguments
        .next()
        .unwrap_or_else(|| "127.0.0.1:50051".to_string())
        .parse()?;
    let event_path = arguments
        .next()
        .unwrap_or_else(|| "roboguide-controller.sqlite3".to_string());
    let http_address: std::net::SocketAddr = arguments
        .next()
        .unwrap_or_else(|| "127.0.0.1:8080".to_string())
        .parse()?;
    let artifact_address: std::net::SocketAddr = arguments
        .next()
        .unwrap_or_else(|| "127.0.0.1:8090".to_string())
        .parse()?;
    let artifact_root = arguments
        .next()
        .unwrap_or_else(|| "roboguide-artifacts".to_string());
    let actor_placement_path = arguments.next().filter(|path| !path.trim().is_empty());
    let physical_entity_registry_path = arguments.next().filter(|path| !path.trim().is_empty());
    if arguments.next().is_some() {
        return Err(
            "unexpected integration-server argument; expected optional actor placement and physical entity registry JSON paths"
                .into(),
        );
    }
    let peer_ready_timeout = application::peer_timeout::parse(
        std::env::var_os("ROBOGUIDE_PEER_CHANNEL_READY_TIMEOUT_MS").as_deref(),
    )?;
    let node_connection_limit =
        listener_capacity::configured_limit("ROBOGUIDE_NODE_CONNECTION_LIMIT", 128, 1024)?;
    let node_stream_limit =
        listener_capacity::configured_limit("ROBOGUIDE_NODE_STREAM_LIMIT", 16, 128)?;
    let artifact_connection_limit =
        listener_capacity::configured_limit("ROBOGUIDE_ARTIFACT_CONNECTION_LIMIT", 128, 1024)?;
    let node_protocol_policy = configured_node_protocol_policy()?;
    let (node_identity_policy, node_tls) = configured_node_identity()?;
    let artifact_tls = artifact_http::configured_artifact_tls()?;
    if node_tls.is_none() && !address.ip().is_loopback() {
        return Err(
            "Node Protocol must remain loopback unless the opt-in mTLS identity profile is enabled"
                .into(),
        );
    }
    let operator_tls_configured = [
        "ROBOGUIDE_OPERATOR_MTLS_SERVER_CERT",
        "ROBOGUIDE_OPERATOR_MTLS_SERVER_KEY",
        "ROBOGUIDE_OPERATOR_MTLS_CLIENT_CA",
        "ROBOGUIDE_OPERATOR_MTLS_ROLE_MAP",
    ]
    .iter()
    .all(|name| std::env::var_os(name).is_some());
    if !http_address.ip().is_loopback() && !operator_tls_configured {
        return Err(
            "operator HTTP must remain loopback unless the opt-in mTLS role profile is enabled"
                .into(),
        );
    }
    require_secure_artifact_binding(artifact_address, artifact_tls.is_some())?;
    let node_lease_policy = node_protocol_policy.lease_policy();
    let fact_batch_limit = configured_duration("ROBOGUIDE_FACT_BATCH_LIMIT", 8)?;
    if !(1..=32).contains(&fact_batch_limit) {
        return Err("ROBOGUIDE_FACT_BATCH_LIMIT must be in 1..32".into());
    }
    let default_batch_wait = if fact_batch_limit == 1 {
        0
    } else {
        2.min(
            node_protocol_policy
                .application_acceptance_timeout_ms()
                .saturating_sub(1),
        )
    };
    let fact_batch_wait = configured_duration("ROBOGUIDE_FACT_BATCH_WAIT_MS", default_batch_wait)?;
    if fact_batch_wait > 5
        || fact_batch_wait >= node_protocol_policy.application_acceptance_timeout_ms()
    {
        return Err(
            "ROBOGUIDE_FACT_BATCH_WAIT_MS must be 0..5 and below the acceptance timeout".into(),
        );
    }
    let fact_batch_wait = Duration::from_millis(fact_batch_wait);
    let actor_placement_constraints = actor_placement_path
        .as_deref()
        .map(|path| load_actor_placement_file(Path::new(path)))
        .transpose()?;
    let physical_entity_registry = physical_entity_registry_path
        .as_deref()
        .map(|path| load_physical_entity_registry_file(Path::new(path)))
        .transpose()?;
    let deployment_feasibility_path =
        std::env::var_os("ROBOGUIDE_DEPLOYMENT_FEASIBILITY_PATH").map(PathBuf::from);
    let mut deployment_feasibility = deployment_feasibility_path
        .as_deref()
        .map(DeploymentFeasibility::load)
        .transpose()
        .map_err(|error| format!("deployment feasibility startup failed: {error}"))?;
    let verifier_feed = match (
        std::env::var_os("ROBOGUIDE_TASK_VERIFIER_SOURCE_PATH"),
        std::env::var_os("ROBOGUIDE_TASK_VERIFIER_VERDICT_PATH"),
    ) {
        (Some(source), Some(verdict)) => Some(Arc::new(TaskVerifierFeed::load(
            Path::new(&source),
            PathBuf::from(verdict),
        )?)),
        (None, None) => None,
        _ => {
            return Err(
                "task verifier source and verdict paths must be configured together".into(),
            );
        }
    };
    let checkpoint_policy = match std::env::var("ROBOGUIDE_CHECKPOINT_STORAGE").as_deref() {
        Ok("full") | Err(std::env::VarError::NotPresent) => state::CheckpointStoragePolicy::Full,
        Ok("incremental") => state::CheckpointStoragePolicy::Incremental,
        _ => return Err("ROBOGUIDE_CHECKPOINT_STORAGE must be full or incremental".into()),
    };
    let mut event_log = open_controller_event_log(Path::new(&event_path), checkpoint_policy)?;
    let artifact_store = configured_artifact_store(Path::new(&artifact_root))?;
    let replica_fence =
        controller_replication::ApplicationReplicaClient::from_environment(artifact_store.clone())?
            .map(Arc::new);
    let mut availability_nonce = [0_u8; 16];
    ring::rand::SecureRandom::fill(&ring::rand::SystemRandom::new(), &mut availability_nonce)
        .map_err(|_| "Controller process identity entropy unavailable")?;
    let availability_process = availability_nonce
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect::<String>();
    event_log = event_log.with_write_failure_fence(&availability_process)?;
    if replica_fence.is_some() && peer_ready_timeout.is_some() {
        return Err(
            "ROBOGUIDE_PEER_CHANNEL_READY_TIMEOUT_MS requires standalone Controller".into(),
        );
    }
    if let Some(fence) = &replica_fence {
        event_log = event_log.with_replicator(fence.clone());
    }
    let event_write_gate = Arc::new(crate::application::ApplicationWriter::default());
    let process_clock = Arc::new(runtime::SystemMonotonicClock::from_floor(
        event_log.latest_timestamp()?,
    ));
    let diagnostic_writer = diagnostics::DiagnosticWriter::configured();
    let diagnostic_handle = observability::MetricsObserver::handle(diagnostic_writer.handle());
    let event_log = event_log.with_diagnostics(diagnostic_handle.clone());
    let artifact_catalog = artifact_http::ArtifactCatalog::replay_with_replica(
        &event_log,
        event_write_gate.clone(),
        Some(artifact_store.clone()),
        replica_fence
            .as_ref()
            .and_then(|replica| replica.content_reader()),
    )
    .map_err(|error| format!("spatial catalog startup replay failed: {error}"))?;
    let artifact_listener = tokio::net::TcpListener::bind(artifact_address).await?;
    let node_incoming = listener_capacity::Incoming::new(
        tokio::net::TcpListener::bind(address).await?,
        listener_capacity::Connections::new(
            listener_capacity::Listener::Node,
            node_connection_limit,
            diagnostic_handle.clone(),
        )?,
    );
    let artifact_connections = listener_capacity::Connections::new(
        listener_capacity::Listener::Artifact,
        artifact_connection_limit,
        diagnostic_handle.clone(),
    )?;
    let latest_sequence = event_log.latest_sequence()?;
    let checkpoint = event_log.load_checkpoint()?;
    let migrate_checkpoint = checkpoint
        .as_ref()
        .is_some_and(|saved| saved.schema != SERVER_CHECKPOINT_SCHEMA);
    let initialize_checkpoint = checkpoint.is_none() && latest_sequence == 0;
    if let Some(deployment) = &mut deployment_feasibility {
        deployment.configure_observation_preferences(process_clock.now(), initialize_checkpoint)?;
    }
    let initial_preference_path = std::env::var_os("ROBOGUIDE_INITIAL_OPERATION_PREFERENCES_PATH")
        .filter(|path| !path.is_empty());
    let initial_preference_source =
        std::env::var_os("ROBOGUIDE_INITIAL_OPERATION_PREFERENCES_SOURCE_PATH")
            .filter(|path| !path.is_empty());
    if initial_preference_path.is_some() != initial_preference_source.is_some() {
        return Err(
            "initial operation preferences require both projection and original source paths"
                .into(),
        );
    }
    if let (Some(path), Some(source)) = (initial_preference_path, initial_preference_source) {
        deployment_feasibility
            .as_mut()
            .ok_or("initial operation preferences require deployment feasibility")?
            .configure_initial_preferences(
                Path::new(&path),
                Path::new(&source),
                process_clock.now(),
                initialize_checkpoint,
            )
            .map_err(|error| format!("initial operation preference startup failed: {error}"))?;
        if !initialize_checkpoint {
            eprintln!("initial operation preferences disabled after Controller restore");
        }
    }
    match std::env::var("ROBOGUIDE_INITIAL_OPERATION_ASSESSMENT").as_deref() {
        Ok("1") => deployment_feasibility
            .as_mut()
            .ok_or("initial support assessment requires deployment feasibility")?
            .configure_initial_assessment()?,
        Ok("0") | Err(std::env::VarError::NotPresent) => {}
        _ => return Err("ROBOGUIDE_INITIAL_OPERATION_ASSESSMENT must be 0 or 1".into()),
    }
    let deployment_feasibility = deployment_feasibility.map(Arc::new);
    let startup_node_identity_policy = node_identity_policy.clone();
    let bootstrap_identity_registry = match &node_identity_policy {
        NodeIdentityPolicy::CertificateLifecycle(registry) => Some(registry.clone()),
        _ => None,
    };
    let (events, mut receiver) = tokio::sync::mpsc::unbounded_channel();
    let (service, router) = GrpcIntegrationService::new_with_observer_and_identity(
        events,
        node_protocol_policy,
        process_clock.clone(),
        diagnostic_handle.clone(),
        node_identity_policy,
    );
    if let Some(fence) = &replica_fence {
        router.set_command_delivery_fence(fence.clone())?;
    }
    let receiver_router = router.clone();
    let memory_session_router = router.clone();
    let mut adopted_initialization = false;
    let mut controller = match checkpoint {
        Some(checkpoint) => {
            if !matches!(
                checkpoint.schema.as_str(),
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
                    | PRE_TIMING_SERVER_CHECKPOINT_SCHEMA
                    | PRE_DISPATCH_SERVER_CHECKPOINT_SCHEMA
                    | PRE_ISOLATION_SERVER_CHECKPOINT_SCHEMA
                    | PRE_RECOVERY_SERVER_CHECKPOINT_SCHEMA
                    | ADMISSION_SERVER_CHECKPOINT_SCHEMA
                    | PREVIOUS_SERVER_CHECKPOINT_SCHEMA
                    | VERIFIER_SERVER_CHECKPOINT_SCHEMA
                    | LEGACY_SERVER_CHECKPOINT_SCHEMA
            ) {
                return Err(format!(
                    "controller database {event_path} uses unsupported checkpoint schema {}",
                    checkpoint.schema
                )
                .into());
            }
            if checkpoint.event_sequence != latest_sequence {
                return Err(format!(
                    "controller database {event_path} checkpoint is at event {} but log ends at {latest_sequence}; refusing inconsistent recovery",
                    checkpoint.event_sequence
                )
                .into());
            }
            let value: serde_json::Value = serde_json::from_str(&checkpoint.checkpoint_json)?;
            if value.get("schema").and_then(serde_json::Value::as_str) != Some(&checkpoint.schema) {
                return Err(
                    "Controller wrapper body differs from its original storage schema".into(),
                );
            }
            if matches!(
                checkpoint.schema.as_str(),
                SERVER_CHECKPOINT_SCHEMA
                    | PRE_FEDERATION_EXECUTION_SERVER_CHECKPOINT_SCHEMA
                    | PRE_COORDINATION_SERVER_CHECKPOINT_SCHEMA
                    | PRE_TOPOLOGY_SERVER_CHECKPOINT_SCHEMA
                    | PRE_SCOPED_MAP_SERVER_CHECKPOINT_SCHEMA
                    | PRE_CAPACITY_SERVER_CHECKPOINT_SCHEMA
                    | PRE_TYPED_REVISION_SERVER_CHECKPOINT_SCHEMA
            ) && value.get("federation").is_none()
            {
                return Err(
                    "current Controller wrapper lacks mandatory Federation reference state".into(),
                );
            }
            if value["schema"] == SERVER_CHECKPOINT_SCHEMA
                && (value
                    .get("federation")
                    .and_then(|state| state.get("executions"))
                    .is_none()
                    || value
                        .get("federation")
                        .and_then(|state| state.get("coordinations"))
                        .is_none())
            {
                return Err(
                    "current Controller wrapper lacks mandatory Federation execution tables".into(),
                );
            }
            let saved: ServerCheckpoint = serde_json::from_value(value)?;
            if !matches!(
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
                    | PRE_TIMING_SERVER_CHECKPOINT_SCHEMA
                    | PRE_DISPATCH_SERVER_CHECKPOINT_SCHEMA
                    | PRE_ISOLATION_SERVER_CHECKPOINT_SCHEMA
                    | PRE_RECOVERY_SERVER_CHECKPOINT_SCHEMA
                    | ADMISSION_SERVER_CHECKPOINT_SCHEMA
                    | PREVIOUS_SERVER_CHECKPOINT_SCHEMA
                    | VERIFIER_SERVER_CHECKPOINT_SCHEMA
                    | LEGACY_SERVER_CHECKPOINT_SCHEMA
            ) {
                return Err(format!(
                    "controller checkpoint body uses unsupported schema {}",
                    saved.schema
                )
                .into());
            }
            let configured_verifier_digest = verifier_feed
                .as_ref()
                .map(|feed| feed.source_digest().to_string());
            validate_restored_verifier_source(&saved, configured_verifier_digest.as_deref())?;
            if let Err(error) =
                validate_replication_checkpoint(&saved, event_log.replication_profile())
            {
                let source = replica_fence
                    .as_ref()
                    .and_then(|fence| fence.content_reader())
                    .ok_or_else(|| error.clone())?;
                let original = checkpoint.clone();
                if saved.replication_profile.is_none() {
                    tokio::task::spawn_blocking(move || {
                        source.require_initialization_checkpoint(&original)
                    })
                    .await??;
                    adopted_initialization = true;
                } else if saved.replication_profile.as_deref() == event_log.replication_profile()
                    && controller_replication::supports_application_generation(&saved.schema)
                {
                    tokio::task::spawn_blocking(move || {
                        source.require_generation_upgrade_checkpoint(&original)
                    })
                    .await??;
                } else {
                    return Err(error.into());
                }
            }
            restore_application_wrapper(
                saved,
                &event_log,
                router,
                process_clock.now(),
                node_lease_policy,
                Some(artifact_store.clone()),
                configured_verifier_digest,
            )?
        }
        None if latest_sequence > 0 => {
            return Err(format!(
                "controller database {event_path} contains events but no controller checkpoint; refusing to start with empty authority"
            )
            .into());
        }
        None => ControllerState {
            published_deployments: Default::default(),
            federation: Default::default(),
            mission_admissions: Default::default(),
            memory_imports: BTreeMap::new(),
            memory_preparation: Default::default(),
            memory_use: Default::default(),
            memory_handoffs: BTreeMap::new(),
            runtime_revisions: Default::default(),
            hazards: application::hazards::HazardState::default(),
            safety_stops: BTreeMap::new(),
            bridge: IntegrationRuntimeBridge::new_with_lease_policy(
                control::ControlPlane::new(),
                state::InMemorySharedNodeState::new(),
                event_log.clone(),
                router,
                node_lease_policy,
            ),
            orchestrator: MissionOrchestrator::new(),
            verifier_seen: BTreeSet::new(),
            verifier_artifact_store: Some(artifact_store.clone()),
            verifier_source_digest: verifier_feed
                .as_ref()
                .map(|feed| feed.source_digest().to_string()),
        },
    };
    application::federation::validate_restored(&controller)?;
    application::federation::validate_startup_policy(&controller)?;
    controller
        .bridge
        .set_peer_ready_timeout_ms(peer_ready_timeout);
    controller.bridge.set_diagnostics(diagnostic_handle.clone());
    if let Some(path) = std::env::var_os("ROBOGUIDE_TELEMETRY_PERSISTENCE_POLICY") {
        controller.bridge.set_telemetry_persistence(
            orchestration::TelemetryPersistencePolicy::from_json(&std::fs::read(path)?)?,
        );
    }
    let installed_identity_registry = match (
        bootstrap_identity_registry,
        controller.bridge.control().node_identity_registry(),
    ) {
        (Some(configured), Some(saved)) if configured.registry_id == saved.registry_id => false,
        (Some(configured), None) => {
            controller
                .bridge
                .control_mut()
                .bootstrap_node_identity_registry(configured)?;
            true
        }
        (None, None) => false,
        (None, Some(saved))
            if startup_node_identity_policy
                .validate_registry_projection(saved)
                .is_ok() =>
        {
            false
        }
        _ => {
            return Err(
                "restored Node identity registry requires its original lifecycle mTLS profile"
                    .into(),
            );
        }
    };
    let restored_stop_holds = application::safety_stop::validate_restored(&controller)?;
    application::attestation::validate_restored(&controller)?;
    controller
        .bridge
        .control()
        .validate_mission_tenant_authority()?;
    application::scoped_maps::validate_restored(&controller)?;
    application::resource_topology::validate_restored(&controller)?;
    application::hazards::validate_restored(&controller)?;
    application::memory_import::validate_restored(&controller)?;
    application::memory_handoff::validate_restored(&controller)?;
    application::deployment_management::validate_restored(
        &mut controller,
        deployment_feasibility.as_deref(),
    )?;
    application::plan_revision::attach_deployment(&mut controller, deployment_feasibility.clone())?;
    application::plan_revision::validate_restored(&controller)?;
    let restored_memory_fences =
        application::memory_preparation::restore(&mut controller, process_clock.now())?;
    let restored_use_fences =
        application::memory_use::restore(&mut controller, process_clock.now())?;
    controller
        .orchestrator
        .set_admission_limits(orchestration::MissionAdmissionLimits::try_new(
            usize::try_from(configured_duration("ROBOGUIDE_MAX_ADMITTED_MISSIONS", 128)?)?,
            usize::try_from(configured_duration(
                "ROBOGUIDE_MAX_ADMITTED_ROLE_SLOTS",
                4096,
            )?)?,
        )?);
    for (mission_id, admission) in controller.mission_admissions.iter() {
        admission.validate(&controller, mission_id)?;
    }
    let mut restored_localization_evidence = false;
    for (evidence, received_at) in artifact_catalog
        .take_restored_localization_evidence()
        .map_err(|error| format!("localization evidence replay failed: {error}"))?
    {
        restored_localization_evidence |= controller
            .bridge
            .restore_localization_evidence(&evidence, received_at)
            .map_err(|error| format!("localization Runtime replay failed: {error}"))?;
    }
    if let Some(constraints) = actor_placement_constraints {
        for constraint in constraints {
            controller.bridge.control_mut().set_actor_node_constraint(
                constraint.mission_id().clone(),
                constraint.actor_id().clone(),
                constraint.node_id().clone(),
            )?;
        }
    }
    if let Some(snapshot) = physical_entity_registry {
        controller
            .bridge
            .control_mut()
            .install_physical_entity_registry(snapshot)?;
    }
    application::deployment_management::validate_physical_restore(&controller)?;
    controller
        .bridge
        .control()
        .validate_physical_entity_registry_on_restore()?;
    controller
        .orchestrator
        .validate_control_authority(controller.bridge.control())
        .map_err(|error| format!("restored Mission authority is inconsistent: {error}"))?;
    for mission_id in controller.orchestrator.mission_ids() {
        let execution = controller
            .orchestrator
            .execution(&mission_id)
            .expect("Mission identity came from orchestration authority");
        controller
            .bridge
            .validate_execution_relations(execution.plan(), execution.group_id())
            .map_err(|error| {
                format!("restored Mission relation authority is inconsistent: {error}")
            })?;
    }
    validate_restored_actor_placement_coverage(
        controller.bridge.control(),
        &controller.orchestrator,
    )?;
    for restriction in controller.bridge.control().actor_candidate_restrictions() {
        application::deployment_management::original(
            &controller,
            Some(restriction.evidence_digest()),
            deployment_feasibility.as_deref(),
        )?;
    }
    if initialize_checkpoint
        || adopted_initialization
        || migrate_checkpoint
        || restored_stop_holds
        || restored_memory_fences
        || restored_use_fences
        || installed_identity_registry
        || actor_placement_path.is_some()
        || physical_entity_registry_path.is_some()
        || restored_localization_evidence
        || application::federation::execution::has_pending(&controller)
    {
        event_log.begin_batch()?;
        if let Err(error) = application::safety_stop::restore_holds(&mut controller) {
            let _ = event_log.rollback_batch();
            return Err(error.into());
        }
        if let Err(error) = application::federation::execution::monitor(
            &mut controller,
            &event_log,
            process_clock.now(),
        ) {
            let _ = event_log.rollback_batch();
            return Err(error.into());
        }
        let checkpoint_json = match server_checkpoint_json(&controller) {
            Ok(checkpoint) => checkpoint,
            Err(error) => {
                let _ = event_log.rollback_batch();
                return Err(error.to_string().into());
            }
        };
        if let Err(error) = application::save_controller_checkpoint(&event_log, &checkpoint_json) {
            let _ = event_log.rollback_batch();
            return Err(error.into());
        }
        if let Err(error) = event_log.commit_batch() {
            let _ = event_log.rollback_batch();
            return Err(error.into());
        }
    }
    controller.memory_preparation.catalog = Some(artifact_catalog.clone());
    if matches!(
        artifact_store.storage_schema(),
        artifact_store::ARTIFACT_ARCHIVE_LAYOUT_SCHEMA | artifact_store::ARTIFACT_GC_LAYOUT_SCHEMA
    ) {
        artifact_store.bind_reference_authority(&event_log.archive_authority_id()?)?;
    }
    application::plan_revision::install_catalog(&controller)?;
    controller.bridge.publish_node_identity_registry()?;
    let controller = Arc::new(Mutex::new(controller));
    application::state_policy::bootstrap_artifact(
        &controller,
        &event_log,
        &event_write_gate,
        artifact_tls
            .as_ref()
            .and_then(|profile| profile.authorization_registry()),
        artifact_tls.is_some(),
        process_clock.now(),
    )?;
    let http_event_log = event_log.clone();
    application::federation::synchronize_policy(
        &controller,
        &event_log,
        event_write_gate.as_ref(),
    )?;
    application::federation::coordinator::configured()?;
    if std::env::var_os("ROBOGUIDE_FEDERATION_PEERS").is_some() {
        let peer_controller = controller.clone();
        let peer_events = event_log.clone();
        let peer_gate = event_write_gate.clone();
        let peer_clock = process_clock.clone();
        tokio::spawn(async move {
            let mut interval = tokio::time::interval(Duration::from_millis(250));
            interval.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
            let mut cursor = 0;
            loop {
                interval.tick().await;
                let owner = peer_controller.clone();
                let events = peer_events.clone();
                let gate = peer_gate.clone();
                let clock = peer_clock.clone();
                let result = tokio::task::spawn_blocking(move || {
                    let result = application::federation::coordinator::step(
                        &owner,
                        &events,
                        gate.as_ref(),
                        clock.as_ref(),
                        &mut cursor,
                    );
                    (cursor, result)
                })
                .await;
                match result {
                    Ok((next, result)) => {
                        cursor = next;
                        if let Err(error) = result {
                            eprintln!("Federation original peer turn deferred: {error}");
                        }
                    }
                    Err(error) => {
                        eprintln!("Federation owned peer worker unavailable: {error}");
                        return;
                    }
                }
            }
        });
    }
    let http_controller = controller.clone();
    let http_deployment_feasibility = deployment_feasibility.clone();
    let http_verifier_feed = verifier_feed.clone();
    let http_event_write_gate = event_write_gate.clone();
    let http_clock = process_clock.clone();
    let receiver_event_log = event_log.clone();
    let receiver_event_write_gate = event_write_gate.clone();
    let receiver_clock = process_clock.clone();
    let timer_controller = Arc::clone(&controller);
    let timer_verifier_feed = verifier_feed.clone();
    let timer_event_log = event_log.clone();
    let timer_event_write_gate = event_write_gate.clone();
    let timer_clock = process_clock.clone();
    let artifact_catalog_for_server = artifact_catalog.clone();
    let artifact_store_for_server = artifact_store.clone();
    let memory_admission: Arc<dyn artifact_http::MemoryProviderAdmission> =
        Arc::new(ControllerMemoryAdmission {
            clock: Arc::clone(&process_clock),
            controller: Arc::clone(&controller),
            router: memory_session_router,
        });
    let localization_observer: Arc<dyn artifact_http::LocalizationEvidenceObserver> =
        Arc::new(ControllerLocalizationObserver {
            controller: Arc::clone(&controller),
            event_log: event_log.clone(),
            write_gate: event_write_gate.clone(),
        });
    let (fatal_sender, mut fatal_receiver) = tokio::sync::mpsc::unbounded_channel::<String>();
    if let Some(fence) = replica_fence {
        let watchdog_fatal = fatal_sender.clone();
        tokio::spawn(async move {
            let mut timer = tokio::time::interval(Duration::from_millis(200));
            timer.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
            loop {
                timer.tick().await;
                let probe = fence.clone();
                let result = tokio::task::spawn_blocking(move || probe.check_process()).await;
                let failure = match result {
                    Ok(Ok(())) => None,
                    Ok(Err(error)) => Some(error),
                    Err(error) => Some(error.to_string()),
                };
                if let Some(error) = failure {
                    let _ = watchdog_fatal.send(format!(
                        "Controller original replica epoch/quorum lost: {error}"
                    ));
                    return;
                }
            }
        });
    }
    let http_fatal_sender = fatal_sender.clone();
    let artifact_fatal_sender = fatal_sender.clone();
    drop(fatal_sender);
    let artifact_tls_for_server = artifact_tls.clone();
    let timer_diagnostics = diagnostic_handle.clone();
    let receiver_diagnostics = diagnostic_handle.clone();
    if event_log.retention_policy().is_ok() {
        let retention_events = event_log.clone();
        let retention_gate = event_write_gate.clone();
        let retention_clock = process_clock.clone();
        let retention_controller = controller.clone();
        tokio::spawn(async move {
            let mut interval =
                tokio::time::interval(Duration::from_millis(state::RETENTION_INTERVAL_MS));
            interval.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
            let mut last_blockers = None;
            loop {
                interval.tick().await;
                let events = retention_events.clone();
                let gate = retention_gate.clone();
                let clock = retention_clock.clone();
                let result = application::retention_worker::cycle(
                    retention_controller.clone(),
                    events,
                    gate,
                    clock,
                )
                .await;
                let blockers = match result {
                    Ok(status) => status["archive_only"]["blockers"]
                        .as_array()
                        .map(|values| {
                            values
                                .iter()
                                .filter_map(serde_json::Value::as_str)
                                .map(str::to_string)
                                .collect::<Vec<_>>()
                        })
                        .unwrap_or_default(),
                    Err(error) => vec![error],
                };
                if last_blockers.as_ref() != Some(&blockers) {
                    eprintln!(
                        "Controller retention assessment: {}",
                        serde_json::json!({"blockers":blockers})
                    );
                    last_blockers = Some(blockers);
                }
            }
        });
    }
    tokio::spawn(async move {
        if let Err(error) = serve_http(
            http_address,
            http_controller,
            http_event_log,
            http_event_write_gate,
            http_clock,
            http_deployment_feasibility,
            http_verifier_feed,
        )
        .await
        {
            let _ = http_fatal_sender.send(format!("control HTTP server stopped: {error}"));
        }
    });
    tokio::spawn(async move {
        if let Err(error) = artifact_http::serve_artifact_http(
            artifact_listener,
            artifact_store_for_server,
            artifact_catalog_for_server,
            memory_admission,
            localization_observer,
            artifact_tls_for_server,
            artifact_connections,
        )
        .await
        {
            let _ = artifact_fatal_sender.send(format!("artifact HTTP server stopped: {error}"));
        }
    });
    tokio::spawn(async move {
        let mut interval = tokio::time::interval(Duration::from_secs(1));
        interval.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
        loop {
            let scheduled = interval.tick().await;
            if !application::timer_writer_enabled(&timer_event_log) {
                continue;
            }
            timer_diagnostics.timing(
                DiagnosticKind::Timer,
                DiagnosticStage::TimerLag,
                scheduled.elapsed(),
                None,
            );
            if let Err(error) = drive_application_timer_with_clock(
                &timer_controller,
                &timer_event_log,
                &timer_event_write_gate,
                timer_clock.as_ref(),
                timer_verifier_feed.as_deref(),
            ) {
                eprintln!("Controller entered write-disabled mode: {error}");
            }
        }
    });
    tokio::spawn(async move {
        let mut barrier = None;
        let mut reported_generation = None;
        loop {
            let first = match barrier.take() {
                Some(delivery) => delivery,
                None => match receiver.recv().await {
                    Some(delivery) => delivery,
                    None => return,
                },
            };
            let (deliveries, next_barrier) = collect_fact_batch(
                first,
                &mut receiver,
                fact_batch_limit as usize,
                fact_batch_wait,
            )
            .await;
            barrier = next_barrier;
            let driver = NodeFactDriver {
                controller: &controller,
                events: &receiver_event_log,
                write_gate: &receiver_event_write_gate,
                router: &receiver_router,
                clock: receiver_clock.as_ref(),
                diagnostics: &receiver_diagnostics,
            };
            if let Err(error) = driver.run(deliveries) {
                let generation = receiver_event_log
                    .write_status()
                    .ok()
                    .map(|status| status.generation);
                if generation != reported_generation {
                    eprintln!(
                        "Node facts unavailable while Controller writes are disabled: {error}"
                    );
                    reported_generation = generation;
                }
            }
        }
    });
    let mut node_server = tonic::transport::Server::builder()
        .concurrency_limit_per_connection(node_stream_limit)
        .max_concurrent_streams(Some(node_stream_limit as u32))
        .timeout(Duration::from_secs(30))
        .http2_keepalive_interval(Some(Duration::from_secs(5)))
        .http2_keepalive_timeout(Some(Duration::from_secs(30)));
    if let Some(tls) = node_tls {
        node_server = node_server.tls_config(tls.timeout(listener_capacity::HANDSHAKE_TIMEOUT))?;
    }
    let server = node_server
        .add_service(LegacyRoboGuideNodeProtocolServer::new(GrpcLegacyV02Service))
        .add_service(RoboGuideNodeProtocolServer::new(service))
        .serve_with_incoming(node_incoming);
    let outcome = tokio::select! {
        result = server => result.map_err(Into::into),
        fatal = fatal_receiver.recv() => Err(fatal.unwrap_or_else(|| "application driver stopped unexpectedly".to_string()).into()),
    };
    let finishing = tokio::task::spawn_blocking(move || diagnostic_writer.finish());
    let _ = tokio::time::timeout(Duration::from_secs(1), finishing).await;
    outcome
}

use application::*;
use controller_http::*;

#[cfg(test)]
mod tests;
