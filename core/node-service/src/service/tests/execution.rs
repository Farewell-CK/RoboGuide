//! Node Service execution routing and restart tests.

use super::*;

/// Control-bound command reaches the local engine and terminates only on a local terminal fact.
#[tokio::test]
async fn control_bound_command_round_trips_through_generic_engine() {
    use control::{BoundedJointScheduler, ControlPlane};
    use domain::{
        ActorId, Capability, CapabilityContractRef, CapabilityKind, CorrelationId,
        ExecutionGroupId, ExecutionIntent, ExecutionSessionDescriptor, ExecutionSessionSlot,
        ExecutionValue, LocalRuntime, MissionId, NodeContractVersion, NodeHealth, NodeId,
        NodeRegistration as DomainRegistration, NodeStatus as DomainStatus, OperationRef,
        Resource as DomainResource, ResourceId, ResourceKind, RoleId, RoleRequirement, TaskId,
        TaskRequirement, TimestampMs,
    };
    use integration::GrpcIntegrationService;
    use integration::grpc::v0_4::CanonicalInvocation;
    use integration::grpc::v0_4::robo_guide_node_protocol_server::RoboGuideNodeProtocolServer;
    use orchestration::{IntegrationRuntimeBridge, RemoteExecutionStatus};
    use state::InMemorySharedNodeState;
    use testkit::InMemoryEventLog;

    let listener = tokio::net::TcpListener::bind("127.0.0.1:0")
        .await
        .expect("listener binds");
    let address = listener.local_addr().expect("listener address");
    let incoming = tokio_stream::wrappers::TcpListenerStream::new(listener);
    let (events, mut event_receiver) = tokio::sync::mpsc::unbounded_channel();
    let (grpc_service, router) = GrpcIntegrationService::new(events);
    let server = tokio::spawn(async move {
        tonic::transport::Server::builder()
            .add_service(RoboGuideNodeProtocolServer::new(grpc_service))
            .serve_with_incoming(incoming)
            .await
    });
    let terminal = Arc::new(AtomicBool::new(false));
    let dispatch_requests = Arc::new(std::sync::Mutex::new(Vec::new()));
    let state_dir = tempfile::tempdir().expect("state directory exists");
    let engine = crate::LocalIntegrationEngine::new(
        semantic_gated_catalog(format!("http://{address}"), state_dir.path().to_path_buf()),
        vec![Arc::new(GatedDriver::recording(
            Arc::clone(&terminal),
            Arc::clone(&dispatch_requests),
        )) as Arc<dyn LocalDriver>],
    )
    .expect("engine initializes");
    let node = NodeService::new(engine.clone());
    let node_task = tokio::spawn(async move { node.run_session().await });

    let now = TimestampMs::new(0);
    let correlation = CorrelationId::new("generic-loop-test").expect("correlation valid");
    let contract =
        CapabilityContractRef::new("mobility", "reach_region", "v1").expect("contract valid");
    let registration = DomainRegistration::new_with_contracts(
        NodeId::new("dog-a").expect("node valid"),
        LocalRuntime::new("configured-runtime", "1").expect("runtime valid"),
        NodeContractVersion::new(integration::grpc::v0_4::NODE_CONTRACT_VERSION)
            .expect("contract version valid"),
        vec![Capability::new(CapabilityKind::Mobility, true)],
        vec![contract.clone()],
        vec![
            DomainResource::new(
                ResourceId::new("base").expect("resource ID is valid"),
                ResourceKind::Space,
                1,
            )
            .expect("resource is valid"),
        ],
    );
    let mut control = ControlPlane::new();
    let mut state = InMemorySharedNodeState::new();
    let mut log = InMemoryEventLog::new();
    control
        .register_node(
            &mut state,
            registration,
            DomainStatus::new(NodeHealth::Online, now),
            now,
            &correlation,
            &mut log,
        )
        .expect("node registered");
    let role_id = RoleId::new("carrier").expect("role valid");
    let requirement = TaskRequirement::new(
        MissionId::new("mission-a").expect("mission valid"),
        TaskId::new("task-a").expect("task valid"),
        vec![RoleRequirement::new_with_actor_and_contract(
            role_id.clone(),
            ActorId::new("carrier").expect("actor valid"),
            CapabilityKind::Mobility,
            contract.clone(),
            Some(ResourceKind::Space),
        )],
    )
    .expect("requirement valid");
    let intent = ExecutionIntent::new_semantic(
        OperationRef::from(contract),
        "Reach the library region while preserving local navigation and safety authority",
        BTreeMap::from([(
            "region_id".to_string(),
            ExecutionValue::String("library".to_string()),
        )]),
    )
    .expect("intent valid");
    let mission_plan = single_task_plan(requirement.clone(), intent.clone());
    let group_id = ExecutionGroupId::new("group-a").expect("group valid");
    control
        .create_mission_group(group_id.clone(), &mission_plan, now, &correlation, &mut log)
        .expect("Mission Group registers");
    control
        .ready_task_execution(
            &group_id,
            requirement.task_ref(),
            now,
            &correlation,
            &mut log,
        )
        .expect("Task becomes ready");
    let candidates = control
        .match_capabilities(&state, &requirement, now, &correlation, &mut log)
        .expect("matching succeeds");
    let decision = BoundedJointScheduler::new()
        .schedule_task(
            &state,
            &requirement,
            &candidates,
            now,
            &correlation,
            &mut log,
        )
        .expect("scheduling succeeds");
    let proposal = control
        .propose(
            &state,
            &requirement,
            &candidates,
            decision.proposed_assignments(),
            now,
            &correlation,
            &mut log,
        )
        .expect("proposal succeeds");
    let committed = control
        .commit_with_state(&state, &proposal, now, &correlation, &mut log)
        .expect("commit succeeds");
    control
        .bind_task_execution_with_requirement(
            &group_id,
            &committed,
            &requirement,
            now,
            &correlation,
            &mut log,
        )
        .expect("Task bound");
    control
        .activate_task_execution(
            &group_id,
            requirement.task_ref(),
            now,
            &correlation,
            &mut log,
        )
        .expect("Task activates");

    let mut bridge = IntegrationRuntimeBridge::new(control, state, log, router);
    let registered = tokio::time::timeout(std::time::Duration::from_secs(2), event_receiver.recv())
        .await
        .expect("registration arrives")
        .expect("registration exists");
    let (registered, registration_completion) = registered.into_parts();
    bridge
        .consume(registered, TimestampMs::new(1), &correlation)
        .expect("registration consumed");
    registration_completion.accept();
    let heartbeat = tokio::time::timeout(std::time::Duration::from_secs(2), event_receiver.recv())
        .await
        .expect("post-registration heartbeat arrives")
        .expect("heartbeat exists");
    let (heartbeat, heartbeat_completion) = heartbeat.into_parts();
    bridge
        .consume(heartbeat, TimestampMs::new(2), &correlation)
        .expect("heartbeat consumed after route activation");
    heartbeat_completion.accept();
    let mut session = ExecutionSessionDescriptor {
        schema_version: "roboguide.execution-session/v0.1".to_string(),
        mission_id: requirement.mission_id().clone(),
        group_id: group_id.clone(),
        slots: vec![ExecutionSessionSlot {
            task_id: requirement.task_id().clone(),
            role_id: role_id.clone(),
            actor_id: ActorId::new("carrier").expect("actor valid"),
            dependencies: vec![],
            independent: true,
        }],
        digest: String::new(),
    };
    session.digest = session.canonical_digest().expect("session digest");
    let command = bridge
        .prepare_task_bound_with_session(
            "execution-e2e".to_string(),
            &group_id,
            requirement.task_ref(),
            &role_id,
            intent,
            Some(session.clone()),
            TimestampMs::new(3),
            correlation.clone(),
        )
        .expect("bound command prepares");
    bridge
        .flush_command_outboxes()
        .expect("persisted command routes");
    assert_eq!(command.node_id().as_str(), "dog-a");
    assert_eq!(command.session(), Some(&session));
    while bridge.execution_status("execution-e2e") != Some(RemoteExecutionStatus::Running) {
        let event = tokio::time::timeout(std::time::Duration::from_secs(2), event_receiver.recv())
            .await
            .expect("running event arrives")
            .expect("running event exists");
        let (event, completion) = event.into_parts();
        bridge
            .consume(event, TimestampMs::new(3), &correlation)
            .expect("running event consumed");
        completion.accept();
    }
    {
        let requests = dispatch_requests
            .lock()
            .expect("request sink remains available");
        assert_eq!(
            requests[0]
                .pointer("/invocation/operation")
                .and_then(serde_json::Value::as_str),
            Some("mobility.reach_region@v1")
        );
        assert_eq!(
            requests[0]
                .pointer("/invocation/objective")
                .and_then(serde_json::Value::as_str),
            Some("Reach the library region while preserving local navigation and safety authority")
        );
        assert_eq!(
            requests[0]
                .pointer("/invocation/execution_session/digest")
                .and_then(serde_json::Value::as_str),
            Some(session.digest.as_str())
        );
    }
    assert_ne!(
        bridge.execution_status("execution-e2e"),
        Some(RemoteExecutionStatus::Completed)
    );
    let competing = CanonicalInvocation {
        resource_grants_json: String::new(),
        mission_id: "mission-a".to_string(),
        task_id: "task-b".to_string(),
        group_id: "group-b".to_string(),
        role_id: "carrier".to_string(),
        capability_contract: "mobility.reach_region@v1".to_string(),
        parameters: Default::default(),
        intent: None,
    };
    assert!(matches!(
        engine.execute_with_session(
            "execution-competing".to_string(),
            competing.clone(),
            vec!["base".to_string()],
            &serde_json::to_string(&session).expect("session serializes"),
        ),
        Err(crate::EngineError::Protocol(_))
    ));
    assert!(matches!(
        engine.execute(
            "execution-competing".to_string(),
            competing.clone(),
            vec!["base".to_string()]
        ),
        Err(crate::EngineError::LocalLockConflict { .. })
    ));
    terminal.store(true, Ordering::SeqCst);
    while bridge.execution_status("execution-e2e") != Some(RemoteExecutionStatus::Completed) {
        let event = tokio::time::timeout(std::time::Duration::from_secs(2), event_receiver.recv())
            .await
            .expect("terminal event arrives")
            .expect("terminal event exists");
        let (event, completion) = event.into_parts();
        bridge
            .consume(event, TimestampMs::new(4), &correlation)
            .expect("terminal event consumed");
        completion.accept();
    }
    assert_eq!(
        engine
            .execute(
                "execution-competing".to_string(),
                competing,
                vec!["base".to_string()]
            )
            .expect("terminal execution releases local locks"),
        crate::ExecuteDisposition::Started
    );
    node_task.abort();
    server.abort();
}

