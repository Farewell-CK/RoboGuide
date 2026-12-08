//! Physical-stop recovery exercises real Control commitments, ordered Node facts and HTTP.

use super::*;
use domain::{NodeHealth, TimestampMs};
use integration::grpc::v0_4::{ExecutionPhase, NodeMessage, node_message::Message as NodePayload};

/// The recovery view identifies the active successor without reinterpreting the group anchor event.
#[tokio::test]
async fn blocked_group_view_identifies_active_successor() {
    let mut fixture = Fixture::with_completed_predecessor();
    let command = fixture.attempt.command().clone();
    fixture
        .controller
        .bridge
        .control_mut()
        .block_group(
            command.group_id(),
            "diagnostic hold",
            TimestampMs::new(7),
            &fixture.correlation,
            &mut fixture.events.clone(),
        )
        .unwrap();
    let (status, view) = super::admission::request(
        &Arc::new(Mutex::new(fixture.controller)),
        &fixture.events,
        "GET",
        &format!("/v1/missions/{}/recovery", command.mission_id()),
        &[],
    )
    .await;
    assert!(status.contains("200"), "{status}");
    assert_eq!(
        view["active_or_blocked_task_ids"],
        serde_json::json!(["work"])
    );
}

/// Keeps a running resource-bearing Mission and isolated persistence for recovery tests.
pub(crate) struct Fixture {
    /// Keeps the isolated SQLite event database alive.
    _directory: tempfile::TempDir,
    /// Original application authority, with one independently bound role.
    pub(crate) controller: ControllerState,
    /// Shared durable event and checkpoint sink.
    pub(crate) events: state::SqliteEventLog,
    /// Original physical attempt selected by actual scheduling.
    pub(crate) attempt: runtime::ExecutionAttemptSnapshot,
    /// Stable evidence correlation.
    pub(super) correlation: domain::CorrelationId,
}

impl Fixture {
    /// Runs actual Submit -> Match -> Schedule -> Commit -> Bind and an original Started fact.
    pub(super) fn new() -> Self {
        Self::with_support(Some(("execution", "repeat-after-stop")))
    }

    /// Builds the same real dispatch with independently varied deployment stop/continuation facts.
    fn with_support(support: Option<(&str, &str)>) -> Self {
        Self::with_workflow(support, false)
    }

    /// Accepts a synthetic workflow with an optional predecessor using the same runtime path.
    fn with_workflow(support: Option<(&str, &str)>, predecessor: bool) -> Self {
        let directory = tempfile::tempdir().expect("isolated directory");
        let events =
            state::SqliteEventLog::open(directory.path().join("events.sqlite3")).expect("opens");
        let correlation = domain::CorrelationId::new("confirmed-stop-test").expect("correlation");
        let mut control = control::ControlPlane::new();
        let mut state = state::InMemorySharedNodeState::new();
        let operations: &[&str] = if predecessor {
            &["work", "prepare"]
        } else {
            &["work"]
        };
        for (node, resource) in [("node-a", "cpu-a"), ("node-b", "cpu-b")] {
            control
                .register_node(
                    &mut state,
                    recovery_driver_node_with_operations(node, resource, support, operations),
                    domain::NodeStatus::new(NodeHealth::Online, TimestampMs::new(1)),
                    TimestampMs::new(1),
                    &correlation,
                    &mut events.clone(),
                )
                .expect("register");
        }
        let mut orchestrator = MissionOrchestrator::new();
        let contract = serde_json::json!({"namespace": "compute", "name": "work", "version": "v1"});
        let mut plan = serde_json::json!({
            "schema_version": "roboguide.mission-plan/v0.3",
            "mission": {"id": "mission-recovery-driver", "objective": "recover safely"},
            "contexts": [{"id": "recovery-context", "roles": [{"id": "worker", "actor": "worker"}], "relations": []}],
            "tasks": [{"id": "work", "description": "independent work", "context_id": "recovery-context", "depends_on": [],
                "roles": [{"id": "worker", "actor": "worker", "capability": "compute", "contract": contract,
                    "context_role": "worker", "resource_scope": "task", "resource_kind": "compute",
                    "execution": {"capability_contract": contract, "parameters": {}}}]}]
        });
        if predecessor {
            let tasks = plan["tasks"].as_array_mut().expect("fixture tasks");
            let mut prepare = tasks[0].clone();
            prepare["id"] = "prepare".into();
            prepare["roles"][0]["actor"] = "preparer".into();
            prepare["roles"][0]["context_role"] = "preparer".into();
            prepare["roles"][0]["contract"]["name"] = "prepare".into();
            prepare["roles"][0]["execution"]["capability_contract"]["name"] = "prepare".into();
            tasks[0]["depends_on"] = serde_json::json!(["prepare"]);
            tasks.insert(0, prepare);
            plan["contexts"][0]["roles"]
                .as_array_mut()
                .unwrap()
                .push(serde_json::json!({"id":"preparer","actor":"preparer"}));
        }
        let plan = decode_mission_plan(&plan.to_string())
            .expect("canonical plan with serializable continuity");
        orchestrator
            .submit(
                plan,
                domain::ExecutionGroupId::new("stop-group").expect("group"),
                &mut control,
                TimestampMs::new(2),
                &correlation,
                &mut events.clone(),
            )
            .expect("submit");
        let mut controller = ControllerState {
            published_deployments: Default::default(),
            federation: Default::default(),
            bridge: IntegrationRuntimeBridge::new(
                control,
                state,
                events.clone(),
                integration::GrpcNodeRouter::default(),
            ),
            orchestrator,
            mission_admissions: Default::default(),
            memory_imports: BTreeMap::new(),
            memory_preparation: Default::default(),
            memory_use: Default::default(),
            memory_handoffs: BTreeMap::new(),
            runtime_revisions: Default::default(),
            hazards: application::hazards::HazardState::default(),
            safety_stops: BTreeMap::new(),
            verifier_seen: BTreeSet::new(),
            verifier_artifact_store: None,
            verifier_source_digest: None,
        };
        events.begin_batch().unwrap();
        drive_ready_tasks(
            &mut controller,
            TimestampMs::new(3),
            &correlation,
            &mut events.clone(),
        )
        .expect("dispatch prepares");
        events.commit_batch().unwrap();
        let attempt = controller
            .bridge
            .attempt_history()
            .into_iter()
            .next()
            .expect("attempt");
        let mut fixture = Self {
            _directory: directory,
            controller,
            events,
            attempt,
            correlation,
        };
        fixture.fact(1, ExecutionPhase::Started, 4);
        fixture
    }

    /// Finishes the first real Task and starts only its successor on the original assigned node.
    pub(crate) fn with_completed_predecessor() -> Self {
        Self::with_predecessor_and_support(Some(("execution", "repeat-after-stop")))
    }

    /// Starts the second Task after genuine satisfaction of the first, with optional safety support.
    pub(super) fn with_predecessor_and_support(support: Option<(&str, &str)>) -> Self {
        let mut fixture = Self::with_workflow(support, true);
        assert_eq!(
            fixture.attempt.command().task_ref().task_id().as_str(),
            "prepare"
        );
        fixture.fact(2, ExecutionPhase::Completed, 5);
        fixture.events.begin_batch().unwrap();
        apply_runtime_outcomes(
            &mut fixture.controller,
            TimestampMs::new(5),
            &fixture.correlation,
            &mut fixture.events.clone(),
        )
        .expect("complete the original predecessor");
        drive_ready_tasks(
            &mut fixture.controller,
            TimestampMs::new(5),
            &fixture.correlation,
            &mut fixture.events.clone(),
        )
        .expect("stage only the successor");
        fixture.events.commit_batch().unwrap();
        fixture.attempt = fixture
            .controller
            .bridge
            .attempt_history()
            .into_iter()
            .find(|attempt| attempt.command().task_ref().task_id().as_str() == "work")
            .expect("successor has an attempt");
        fixture.fact(1, ExecutionPhase::Started, 6);
        fixture
    }

    /// Uses the real Node fact reducer and application activation path, without any robot call.
    pub(super) fn fact(&mut self, sequence: u64, phase: ExecutionPhase, received: u64) {
        self.fact_with_reason(sequence, phase, "actual local result", received);
    }

    /// Supplies an original node fault label through the normal Runtime message path.
    pub(crate) fn fact_with_reason(
        &mut self,
        sequence: u64,
        phase: ExecutionPhase,
        reason: &str,
        received: u64,
    ) {
        self.controller
            .bridge
            .consume(
                integration::GrpcNodeEvent::NodeMessage {
                    node_id: self.attempt.command().node_id().to_string(),
                    session_id: "s1".into(),
                    message: NodeMessage {
                        message: Some(NodePayload::ExecutionSnapshot(
                            integration::grpc::v0_4::ExecutionSnapshot {
                                session_id: "s1".into(),
                                execution_id: self.attempt.execution_id().into(),
                                last_sequence: sequence,
                                phase: phase as i32,
                                reason: reason.into(),
                            },
                        )),
                    },
                },
                TimestampMs::new(received),
                &self.correlation,
            )
            .expect("owner fact reduces");
        apply_runtime_events(
            &mut self.controller,
            TimestampMs::new(received),
            &self.correlation,
            &mut self.events.clone(),
        )
        .expect("events apply");
    }