/// Ambiguous pre-handle dispatches retain local locks after process restart.
#[tokio::test]
async fn reconciliation_required_execution_fences_local_resources_after_restart() {
    let state_dir = tempfile::tempdir().expect("state directory exists");
    let catalog = gated_catalog(
        "http://127.0.0.1:50051".to_string(),
        state_dir.path().to_path_buf(),
    );
    let journal_path = crate::journal_path(state_dir.path());
    let journal = crate::ExecutionJournal::open(&journal_path).expect("journal opens");
    let invocation = serde_json::json!({
        "mission_id": "mission-a",
        "task_id": "task-a",
        "group_id": "group-a",
        "role_id": "carrier",
        "capability_contract": "mobility.reach_region@v1",
        "parameters": {},
        "resource_ids": ["base"],
    });
    let workflow_digest = crate::engine::workflow_digest(
        &catalog,
        &catalog.capabilities()["mobility.reach_region@v1"],
        &invocation,
    )
    .expect("workflow identity computes");
    let spec = crate::ExecutionSpec::new(
        serde_json::to_vec(&invocation).expect("invocation serializes"),
        workflow_digest,
        vec!["base".to_string()],
    )
    .expect("execution spec is valid");
    assert!(matches!(
        journal
            .prepare_dispatch("ambiguous", &spec)
            .expect("dispatch is prepared"),
        crate::PrepareDispatch::Start(_)
    ));
    journal
        .authorize_local_dispatch("ambiguous")
        .expect("local dispatch is authorized");
    drop(journal);

    let engine = crate::LocalIntegrationEngine::new(
        catalog,
        vec![Arc::new(GatedDriver::new(Arc::new(AtomicBool::new(false)))) as Arc<dyn LocalDriver>],
    )
    .expect("engine reopens journal");
    engine.recover().expect("ambiguous execution is fenced");
    let snapshots = engine.snapshots().expect("restart ambiguity replays");
    assert_eq!(snapshots.len(), 1);
    assert_eq!(
        snapshots[0].phase,
        integration::grpc::v0_4::ExecutionPhase::Unknown as i32
    );
    assert!(
        !snapshots[0].reason.is_empty(),
        "restart ambiguity has diagnostic evidence"
    );
    let competing = integration::grpc::v0_4::CanonicalInvocation {
        resource_grants_json: String::new(),
        mission_id: "mission-a".to_string(),
        task_id: "task-a".to_string(),
        group_id: "group-a".to_string(),
        role_id: "carrier".to_string(),
        capability_contract: "mobility.reach_region@v1".to_string(),
        ..Default::default()
    };
    assert!(matches!(
        engine.execute(
            "new-execution".to_string(),
            competing,
            vec!["base".to_string()]
        ),
        Err(crate::EngineError::LocalLockConflict { .. })
    ));
}