    /// Grants bounded explicit repetition; this alone cannot free a single resource.
    fn authorize(&mut self, timeout: u64) {
        self.controller
            .bridge
            .request_execution_recovery(
                self.attempt.execution_id(),
                self.attempt.command().node_id(),
                TimestampMs::new(5),
                timeout,
                2,
            )
            .expect("authorization");
    }

    /// Applies only the same application recovery stages used inside a durable timer transaction.
    fn recover_tick(&mut self, now: u64) {
        begin_current_ambiguity_recoveries(
            &mut self.controller,
            TimestampMs::new(now),
            &self.correlation,
            &mut self.events.clone(),
        )
        .expect("begin");
        resume_pending_recoveries(
            &mut self.controller,
            TimestampMs::new(now),
            &self.correlation,
            &mut self.events.clone(),
        )
        .expect("resume");
        drive_rebound_attempts(
            &mut self.controller,
            TimestampMs::new(now),
            &self.correlation,
        )
        .expect("replacement preparation");
    }

    /// Returns a complete comparable projection of Control resource ownership.
    pub(super) fn allocations(&self) -> domain::AllocationViewSnapshot {
        self.controller
            .bridge
            .control()
            .allocation_snapshot(TimestampMs::new(10))
            .expect("allocation invariants")
    }

    /// Exposes only this isolated fixture's database for an actual transactional fault test.
    pub(super) fn event_path(&self) -> std::path::PathBuf {
        self._directory.path().join("events.sqlite3")
    }

    /// Replaces current registration evidence while preserving the already-dispatched attempt.
    fn update_support(&mut self, support: Option<(&str, &str)>, now: u64) {
        let mut state = self.controller.bridge.state().clone();
        let node = self.attempt.command().node_id().as_str();
        let resource = if node == "node-a" { "cpu-a" } else { "cpu-b" };
        self.controller
            .bridge
            .control_mut()
            .register_node(
                &mut state,
                recovery_driver_node_with_support(node, resource, support),
                domain::NodeStatus::new(NodeHealth::Online, TimestampMs::new(now)),
                TimestampMs::new(now),
                &self.correlation,
                &mut self.events.clone(),
            )
            .expect("current registration changes");
        *self.controller.bridge.state_mut() = state;
    }
}

/// Unsafe deployment scopes fail the real HTTP transaction without Cancel, release or budget writes.
#[tokio::test]
async fn unsupported_deployment_recovery_is_rejected_before_cancel() {
    for (support, disposition) in [
        (None, "NotDeclared"),
        (
            Some(("execution-group", "repeat-after-stop")),
            "StopNotIsolated",
        ),
        (
            Some(("execution", "unsupported")),
            "ContinuationUnsupported",
        ),
        (Some(("execution-group", "unsupported")), "StopNotIsolated"),
    ] {
        let fixture = Fixture::with_support(support);
        let execution = fixture.attempt.execution_id().to_owned();
        let body = serde_json::json!({
            "schema_version": "roboguide.execution-recovery-command/v0.1",
            "expected_node_id": fixture.attempt.command().node_id(),
            "repeat_authorized": true, "timeout_ms": 1000, "max_replacements": 2
        });
        let original = server_checkpoint_json(&fixture.controller).expect("checkpoint");
        let sequence = fixture.events.latest_sequence().expect("sequence");
        let controller = Arc::new(Mutex::new(fixture.controller));
        let (status, _) = admission::request(
            &controller,
            &fixture.events,
            "POST",
            &format!("/v1/executions/{execution}/recover"),
            body.to_string().as_bytes(),
        )
        .await;
        assert!(status.contains("409"));
        assert_eq!(
            fixture.events.latest_sequence().expect("sequence"),
            sequence
        );
        assert_eq!(
            server_checkpoint_json(&controller.lock().expect("lock")).expect("checkpoint"),
            original
        );
        let (_, view) = admission::request(
            &controller,
            &fixture.events,
            "GET",
            &format!("/v1/executions/{execution}/recovery"),
            b"",
        )
        .await;
        assert_eq!(
            view["schema_version"],
            "roboguide.execution-recovery-view/v0.2"
        );
        assert_eq!(view["deployment_support"]["disposition"], disposition);
        assert_eq!(view["support_is_authorization"], false);
        assert!(
            controller
                .lock()
                .expect("lock")
                .bridge
                .execution_recovery_stop(&execution)
                .is_none()
        );
    }
}