/// A persisted local handle resumes status polling after restart without releasing its locks.
#[tokio::test]
async fn handle_bearing_dispatch_resumes_status_only_recovery_after_restart() {
    let state_dir = tempfile::tempdir().expect("state directory exists");
    let catalog = gated_catalog(
        "http://127.0.0.1:50051".to_string(),
        state_dir.path().to_path_buf(),
    );
    let journal_path = crate::journal_path(state_dir.path());
    let journal = crate::ExecutionJournal::open(&journal_path).expect("journal opens");
    let invocation = serde_json::json!({
        "mission_id": "mission-a",
        "task_id": "task-a",
        "group_id": "group-a",
        "role_id": "carrier",
        "capability_contract": "mobility.reach_region@v1",
        "parameters": {},
        "resource_ids": ["base"],
    });
    let workflow_digest = crate::engine::workflow_digest(
        &catalog,
        &catalog.capabilities()["mobility.reach_region@v1"],
        &invocation,
    )
    .expect("workflow identity computes");
    let spec = crate::ExecutionSpec::new(
        serde_json::to_vec(&invocation).expect("invocation serializes"),
        workflow_digest,
        vec!["base".to_string()],
    )
    .expect("execution spec is valid");
    assert!(matches!(
        journal
            .prepare_dispatch("handle-recovered", &spec)
            .expect("dispatch is prepared"),
        crate::PrepareDispatch::Start(_)
    ));
    journal
        .authorize_local_dispatch("handle-recovered")
        .expect("local dispatch is authorized");
    journal
        .record_local_handle("handle-recovered", "local-1")
        .expect("local handle persists");
    drop(journal);

    let engine = crate::LocalIntegrationEngine::new(
        catalog,
        vec![Arc::new(GatedDriver::new(Arc::new(AtomicBool::new(false)))) as Arc<dyn LocalDriver>],
    )
    .expect("engine reopens journal");
    let mut events = engine.subscribe();
    engine.recover().expect("known handle resumes polling");
    let event = tokio::time::timeout(std::time::Duration::from_secs(2), events.recv())
        .await
        .expect("running fact arrives")
        .expect("running fact exists");
    assert_eq!(event.execution_id, "handle-recovered");
    assert_eq!(
        event.phase,
        integration::grpc::v0_4::ExecutionPhase::Started
    );

    let competing = integration::grpc::v0_4::CanonicalInvocation {
        resource_grants_json: String::new(),
        mission_id: "mission-a".to_string(),
        task_id: "task-b".to_string(),
        group_id: "group-a".to_string(),
        role_id: "carrier".to_string(),
        capability_contract: "mobility.reach_region@v1".to_string(),
        ..Default::default()
    };
    assert!(matches!(
        engine.execute(
            "new-execution".to_string(),
            competing,
            vec!["base".to_string()]
        ),
        Err(crate::EngineError::LocalLockConflict { .. })
    ));
}

/// Builds one canonical invocation accepted by the status-reacquisition fixture.
fn flaky_status_invocation() -> integration::grpc::v0_4::CanonicalInvocation {
    integration::grpc::v0_4::CanonicalInvocation {
        resource_grants_json: String::new(),
        mission_id: "mission-status-reacquisition".to_string(),
        task_id: "navigate".to_string(),
        group_id: "group-status-reacquisition".to_string(),
        role_id: "navigator".to_string(),
        intent: Some(integration::grpc::v0_4::ExecutionIntent {
            operation: Some(integration::grpc::v0_4::OperationRef {
                namespace: "mobility".to_string(),
                name: "reach_region".to_string(),
                version: "v1".to_string(),
            }),
            objective: "reach the configured region".to_string(),
            parameters: Default::default(),
        }),
        ..Default::default()
    }
}

/// Waits until one local execution emits the requested phase and rejects false ambiguity.
async fn wait_for_local_phase(
    events: &mut tokio::sync::broadcast::Receiver<crate::LocalExecutionEvent>,
    expected: integration::grpc::v0_4::ExecutionPhase,
) {
    tokio::time::timeout(std::time::Duration::from_secs(3), async {
        loop {
            let event = events.recv().await.expect("local event stream stays open");
            assert_ne!(
                event.phase,
                integration::grpc::v0_4::ExecutionPhase::Unknown,
                "temporary status loss must not fabricate physical ambiguity"
            );
            if event.phase == expected {
                return;
            }
        }
    })
    .await
    .expect("expected local phase arrives within the bounded retry window");
}