/// A later positive registration does not grant support to an older undeclared physical attempt.
#[test]
fn current_registration_cannot_upgrade_legacy_attempt() {
    let mut fixture = Fixture::with_support(None);
    fixture.update_support(Some(("execution", "repeat-after-stop")), 5);
    let view = fixture
        .controller
        .bridge
        .recovery_deployment_support(fixture.attempt.command());
    assert_eq!(
        view.disposition,
        orchestration::RecoverySupportDisposition::NotDeclared
    );
    assert!(view.current.is_some());
    assert!(view.original.is_none());
    let before = fixture.allocations();
    assert!(
        fixture
            .controller
            .bridge
            .request_execution_recovery(
                fixture.attempt.execution_id(),
                fixture.attempt.command().node_id(),
                TimestampMs::new(6),
                100,
                2,
            )
            .is_err()
    );
    assert_eq!(fixture.allocations(), before);
}

/// Migration retains a legacy stop budget but cannot deliver recovery Cancel or release resources.
#[test]
fn pre_support_controller_checkpoint_preserves_history_without_recovery_permission() {
    let mut fixture = Fixture::new();
    fixture.authorize(100);
    let mut checkpoint: serde_json::Value = serde_json::from_str(
        &fixture
            .controller
            .bridge
            .checkpoint_json()
            .expect("checkpoint"),
    )
    .expect("document");
    checkpoint["schema"] = "roboguide.controller-checkpoint/v16".into();
    for context in checkpoint["runtime"]["executions"]
        .as_object_mut()
        .expect("executions")
        .values_mut()
    {
        context["command"]
            .as_object_mut()
            .expect("command")
            .remove("recovery_support");
    }
    for intent in checkpoint["runtime"]["dispatch_outbox"]
        .as_array_mut()
        .expect("outbox")
    {
        intent["command"]
            .as_object_mut()
            .expect("command")
            .remove("recovery_support");
    }
    remove_legacy_membership_fixture(&mut checkpoint);
    fixture.controller.bridge = IntegrationRuntimeBridge::restore_from_checkpoint(
        &checkpoint.to_string(),
        fixture.events.clone(),
        integration::GrpcNodeRouter::default(),
        TimestampMs::new(6),
    )
    .expect("supported migration");
    assert_eq!(
        fixture
            .controller
            .bridge
            .flush_cancellation_outbox()
            .expect("fenced"),
        0
    );
    let command = fixture.controller.bridge.attempt_history()[0]
        .command()
        .clone();
    assert_eq!(
        fixture
            .controller
            .bridge
            .recovery_deployment_support(&command)
            .disposition,
        orchestration::RecoverySupportDisposition::NotDeclared,
    );
    let before = fixture.allocations();
    fixture.fact(2, ExecutionPhase::Cancelled, 7);
    fixture.recover_tick(8);
    assert_eq!(fixture.allocations(), before);
    assert_eq!(fixture.controller.bridge.attempt_history().len(), 1);
    let intent = fixture
        .controller
        .bridge
        .execution_recovery_stop(fixture.attempt.execution_id())
        .expect("history");
    assert_eq!(intent.deadline_ms, 105);
    assert!(!intent.release_authorized);
}

/// Changed declarations fence durable Cancel delivery and actual-stop resource release.
#[test]
fn registration_change_fences_recovery_cancel_and_partial_release() {
    let mut fixture = Fixture::new();
    fixture.authorize(100);
    fixture.update_support(Some(("execution-group", "unsupported")), 6);
    let before = fixture.allocations();
    assert_eq!(
        fixture
            .controller
            .bridge
            .flush_cancellation_outbox()
            .expect("no unsafe route"),
        0
    );
    assert_eq!(
        fixture
            .controller
            .bridge
            .recovery_deployment_support(fixture.attempt.command())
            .disposition,
        orchestration::RecoverySupportDisposition::RegistrationChanged
    );
    fixture.fact(2, ExecutionPhase::Cancelled, 7);
    fixture.recover_tick(8);
    assert_eq!(fixture.allocations(), before);
    assert_eq!(fixture.controller.bridge.attempt_history().len(), 1);
    assert!(
        !fixture
            .controller
            .bridge
            .execution_recovery_stop(fixture.attempt.execution_id())
            .expect("history")
            .release_authorized
    );
}