/// Waits for one explicitly reported Unknown, rejecting other attempts and unexpected terminal facts.
async fn wait_for_reported_unknown(
    events: &mut tokio::sync::broadcast::Receiver<crate::LocalExecutionEvent>,
    execution_id: &str,
) -> crate::LocalExecutionEvent {
    use integration::grpc::v0_4::ExecutionPhase;

    tokio::time::timeout(std::time::Duration::from_secs(3), async {
        loop {
            let event = events.recv().await.expect("local event stream stays open");
            assert_eq!(
                event.execution_id, execution_id,
                "only the original attempt may report"
            );
            match event.phase {
                ExecutionPhase::Unknown => return event,
                ExecutionPhase::Accepted | ExecutionPhase::Started => {}
                unexpected => panic!("expected explicit Unknown before {unexpected:?}"),
            }
        }
    })
    .await
    .expect("explicit Unknown arrives within the bounded observation window")
}

/// Transport status failures are reacquired and a duplicate Execute never redispatches work.
#[tokio::test]
async fn status_transport_failure_reacquires_completed_without_redispatch() {
    let state_dir = tempfile::tempdir().expect("state directory exists");
    let driver = Arc::new(FlakyStatusDriver::new(
        3,
        StatusFault::Transport,
        "COMPLETED",
    ));
    let engine = crate::LocalIntegrationEngine::new(
        semantic_gated_catalog(
            "http://127.0.0.1:50051".to_string(),
            state_dir.path().to_path_buf(),
        ),
        vec![Arc::clone(&driver) as Arc<dyn LocalDriver>],
    )
    .expect("engine initializes");
    let mut events = engine.subscribe();
    let invocation = flaky_status_invocation();
    assert_eq!(
        engine
            .execute(
                "execution-status-transport".to_string(),
                invocation.clone(),
                vec!["base".to_string()],
            )
            .expect("first Execute starts"),
        crate::ExecuteDisposition::Started
    );
    assert!(matches!(
        engine
            .execute(
                "execution-status-transport".to_string(),
                invocation,
                vec!["base".to_string()],
            )
            .expect("exact duplicate is idempotent"),
        crate::ExecuteDisposition::DispatchPending | crate::ExecuteDisposition::Existing(_)
    ));
    wait_for_local_phase(
        &mut events,
        integration::grpc::v0_4::ExecutionPhase::Completed,
    )
    .await;
    assert_eq!(driver.dispatch_calls.load(Ordering::SeqCst), 1);
    assert_eq!(driver.status_calls.load(Ordering::SeqCst), 5);
}

/// A later original-handle result closes an Unknown fence without a Node restart or new Execute.
#[tokio::test]
async fn status_observation_continues_after_unknown_fence() {
    let state_dir = tempfile::tempdir().expect("state directory exists");
    let driver = Arc::new(FlakyStatusDriver::new(
        6,
        StatusFault::Transport,
        "COMPLETED",
    ));
    let engine = crate::LocalIntegrationEngine::new(
        semantic_gated_catalog(
            "http://127.0.0.1:50051".to_string(),
            state_dir.path().to_path_buf(),
        ),
        vec![Arc::clone(&driver) as Arc<dyn LocalDriver>],
    )
    .expect("engine initializes");
    let mut events = engine.subscribe();
    engine
        .execute(
            "execution-after-fence".to_string(),
            flaky_status_invocation(),
            vec!["base".to_string()],
        )
        .expect("Execute starts");
    tokio::time::timeout(std::time::Duration::from_secs(6), async {
        loop {
            if events.recv().await.expect("fact arrives").phase
                == integration::grpc::v0_4::ExecutionPhase::Unknown
            {
                break;
            }
        }
        assert_eq!(driver.dispatch_calls.load(Ordering::SeqCst), 1);
        loop {
            if events.recv().await.expect("terminal fact arrives").phase
                == integration::grpc::v0_4::ExecutionPhase::Completed
            {
                break;
            }
        }
    })
    .await
    .expect("original handle becomes terminal");
    assert_eq!(driver.dispatch_calls.load(Ordering::SeqCst), 1);
    assert_eq!(driver.status_calls.load(Ordering::SeqCst), 8);
}