/// Unknown without stop authorization retains the binding; a genuine late completion can finish.
#[test]
fn unknown_does_not_release_or_repeat_a_running_operation() {
    let mut fixture = Fixture::new();
    let allocations = fixture.allocations();
    fixture.fact(2, ExecutionPhase::Unknown, 5);
    fixture.recover_tick(6);
    assert_eq!(fixture.allocations(), allocations);
    assert!(
        fixture
            .controller
            .bridge
            .control()
            .pending_role_recoveries()
            .is_empty()
    );
    assert_eq!(fixture.controller.bridge.attempt_history().len(), 1);
    fixture.fact(3, ExecutionPhase::Completed, 7);
    fixture.events.begin_batch().unwrap();
    apply_runtime_outcomes(
        &mut fixture.controller,
        TimestampMs::new(7),
        &fixture.correlation,
        &mut fixture.events.clone(),
    )
    .expect("normal completion");
    fixture.events.commit_batch().unwrap();
    assert_eq!(
        fixture
            .controller
            .orchestrator
            .execution(fixture.attempt.command().mission_id())
            .expect("Mission")
            .lifecycle(),
        orchestration::MissionExecutionLifecycle::Completed
    );
}

/// A real stop permits a new attempt even when the eligible replacement is the same Node.
#[test]
fn confirmed_stop_creates_one_new_attempt_with_intact_operation() {
    let mut fixture = Fixture::new();
    fixture.authorize(100);
    let before = fixture.allocations();
    fixture.recover_tick(6);
    assert_eq!(fixture.allocations(), before);
    fixture.fact(2, ExecutionPhase::Cancelled, 7);
    assert_eq!(
        fixture
            .controller
            .bridge
            .execution_recovery_stop(fixture.attempt.execution_id())
            .expect("intent")
            .confirmed_at_ms,
        Some(7)
    );
    fixture.recover_tick(8);
    let attempts = fixture.controller.bridge.attempt_history();
    assert_eq!(
        attempts.len(),
        2,
        "pending={:?}; group={:?}; events={:?}",
        fixture
            .controller
            .bridge
            .control()
            .pending_role_recoveries(),
        fixture
            .controller
            .bridge
            .control()
            .group(fixture.attempt.command().group_id()),
        fixture.events.events_page(None, 100).expect("trace")
    );
    let replacement = attempts
        .iter()
        .find(|item| item.execution_id() != fixture.attempt.execution_id())
        .expect("new attempt");
    assert_eq!(
        replacement.command().intent(),
        fixture.attempt.command().intent()
    );
    assert_eq!(
        replacement.command().task_ref(),
        fixture.attempt.command().task_ref()
    );
    assert_eq!(
        fixture
            .controller
            .bridge
            .execution_status(fixture.attempt.execution_id()),
        Some(orchestration::RemoteExecutionStatus::Cancelled)
    );
    fixture.recover_tick(9);
    assert_eq!(fixture.controller.bridge.attempt_history().len(), 2);
    assert!(
        fixture
            .controller
            .bridge
            .control()
            .pending_role_recoveries()
            .is_empty()
    );
    assert_eq!(
        fixture
            .controller
            .orchestrator
            .execution(fixture.attempt.command().mission_id())
            .expect("Mission")
            .lifecycle(),
        orchestration::MissionExecutionLifecycle::Running
    );
}

/// A changed declaration after preparation cannot send a replacement Execute from the outbox.
#[test]
fn changed_replacement_support_fences_prepared_execute_delivery() {
    let mut fixture = Fixture::new();
    fixture.authorize(100);
    fixture.fact(2, ExecutionPhase::Cancelled, 7);
    fixture.recover_tick(8);
    assert_eq!(fixture.controller.bridge.attempt_history().len(), 2);
    // No route is registered: an attempted delivery must return a router error.
    assert!(fixture.controller.bridge.flush_dispatch_outbox().is_err());
    fixture.update_support(Some(("execution", "unsupported")), 9);
    let checkpoint = fixture
        .controller
        .bridge
        .checkpoint_json()
        .expect("checkpoint");
    assert_eq!(
        fixture
            .controller
            .bridge
            .flush_dispatch_outbox()
            .expect("fenced"),
        0
    );
    assert_eq!(
        fixture
            .controller
            .bridge
            .checkpoint_json()
            .expect("unchanged"),
        checkpoint
    );
    assert_eq!(fixture.controller.bridge.attempt_history().len(), 2);
}

/// Stop timeout preserves physical ownership and cannot be disguised as an execution failure.
#[test]
fn stop_timeout_keeps_resources_and_exposes_budget_expiry() {
    let mut fixture = Fixture::new();
    fixture.authorize(2);
    let allocations = fixture.allocations();
    fixture.fact(2, ExecutionPhase::Unknown, 6);
    fixture.recover_tick(8);
    assert_eq!(fixture.allocations(), allocations);
    assert_eq!(
        fixture
            .controller
            .bridge
            .execution_recovery_disposition(fixture.attempt.execution_id(), TimestampMs::new(8)),
        runtime::RecoveryStopDisposition::BudgetExpired
    );
    fixture.fact(3, ExecutionPhase::Cancelled, 9);
    fixture.recover_tick(10);
    assert_eq!(fixture.allocations(), allocations);
    assert_eq!(fixture.controller.bridge.attempt_history().len(), 1);
    assert_eq!(
        fixture
            .controller
            .orchestrator
            .execution(fixture.attempt.command().mission_id())
            .expect("Mission")
            .lifecycle(),
        orchestration::MissionExecutionLifecycle::Running
    );
}