/// Malformed status payloads are reacquired and preserve a true Failed terminal fact.
#[tokio::test]
async fn malformed_status_reacquires_true_failed_terminal() {
    let state_dir = tempfile::tempdir().expect("state directory exists");
    let driver = Arc::new(FlakyStatusDriver::new(
        1,
        StatusFault::MissingState,
        "FAILED",
    ));
    let engine = crate::LocalIntegrationEngine::new(
        semantic_gated_catalog(
            "http://127.0.0.1:50051".to_string(),
            state_dir.path().to_path_buf(),
        ),
        vec![Arc::clone(&driver) as Arc<dyn LocalDriver>],
    )
    .expect("engine initializes");
    let mut events = engine.subscribe();
    engine
        .execute(
            "execution-status-malformed".to_string(),
            flaky_status_invocation(),
            vec!["base".to_string()],
        )
        .expect("Execute starts");
    wait_for_local_phase(&mut events, integration::grpc::v0_4::ExecutionPhase::Failed).await;
    assert_eq!(driver.dispatch_calls.load(Ordering::SeqCst), 1);
}

/// Cancellation remains responsive while status observations are being reacquired.
#[tokio::test]
async fn cancellation_during_status_reacquisition_waits_for_true_cancelled_fact() {
    let state_dir = tempfile::tempdir().expect("state directory exists");
    let driver = Arc::new(FlakyStatusDriver::new(
        3,
        StatusFault::InvalidResponse,
        "COMPLETED",
    ));
    let engine = crate::LocalIntegrationEngine::new(
        semantic_gated_catalog(
            "http://127.0.0.1:50051".to_string(),
            state_dir.path().to_path_buf(),
        ),
        vec![Arc::clone(&driver) as Arc<dyn LocalDriver>],
    )
    .expect("engine initializes");
    let mut events = engine.subscribe();
    engine
        .execute(
            "execution-status-cancel".to_string(),
            flaky_status_invocation(),
            vec!["base".to_string()],
        )
        .expect("Execute starts");
    tokio::time::timeout(std::time::Duration::from_secs(1), async {
        while driver.status_calls.load(Ordering::SeqCst) == 0 {
            tokio::task::yield_now().await;
        }
    })
    .await
    .expect("first failed status read occurs");
    engine
        .cancel("execution-status-cancel")
        .expect("cancel request is admitted independently");
    wait_for_local_phase(
        &mut events,
        integration::grpc::v0_4::ExecutionPhase::Cancelled,
    )
    .await;
    assert!(driver.cancellation_requested.load(Ordering::SeqCst));
    assert_eq!(driver.dispatch_calls.load(Ordering::SeqCst), 1);
}

/// A permanently unavailable status route eventually enters explicit reconciliation.
#[tokio::test]
async fn exhausted_status_reacquisition_is_bounded_and_fenced() {
    let state_dir = tempfile::tempdir().expect("state directory exists");
    let driver = Arc::new(FlakyStatusDriver::new(
        10,
        StatusFault::Transport,
        "COMPLETED",
    ));
    let engine = crate::LocalIntegrationEngine::new(
        semantic_gated_catalog(
            "http://127.0.0.1:50051".to_string(),
            state_dir.path().to_path_buf(),
        ),
        vec![Arc::clone(&driver) as Arc<dyn LocalDriver>],
    )
    .expect("engine initializes");
    let mut events = engine.subscribe();
    engine
        .execute(
            "execution-status-exhausted".to_string(),
            flaky_status_invocation(),
            vec!["base".to_string()],
        )
        .expect("Execute starts");
    let event = tokio::time::timeout(std::time::Duration::from_secs(3), async {
        loop {
            let event = events.recv().await.expect("local event stream stays open");
            if event.phase == integration::grpc::v0_4::ExecutionPhase::Unknown {
                return event;
            }
        }
    })
    .await
    .expect("bounded status budget eventually fences the attempt");
    assert!(event.reason.contains("5 consecutive attempt"));
    assert_eq!(driver.status_calls.load(Ordering::SeqCst), 5);
    assert_eq!(driver.dispatch_calls.load(Ordering::SeqCst), 1);
}

/// Explicit ambiguity immediately persists the native reason and retains the original attempt locks.
#[tokio::test]
async fn explicit_unknown_preserves_detail_and_locks_without_redispatch() {
    let state_dir = tempfile::tempdir().expect("state directory exists");
    let driver = Arc::new(FlakyStatusDriver::new(
        usize::MAX,
        StatusFault::ReportedUnknown,
        "COMPLETED",
    ));
    let engine = crate::LocalIntegrationEngine::new(
        semantic_gated_catalog(
            "http://127.0.0.1:50051".to_string(),
            state_dir.path().to_path_buf(),
        ),
        vec![Arc::clone(&driver) as Arc<dyn LocalDriver>],
    )
    .expect("engine initializes");
    let mut events = engine.subscribe();
    let invocation = flaky_status_invocation();
    engine
        .execute(
            "explicit-unknown".to_string(),
            invocation.clone(),
            vec!["base".to_string()],
        )
        .expect("original Execute starts once");
    let event = wait_for_reported_unknown(&mut events, "explicit-unknown").await;
    assert_eq!(event.execution_id, "explicit-unknown");
    assert_eq!(
        event.reason,
        "abort replied; physical stop remains unverified"
    );
    let journal = engine.owned_journal();
    let record = journal.get("explicit-unknown").unwrap().unwrap();
    assert_eq!(
        record.status(),
        crate::JournalStatus::ReconciliationRequired
    );
    assert_eq!(record.reason(), event.reason);
    assert_eq!(record.local_handle(), Some("local-flaky"));
    assert!(!record.status().is_terminal());
    assert!(matches!(
        engine.execute(
            "explicit-unknown".to_string(),
            invocation.clone(),
            vec!["base".to_string()]
        ),
        Ok(crate::ExecuteDisposition::Existing(_))
    ));
    assert!(matches!(
        engine.execute(
            "competing-unknown".to_string(),
            invocation,
            vec!["base".to_string()]
        ),
        Err(crate::EngineError::LocalLockConflict { .. })
    ));
    tokio::time::timeout(std::time::Duration::from_secs(1), async {
        while driver.status_calls.load(Ordering::SeqCst) < 3 {
            tokio::task::yield_now().await;
        }
    })
    .await
    .expect("the same original handle remains observable");
    let repeated = journal.get("explicit-unknown").unwrap().unwrap();
    assert_eq!(
        repeated.sequence(),
        record.sequence(),
        "identical Unknown reports are idempotent"
    );
    assert_eq!(driver.dispatch_calls.load(Ordering::SeqCst), 1);
    assert!(
        driver
            .status_handles
            .lock()
            .unwrap()
            .iter()
            .all(|body| { body == &serde_json::json!({"execution_id": "local-flaky"}) })
    );
}

/// Read-only original-handle polling can later report a real terminal fact after explicit ambiguity.
#[tokio::test]
async fn explicit_unknown_reacquires_original_terminal_without_redispatch() {
    let state_dir = tempfile::tempdir().expect("state directory exists");
    let driver = Arc::new(FlakyStatusDriver::new(
        1,
        StatusFault::ReportedUnknown,
        "FAILED",
    ));
    let engine = crate::LocalIntegrationEngine::new(
        semantic_gated_catalog(
            "http://127.0.0.1:50051".to_string(),
            state_dir.path().to_path_buf(),
        ),
        vec![Arc::clone(&driver) as Arc<dyn LocalDriver>],
    )
    .expect("engine initializes");
    let mut events = engine.subscribe();
    engine
        .execute(
            "explicit-unknown-terminal".to_string(),
            flaky_status_invocation(),
            vec!["base".to_string()],
        )
        .expect("original Execute starts");
    wait_for_reported_unknown(&mut events, "explicit-unknown-terminal").await;
    wait_for_local_phase(&mut events, integration::grpc::v0_4::ExecutionPhase::Failed).await;
    assert_eq!(driver.dispatch_calls.load(Ordering::SeqCst), 1);
    assert_eq!(driver.status_calls.load(Ordering::SeqCst), 3);
    assert!(
        driver
            .status_handles
            .lock()
            .unwrap()
            .iter()
            .all(|body| { body == &serde_json::json!({"execution_id": "local-flaky"}) })
    );
}