/// Current capacity absence stays explicitly pending after safe stop, without fabricated success.
/// Group cancellation overrides replacement even after the physical stop already arrived.
#[test]
fn group_cancel_aborts_confirmed_recovery_without_releasing_it_as_a_retry() {
    let mut fixture = Fixture::new();
    fixture.authorize(100);
    fixture.fact(2, ExecutionPhase::Cancelled, 7);
    fixture
        .controller
        .bridge
        .request_group_cancellation(fixture.attempt.command().group_id())
        .expect("group cancellation");
    assert_eq!(
        fixture
            .controller
            .bridge
            .execution_recovery_disposition(fixture.attempt.execution_id(), TimestampMs::new(8)),
        runtime::RecoveryStopDisposition::Aborted
    );
    let allocations = fixture.allocations();
    fixture.recover_tick(8);
    assert_eq!(fixture.allocations(), allocations);
    assert_eq!(fixture.controller.bridge.attempt_history().len(), 1);
}

/// Current capacity absence stays explicitly pending after safe stop, without fabricated success.
#[test]
fn stopped_role_with_no_available_replacement_stays_pending() {
    let mut fixture = Fixture::new();
    fixture.authorize(100);
    let mut state = fixture.controller.bridge.state().clone();
    for node in ["node-a", "node-b"] {
        fixture
            .controller
            .bridge
            .control_mut()
            .register_node(
                &mut state,
                recovery_driver_node(node, if node == "node-a" { "cpu-a" } else { "cpu-b" }),
                domain::NodeStatus::new(NodeHealth::Offline, TimestampMs::new(6)),
                TimestampMs::new(6),
                &fixture.correlation,
                &mut fixture.events.clone(),
            )
            .expect("offline registration");
    }
    // The application must use the actual State projection, not this local copy.
    *fixture.controller.bridge.state_mut() = state;
    fixture.fact(2, ExecutionPhase::Cancelled, 7);
    fixture.recover_tick(8);
    assert_eq!(
        fixture
            .controller
            .bridge
            .control()
            .pending_role_recoveries()
            .len(),
        1
    );
    assert_eq!(fixture.controller.bridge.attempt_history().len(), 1);
    assert_eq!(
        fixture
            .controller
            .bridge
            .execution_recovery_disposition(fixture.attempt.execution_id(), TimestampMs::new(8)),
        runtime::RecoveryStopDisposition::ReplacementPending
    );
}

/// Prepares a resource-bearing pending Commit under actual stop proof.
fn committed_fixture() -> (Fixture, control::RoleRecoveryNeed) {
    let (mut fixture, need, requirement, proposal) = proposed_fixture();
    let state = fixture.controller.bridge.state().clone();
    fixture
        .controller
        .bridge
        .control_mut()
        .commit_role_recovery(
            &state,
            &requirement,
            &proposal,
            TimestampMs::new(9),
            &fixture.correlation,
            &mut fixture.events.clone(),
        )
        .expect("commit");
    (fixture, need)
}