/// A real local runtime restart preserves explicit Unknown and resumes status without new Execute.
#[test]
fn explicit_unknown_survives_restart_without_redispatch() {
    let state_dir = tempfile::tempdir().expect("state directory exists");
    let driver = Arc::new(FlakyStatusDriver::new(
        usize::MAX,
        StatusFault::ReportedUnknown,
        "COMPLETED",
    ));
    {
        let runtime = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .unwrap();
        runtime.block_on(async {
            let engine = crate::LocalIntegrationEngine::new(
                semantic_gated_catalog(
                    "http://127.0.0.1:50051".to_string(),
                    state_dir.path().to_path_buf(),
                ),
                vec![Arc::clone(&driver) as Arc<dyn LocalDriver>],
            )
            .expect("first engine opens");
            let mut events = engine.subscribe();
            engine
                .execute(
                    "restart-explicit-unknown".to_string(),
                    flaky_status_invocation(),
                    vec!["base".to_string()],
                )
                .unwrap();
            wait_for_reported_unknown(&mut events, "restart-explicit-unknown").await;
        });
    }
    let status_calls_before_restart = driver.status_calls.load(Ordering::SeqCst);
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .unwrap();
    runtime.block_on(async {
        let engine = crate::LocalIntegrationEngine::new(
            semantic_gated_catalog(
                "http://127.0.0.1:50051".to_string(),
                state_dir.path().to_path_buf(),
            ),
            vec![Arc::clone(&driver) as Arc<dyn LocalDriver>],
        )
        .expect("second engine reopens the original SQL journal");
        let record = engine
            .owned_journal()
            .get("restart-explicit-unknown")
            .unwrap()
            .unwrap();
        assert_eq!(
            record.status(),
            crate::JournalStatus::ReconciliationRequired
        );
        assert_eq!(record.local_handle(), Some("local-flaky"));
        assert_eq!(
            record.reason(),
            "abort replied; physical stop remains unverified"
        );
        let snapshot = engine.snapshots().unwrap().pop().unwrap();
        assert_eq!(
            snapshot.phase,
            integration::grpc::v0_4::ExecutionPhase::Unknown as i32
        );
        assert_eq!(snapshot.reason, record.reason());
        engine
            .recover()
            .expect("only original-handle status polling resumes");
        tokio::time::timeout(std::time::Duration::from_secs(1), async {
            while driver.status_calls.load(Ordering::SeqCst) == status_calls_before_restart {
                tokio::task::yield_now().await;
            }
        })
        .await
        .expect("status is read after restart");
        assert!(matches!(
            engine.execute(
                "restart-explicit-unknown".to_string(),
                flaky_status_invocation(),
                vec!["base".to_string()]
            ),
            Ok(crate::ExecuteDisposition::Existing(_))
        ));
        assert!(matches!(
            engine.execute(
                "restart-competing".to_string(),
                flaky_status_invocation(),
                vec!["base".to_string()]
            ),
            Err(crate::EngineError::LocalLockConflict { .. })
        ));
        assert_eq!(driver.dispatch_calls.load(Ordering::SeqCst), 1);
        assert!(
            driver
                .status_handles
                .lock()
                .unwrap()
                .iter()
                .all(|body| { body == &serde_json::json!({"execution_id": "local-flaky"}) })
        );
    });
}

/// Concurrent deliveries for one physical intent converge at journal admission and at the driver.
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn audit_concurrent_execute_has_one_driver_start_and_one_journal_handle() {
    let dir = tempfile::tempdir().unwrap();
    let driver = Arc::new(FlakyStatusDriver::new(
        0,
        StatusFault::Transport,
        "COMPLETED",
    ));
    let engine = Arc::new(
        crate::LocalIntegrationEngine::new(
            semantic_gated_catalog("http://127.0.0.1:50051".into(), dir.path().into()),
            vec![Arc::clone(&driver) as Arc<dyn LocalDriver>],
        )
        .unwrap(),
    );
    let mut facts = engine.subscribe();
    let barrier = Arc::new(tokio::sync::Barrier::new(2));
    let mut workers = Vec::new();
    for _ in 0..2 {
        let barrier = barrier.clone();
        let engine = engine.clone();
        workers.push(tokio::spawn(async move {
            barrier.wait().await;
            engine
                .execute(
                    "one-intent".into(),
                    flaky_status_invocation(),
                    vec!["base".into()],
                )
                .unwrap()
        }));
    }
    let mut admitted = 0;
    for worker in workers {
        match worker.await.unwrap() {
            crate::ExecuteDisposition::Started => admitted += 1,
            crate::ExecuteDisposition::DispatchPending => {}
            crate::ExecuteDisposition::Existing(snapshot) => {
                assert_eq!(snapshot.execution_id, "one-intent")
            }
        }
    }
    wait_for_local_phase(
        &mut facts,
        integration::grpc::v0_4::ExecutionPhase::Completed,
    )
    .await;
    assert_eq!(admitted, 1);
    assert_eq!(driver.dispatch_calls.load(Ordering::SeqCst), 1);
    let journal = engine.owned_journal();
    assert_eq!(journal.terminal_records().unwrap().len(), 1);
    let record = journal.get("one-intent").unwrap().unwrap();
    assert_eq!(record.local_handle(), Some("local-flaky"));
    assert_eq!(record.status(), crate::JournalStatus::Completed);
}