/// Prepares a real candidate/proposal without committing a single replacement resource.
fn proposed_fixture() -> (
    Fixture,
    control::RoleRecoveryNeed,
    domain::TaskRequirement,
    control::RecoveryAssignmentProposal,
) {
    let mut fixture = Fixture::new();
    fixture.authorize(100);
    fixture.fact(2, ExecutionPhase::Cancelled, 7);
    begin_current_ambiguity_recoveries(
        &mut fixture.controller,
        TimestampMs::new(8),
        &fixture.correlation,
        &mut fixture.events.clone(),
    )
    .expect("safe partial release");
    let need = fixture
        .controller
        .bridge
        .control()
        .pending_role_recoveries()
        .into_iter()
        .next()
        .expect("pending");
    let requirement = fixture
        .controller
        .orchestrator
        .execution(fixture.attempt.command().mission_id())
        .expect("Mission")
        .plan()
        .task_graph()
        .tasks()[0]
        .requirement()
        .clone();
    let state = fixture.controller.bridge.state().clone();
    let ordinary = fixture
        .controller
        .bridge
        .control()
        .match_recovery_candidates_for_operation(
            &state,
            &need,
            &requirement,
            fixture.attempt.command().intent().operation(),
            TimestampMs::new(9),
            &fixture.correlation,
            &mut fixture.events.clone(),
        )
        .expect("ordinary matching");
    assert!(
        ordinary.is_empty(),
        "ordinary replacement excludes the bound Actor owner"
    );
    assert!(
        fixture
            .controller
            .bridge
            .control()
            .propose_role_recovery(
                &state,
                &ordinary,
                &requirement,
                domain::NodeId::new("node-a").expect("node"),
                vec![domain::ResourceId::new("cpu-a").expect("resource")],
                TimestampMs::new(9),
                &fixture.correlation,
                &mut fixture.events.clone(),
            )
            .is_err(),
        "ordinary candidates cannot silently authorize an owner retry"
    );
    let candidates = fixture
        .controller
        .bridge
        .control()
        .match_stopped_recovery_candidates_for_operation(
            &state,
            &need,
            &requirement,
            fixture.attempt.command().intent().operation(),
            TimestampMs::new(9),
            &fixture.correlation,
            &mut fixture.events.clone(),
        )
        .expect("match");
    assert_eq!(
        candidates.candidate_node_ids(),
        &[domain::NodeId::new("node-a").expect("bound owner")]
    );
    let proposal = fixture
        .controller
        .bridge
        .control()
        .propose_role_recovery(
            &state,
            &candidates,
            &requirement,
            domain::NodeId::new("node-a").expect("node"),
            vec![domain::ResourceId::new("cpu-a").expect("resource")],
            TimestampMs::new(9),
            &fixture.correlation,
            &mut fixture.events.clone(),
        )
        .expect("propose");
    (fixture, need, requirement, proposal)
}

/// Candidate and Commit revalidation reject a deployment that lost context-preserving repetition.
#[test]
fn replacement_matching_and_commit_revalidate_recovery_support() {
    let (mut fixture, need, requirement, proposal) = proposed_fixture();
    fixture.update_support(Some(("execution", "unsupported")), 10);
    let state = fixture.controller.bridge.state().clone();
    let candidates = fixture
        .controller
        .bridge
        .control()
        .match_stopped_recovery_candidates_for_operation(
            &state,
            &need,
            &requirement,
            fixture.attempt.command().intent().operation(),
            TimestampMs::new(10),
            &fixture.correlation,
            &mut fixture.events.clone(),
        )
        .expect("observable matching shortage");
    assert!(candidates.is_empty());
    let before = fixture.allocations();
    assert!(
        fixture
            .controller
            .bridge
            .control_mut()
            .commit_role_recovery(
                &state,
                &requirement,
                &proposal,
                TimestampMs::new(10),
                &fixture.correlation,
                &mut fixture.events.clone(),
            )
            .is_err()
    );
    assert_eq!(fixture.allocations(), before);
}

/// Stateful Rebind rejects changed support; the timer aborts only the unused replacement resources.
#[test]
fn stopped_rebind_requires_current_support_and_aborts_invalidated_commit() {
    let (mut fixture, need) = committed_fixture();
    let committed = fixture
        .controller
        .bridge
        .control()
        .pending_recovery_commitment_for_task(need.group_id(), need.task_ref(), need.role_id())
        .expect("pending commitment")
        .clone();
    assert!(
        fixture
            .controller
            .bridge
            .control_mut()
            .rebind_role(
                &committed,
                TimestampMs::new(10),
                &fixture.correlation,
                &mut fixture.events.clone(),
            )
            .is_err()
    );
    fixture.update_support(Some(("execution-group", "unsupported")), 10);
    let state = fixture.controller.bridge.state().clone();
    let before = fixture.allocations();
    assert!(
        fixture
            .controller
            .bridge
            .control_mut()
            .rebind_role_with_state(
                &state,
                &committed,
                TimestampMs::new(10),
                &fixture.correlation,
                &mut fixture.events.clone(),
            )
            .is_err()
    );
    assert_eq!(fixture.allocations(), before);
    resume_role_recovery(
        &mut fixture.controller,
        &need,
        TimestampMs::new(11),
        &fixture.correlation,
        &mut fixture.events.clone(),
    )
    .expect("abort unsupported commitment");
    assert!(
        fixture
            .controller
            .bridge
            .control()
            .pending_recovery_commitment_for_task(need.group_id(), need.task_ref(), need.role_id())
            .is_none()
    );
    assert_eq!(fixture.controller.bridge.attempt_history().len(), 1);
    assert_eq!(
        fixture
            .controller
            .bridge
            .control()
            .pending_role_recoveries()
            .len(),
        1
    );
}

/// Restore retains the original stop/commitment but cannot rebind using expired process-local eligibility.
pub(super) fn committed_recovery_resumes() {
    let (mut fixture, need) = committed_fixture();
    let checkpoint = fixture
        .controller
        .bridge
        .checkpoint_json()
        .expect("checkpoint");
    let allocations = fixture.allocations();
    fixture.controller.bridge = IntegrationRuntimeBridge::restore_from_checkpoint(
        &checkpoint,
        fixture.events.clone(),
        integration::GrpcNodeRouter::default(),
        TimestampMs::new(10),
    )
    .expect("restore");
    resume_role_recovery(
        &mut fixture.controller,
        &need,
        TimestampMs::new(10),
        &fixture.correlation,
        &mut fixture.events.clone(),
    )
    .expect("restored commitment waits for registration");
    assert!(
        fixture
            .controller
            .bridge
            .control()
            .pending_recovery_commitment_for_task(need.group_id(), need.task_ref(), need.role_id())
            .is_some()
    );
    assert_eq!(fixture.allocations(), allocations);
    assert_eq!(fixture.controller.bridge.attempt_history().len(), 1);
    assert!(
        fixture
            .controller
            .bridge
            .control()
            .group(need.group_id())
            .unwrap()
            .task_execution(need.task_ref())
            .unwrap()
            .assignments()
            .is_empty()
    );
}

/// A timed-out pending Commit aborts replacement resources without starting a new attempt.
#[test]
fn expired_recovery_aborts_pending_commit_without_rebind() {
    let (mut fixture, need) = committed_fixture();
    resume_role_recovery(
        &mut fixture.controller,
        &need,
        TimestampMs::new(105),
        &fixture.correlation,
        &mut fixture.events.clone(),
    )
    .expect("expired commitment aborts");
    assert!(
        fixture
            .controller
            .bridge
            .control()
            .pending_recovery_commitment_for_task(need.group_id(), need.task_ref(), need.role_id())
            .is_none()
    );
    assert!(fixture.allocations().allocations().is_empty());
    assert_eq!(fixture.controller.bridge.attempt_history().len(), 1);
    assert_eq!(
        fixture
            .controller
            .bridge
            .control()
            .pending_role_recoveries()
            .len(),
        1
    );
}

/// Closed recovery input and readonly views travel through the production HTTP handler.
#[tokio::test]
async fn recovery_http_requires_authorization_and_preserves_stop_fence() {
    let fixture = Fixture::new();
    let execution = fixture.attempt.execution_id().to_string();
    let events = fixture.events.clone();
    let controller = Arc::new(Mutex::new(fixture.controller));
    let path = format!("/v1/executions/{execution}/recover");
    let mut body = serde_json::json!({"schema_version": "roboguide.execution-recovery-command/v0.1", "expected_node_id": fixture.attempt.command().node_id(), "repeat_authorized": false, "timeout_ms": 1000, "max_replacements": 2});
    assert!(
        admission::request(
            &controller,
            &events,
            "POST",
            &path,
            body.to_string().as_bytes()
        )
        .await
        .0
        .contains("400")
    );
    body["repeat_authorized"] = true.into();
    body["expected_node_id"] = "wrong-node".into();
    assert!(
        admission::request(
            &controller,
            &events,
            "POST",
            &path,
            body.to_string().as_bytes()
        )
        .await
        .0
        .contains("409")
    );
    body["expected_node_id"] = fixture.attempt.command().node_id().as_str().into();
    let (status, response) = admission::request(
        &controller,
        &events,
        "POST",
        &path,
        body.to_string().as_bytes(),
    )
    .await;
    assert!(status.contains("202"), "{status}: {response}");
    assert_eq!(response["status"], "recovery_stop_requested");
    assert_eq!(
        response["stop_intent"]["confirmed_at_ms"],
        serde_json::Value::Null
    );
    let read = format!("/v1/executions/{execution}/recovery");
    assert_eq!(
        admission::request(&controller, &events, "GET", &read, b"")
            .await
            .1["disposition"],
        "AwaitingStop"
    );
    for value in ["garbage", "0", "86400001"] {
        let path = format!("/v1/executions/{execution}/progress?stall_after_ms={value}");
        assert!(
            admission::request(&controller, &events, "GET", &path, b"")
                .await
                .0
                .contains("400")
        );
    }
    let path = format!("/v1/executions/{execution}/progress");
    assert_eq!(
        admission::request(&controller, &events, "GET", &path, b"")
            .await
            .1["disposition"],
        "Unknown"
    );
    assert!(
        controller
            .lock()
            .expect("lock")
            .bridge
            .control()
            .pending_role_recoveries()
            .is_empty()
    );
    assert!(events.load_checkpoint().expect("load").is_some());
}
