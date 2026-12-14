//! Shared State and localization admission tests.

use super::*;

/// A Group view selects exact authorized exports and exposes receive-time freshness states.
#[test]
fn group_shared_view_uses_exact_export_schema_and_freshness() {
    check_group_view(&view_fixture(), domain::GroupViewField::Pose);
}

/// Exercises the same opaque State selection with a v0.12 observation and an unrelated export.
#[test]
fn observation_shared_view_preserves_exact_export_and_freshness() {
    let plan = crate::decode_mission_plan(&observation_document().to_string()).unwrap();
    check_group_view(&plan, domain::GroupViewField::Observation);
}

/// Verifies canonical serialization, the version fence and both nonblank State selectors.
#[test]
fn observation_binding_requires_v012_and_round_trips() {
    let document = observation_document();
    let plan = crate::decode_mission_plan(&document.to_string()).unwrap();
    assert_eq!(crate::mission_plan_document(&plan), document);
    for version in [
        domain::MISSION_PLAN_SCHEMA_V0_10,
        domain::MISSION_PLAN_SCHEMA_V0_11,
    ] {
        let mut old = document.clone();
        old["schema_version"] = version.into();
        let error = crate::decode_mission_plan(&old.to_string()).unwrap_err();
        assert!(
            error
                .to_string()
                .contains("observation requires MissionPlan v0.12"),
            "{error}"
        );
    }
    for key in ["state_export_id", "payload_schema"] {
        let mut invalid = document.clone();
        invalid["contexts"][0]["shared_view"]["bindings"][0][key] = " ".into();
        assert!(crate::decode_mission_plan(&invalid.to_string()).is_err());
        invalid["contexts"][0]["shared_view"]["bindings"][0]
            .as_object_mut()
            .unwrap()
            .remove(key);
        assert!(crate::decode_mission_plan(&invalid.to_string()).is_err());
    }
}

/// Upgrades the same fixture and checks version retention even before selecting an observation.
fn observation_document() -> serde_json::Value {
    let mut doc = crate::mission_plan_document(&view_fixture().with_v0_12_contract());
    let decoded = crate::decode_mission_plan(&doc.to_string()).unwrap();
    assert_eq!(decoded.schema_version(), domain::MISSION_PLAN_SCHEMA_V0_12);
    doc["contexts"][0]["shared_view"]["bindings"][0]["field"] = "observation".into();
    doc
}

/// Returns the legacy view used to compare exact State selection across versions.
fn view_fixture() -> domain::MissionPlan {
    let source =
        include_str!("../../../../../scenarios/execution-relations-v0.1/mission-plan.json");
    let mut document: serde_json::Value =
        serde_json::from_str(source).expect("relation fixture is JSON");
    document["schema_version"] = serde_json::json!(domain::MISSION_PLAN_SCHEMA_V0_4);
    document["contexts"][0]["coupling_mode"] = serde_json::json!("concurrent-cooperation");
    document["contexts"][0]["shared_view"] = serde_json::json!({
        "spatial_reference": {
            "map_id": "campus",
            "revision_id": "r1",
            "frame_id": "map"
        },
        "bindings": [
            {
                "context_role_id": "safety",
                "field": "pose",
                "state_export_id": "safety-pose",
                "payload_schema": "roboguide.pose/v1"
            },
            {"context_role_id": "safety", "field": "execution"}
        ],
        "include_freshness": true
    });
    crate::decode_mission_plan(&document.to_string()).expect("v0.4 plan validates")
}

/// Only satisfaction unlocks the dependent Task. Its Context can still read the
/// predecessor's original State after both Mission and bridge checkpoint recovery.
#[test]
fn sequential_handoff_preserves_predecessor_view_for_ready_successor() {
    use domain::GroupViewField::{Observation, Pose, Velocity};

    let mut doc = observation_document();
    let context = &mut doc["contexts"][0];
    context["coupling_mode"] = "sequential-handoff".into();
    context["relations"] = serde_json::json!([]);
    context["shared_view"] = serde_json::json!({
        "include_freshness": true,
        "bindings": [
            {"context_role_id":"safety", "field":"pose",
             "state_export_id":"safety-pose", "payload_schema":"roboguide.pose/v1"},
            {"context_role_id":"safety", "field":"velocity",
             "state_export_id":"safety-velocity", "payload_schema":"roboguide.velocity/v1"},
            {"context_role_id":"safety", "field":"observation",
             "state_export_id":"safety-observation", "payload_schema":"roboguide.observation/v1"}
        ]
    });
    // Group views select current assignments. Task-scoped assignments are released
    // at satisfaction, so the producer must remain bound to this Context.
    doc["tasks"][0]["roles"][0]["resource_scope"] = "context".into();
    doc["tasks"][1]["depends_on"] = serde_json::json!(["observe-safety"]);
    let plan = crate::decode_mission_plan(&doc.to_string()).unwrap();
    let mission = plan.goal().mission_id();
    let group = domain::ExecutionGroupId::new("handoff").unwrap();
    let correlation = CorrelationId::new("handoff-test").unwrap();
    let context = plan.contexts()[0].context_id();
    let predecessor = plan.task_graph().tasks()[0].requirement().task_ref();
    let successor = plan.task_graph().tasks()[1].requirement().task_ref();
    let (mut missions, mut bridge) = bind_view_source(&plan, &group, &correlation);
    bridge
        .register_execution_relations(&plan, &group, TimestampMs::new(4), &correlation)
        .unwrap();
    assert_eq!(
        bridge.coordination_readiness(&group, context),
        Some(runtime::CoordinationReadiness::Ready)
    );
    bridge
        .control
        .activate_task_execution(
            &group,
            predecessor,
            TimestampMs::new(5),
            &correlation,
            &mut bridge.events,
        )
        .unwrap();
    publish_view_state(&mut bridge, &correlation);
    missions
        .record_task_execution_completed(
            mission,
            predecessor,
            &mut bridge.control,
            TimestampMs::new(11),
            &correlation,
            &mut bridge.events,
        )
        .unwrap();
    assert!(missions.ready_tasks(mission, &bridge.control).is_empty());
    missions
        .satisfy_task_from_execution_report(
            mission,
            predecessor,
            &mut bridge.control,
            TimestampMs::new(12),
            &correlation,
            &mut bridge.events,
        )
        .unwrap();
    assert_eq!(
        missions.ready_tasks(mission, &bridge.control),
        std::slice::from_ref(successor)
    );

    let before = bridge
        .group_shared_view(&plan, &group, context, TimestampMs::new(13))
        .unwrap();
    let restored = IntegrationRuntimeBridge::restore_from_checkpoint(
        &bridge.checkpoint_json().unwrap(),
        InMemoryEventLog::new(),
        GrpcNodeRouter::default(),
        TimestampMs::new(20),
    )
    .unwrap();
    let missions =
        crate::MissionOrchestrator::restore_json(&missions.checkpoint_json().unwrap()).unwrap();
    missions
        .validate_control_authority(&restored.control)
        .unwrap();
    let recovered = missions.execution(mission).unwrap().plan();
    assert_eq!(recovered, &plan);
    restored
        .validate_execution_relations(recovered, &group)
        .unwrap();
    assert!(restored.relation_snapshots(&group).is_empty());
    let completed = restored
        .control
        .group(&group)
        .unwrap()
        .task_execution(predecessor)
        .unwrap();
    assert_eq!(
        completed.lifecycle(),
        domain::TaskExecutionLifecycle::Completed
    );
    let checkpoint = restored.checkpoint_json().unwrap();
    let snapshot = restored
        .group_shared_view(recovered, &group, context, TimestampMs::new(50))
        .unwrap();
    assert_eq!(snapshot, before);
    assert_eq!(snapshot.entries().len(), 3);
    for (field, export, value) in [
        (Pose, "safety-pose", serde_json::json!({"x":1})),
        (Velocity, "safety-velocity", serde_json::json!({"vx":2})),
        (
            Observation,
            "safety-observation",
            serde_json::json!({"clear":true}),
        ),
    ] {
        let entry = snapshot
            .entries()
            .iter()
            .find(|entry| entry.field() == field)
            .unwrap();
        assert_eq!(entry.task_ref(), predecessor);
        assert_eq!(entry.node_id().as_str(), "cane-a");
        assert_eq!(entry.state_export_id(), Some(export));
        assert_eq!(entry.record().unwrap().value(), &value);
        assert_eq!(entry.freshness(), Some(GroupViewFreshness::Fresh));
    }
    let expired = restored
        .group_shared_view(recovered, &group, context, TimestampMs::new(111))
        .unwrap();
    assert!(
        expired
            .entries()
            .iter()
            .all(|entry| entry.freshness() == Some(GroupViewFreshness::Stale))
    );
    assert_eq!(restored.checkpoint_json().unwrap(), checkpoint);
    assert_eq!(
        missions.ready_tasks(mission, &restored.control),
        std::slice::from_ref(successor)
    );
}

/// Admit the plan and bind its initially ready observer to the registered State source.
fn bind_view_source(
    plan: &domain::MissionPlan,
    group_id: &domain::ExecutionGroupId,
    correlation: &CorrelationId,
) -> (
    crate::MissionOrchestrator,
    IntegrationRuntimeBridge<InMemoryEventLog>,
) {
    let mut bridge = IntegrationRuntimeBridge::new(
        ControlPlane::new(),
        InMemorySharedNodeState::new(),
        InMemoryEventLog::new(),
        GrpcNodeRouter::default(),
    );
    bridge
        .consume(
            GrpcNodeEvent::Registered {
                certificate_digest: None,
                certificate_expires_at_ms: None,
                session_id: "session-view".to_string(),
                lease_id: "lease-view".to_string(),
                registration: NodeRegistration {
                    node_id: "cane-a".to_string(),
                    local_systems: vec![LocalSystemDescriptor {
                        id: "safety".to_string(),
                        runtime: Some(WireRuntime {
                            name: "safety-runtime".to_string(),
                            version: "1".to_string(),
                        }),
                        metadata: Default::default(),
                    }],
                    capabilities: vec![WireCapability {
                        kind: "observation".to_string(),
                        available: true,
                        contracts: vec!["safety.observe@v1".to_string()],
                        local_system_id: "safety".to_string(),
                    }],
                    sensors: Vec::new(),
                    resources: Vec::new(),
                    metadata: Default::default(),
                    node_contract_version: "roboguide.node.v0.3".to_string(),
                    state_exports: [
                        ("safety-pose", "pose"),
                        ("pose-shadow", "pose"),
                        ("safety-velocity", "velocity"),
                        ("safety-observation", "observation"),
                    ]
                    .into_iter()
                    .map(
                        |(export_id, field)| integration::grpc::v0_4::StateExportDescriptor {
                            export_id: export_id.to_string(),
                            local_system_id: "safety".to_string(),
                            object_class: integration::grpc::v0_4::StateObjectClass::Node as i32,
                            object_type: field.to_string(),
                            object_id: "cane-a".to_string(),
                            semantic: integration::grpc::v0_4::StateSemantic::Reported as i32,
                            payload_schema: format!("roboguide.{field}/v1"),
                            valid_for_ms: 100,
                        },
                    )
                    .collect(),
                    memory_providers: Vec::new(),
                    capability_profiles: Vec::new(),
                    operation_support: Vec::new(),
                },
            },
            TimestampMs::new(1),
            correlation,
        )
        .expect("node registration is accepted");
    bridge
        .consume(
            GrpcNodeEvent::NodeMessage {
                node_id: "cane-a".to_string(),
                session_id: "session-view".to_string(),
                message: integration::grpc::v0_4::NodeMessage {
                    message: Some(NodePayload::Heartbeat(integration::grpc::v0_4::Heartbeat {
                        session_id: "session-view".to_string(),
                        lease_id: "lease-view".to_string(),
                        sequence: 1,
                        status: Some(integration::grpc::v0_4::NodeStatus {
                            health: "online".to_string(),
                            detail: String::new(),
                        }),
                    })),
                },
            },
            TimestampMs::new(2),
            correlation,
        )
        .expect("online heartbeat is accepted");
    let mut missions = crate::MissionOrchestrator::new();
    missions
        .submit(
            plan.clone(),
            group_id.clone(),
            &mut bridge.control,
            TimestampMs::new(3),
            correlation,
            &mut bridge.events,
        )
        .unwrap();
    let requirement = plan.task_graph().tasks()[0].requirement();
    let role_id = requirement.roles()[0].role_id().clone();
    let candidates = bridge
        .control
        .match_capabilities(
            &bridge.state,
            requirement,
            TimestampMs::new(3),
            correlation,
            &mut bridge.events,
        )
        .expect("node matches exact observation contract");
    let proposal = bridge
        .control
        .propose(
            &bridge.state,
            requirement,
            &candidates,
            vec![domain::RoleAssignment::new(
                role_id,
                NodeId::new("cane-a").expect("node id is valid"),
                Vec::new(),
            )],
            TimestampMs::new(3),
            correlation,
            &mut bridge.events,
        )
        .expect("zero-resource proposal is valid");
    let committed = bridge
        .control
        .commit_with_state(
            &bridge.state,
            &proposal,
            TimestampMs::new(3),
            correlation,
            &mut bridge.events,
        )
        .expect("proposal commits");
    bridge
        .control
        .bind_task_execution_with_requirement(
            group_id,
            &committed,
            requirement,
            TimestampMs::new(3),
            correlation,
            &mut bridge.events,
        )
        .expect("Task binds to the State-producing node");

    (missions, bridge)
}

/// Publish distinct values and a decoy pose under one original receive clock.
fn publish_view_state(
    bridge: &mut IntegrationRuntimeBridge<InMemoryEventLog>,
    correlation: &CorrelationId,
) {
    bridge
        .consume(
            GrpcNodeEvent::NodeMessage {
                node_id: "cane-a".to_string(),
                session_id: "session-view".to_string(),
                message: integration::grpc::v0_4::NodeMessage {
                    message: Some(NodePayload::StateObservationBatch(
                        integration::grpc::v0_4::StateObservationBatch {
                            session_id: "session-view".to_string(),
                            sequence: 2,
                            observations: [
                                ("pose-shadow", r#"{"x":999}"#),
                                ("safety-pose", r#"{"x":1}"#),
                                ("safety-velocity", r#"{"vx":2}"#),
                                ("safety-observation", r#"{"clear":true}"#),
                            ]
                            .into_iter()
                            .map(
                                |(export_id, value)| integration::grpc::v0_4::StateObservation {
                                    export_id: export_id.to_string(),
                                    json_value: value.as_bytes().to_vec(),
                                    ..Default::default()
                                },
                            )
                            .collect(),
                        },
                    )),
                },
            },
            TimestampMs::new(10),
            correlation,
        )
        .expect("State evidence is accepted");
}

/// Drives registration, binding and State ingress for each selected field.
fn check_group_view(plan: &domain::MissionPlan, field: domain::GroupViewField) {
    let context_id = plan.contexts()[0].context_id().clone();
    let task = &plan.task_graph().tasks()[0];
    let requirement = task.requirement();
    let group_id = domain::ExecutionGroupId::new("group-view").expect("group id is valid");
    let correlation = CorrelationId::new("group-view-test").expect("correlation is valid");
    let (_, mut bridge) = bind_view_source(plan, &group_id, &correlation);

    let missing_coordination = bridge.execute_task_bound(
        "execution-without-coordination".to_string(),
        &group_id,
        requirement.task_ref(),
        requirement.roles()[0].role_id(),
        task.execution_intent(requirement.roles()[0].role_id())
            .expect("plan contains role intent")
            .clone(),
        TimestampMs::new(4),
        correlation.clone(),
    );
    assert!(matches!(
        missing_coordination,
        Err(IntegrationRuntimeError::CoordinationNotReady)
    ));

    let unknown = bridge
        .group_shared_view(plan, &group_id, &context_id, TimestampMs::new(4))
        .expect("Group view is readable before evidence arrives");
    assert_eq!(unknown.entries().len(), 2);
    assert_eq!(
        unknown.entries()[0].freshness(),
        Some(GroupViewFreshness::Unknown)
    );
    assert!(unknown.entries()[0].record().is_none());
    assert_eq!(
        unknown.entries()[0].spatial_verification(),
        Some(GroupSpatialVerification::Unknown)
    );
    assert_eq!(
        unknown.entries()[1].field(),
        domain::GroupViewField::Execution
    );
    assert_eq!(unknown.entries()[1].execution_status(), None);
    assert_eq!(unknown.entries()[1].state_export_id(), None);

    publish_view_state(&mut bridge, &correlation);
    let fresh = bridge
        .group_shared_view(plan, &group_id, &context_id, TimestampMs::new(50))
        .expect("fresh view is readable");
    assert_eq!(fresh.entries().len(), 2);
    assert_eq!(fresh.entries()[0].field(), field);
    assert_eq!(
        fresh.entries()[0].payload_schema(),
        Some("roboguide.pose/v1")
    );
    assert_eq!(fresh.entries()[0].state_export_id(), Some("safety-pose"));
    assert_eq!(
        fresh.entries()[0].freshness(),
        Some(GroupViewFreshness::Fresh)
    );
    assert_eq!(
        fresh.entries()[0]
            .record()
            .expect("selected evidence exists")
            .value(),
        &serde_json::json!({"x": 1})
    );
    let command = ExecutionCommand::new(
        requirement.mission_id().clone(),
        requirement.task_id().clone(),
        group_id.clone(),
        requirement.roles()[0].role_id().clone(),
        NodeId::new("cane-a").expect("node id is valid"),
        task.execution_intent(requirement.roles()[0].role_id())
            .expect("plan contains role intent")
            .clone(),
        correlation.clone(),
    );
    bridge
        .runtime
        .record_dispatched("execution-view".to_string(), command, Vec::new())
        .expect("Runtime dispatch is recorded");
    let evidence: domain::LocalizationVerificationEvidence =
        serde_json::from_value(serde_json::json!({
            "schema": domain::LOCALIZATION_EVIDENCE_SCHEMA_V0_1,
            "map_id": "campus",
            "revision_id": "r1",
            "content_digest": format!("sha256:{}", "a".repeat(64)),
            "byte_size": 1,
            "mission_id": requirement.mission_id().as_str(),
            "task_id": requirement.task_id().as_str(),
            "group_id": group_id.as_str(),
            "role_id": requirement.roles()[0].role_id().as_str(),
            "node_id": "cane-a",
            "execution_id": "execution-view",
            "local_attempt_id": "local-view",
            "active_local_map_id": "campus-r1",
            "mode": "localization",
            "pose_quality": {
                "metric": "translation_stddev",
                "value": "0.05",
                "threshold": "0.10",
                "unit": "m",
                "comparison": "at_most"
            },
            "frames": {"map": "map", "odom": "odom", "base": "base_link"},
            "anchor_id": "campus-origin",
            "source_observed_at_ms": 49
        }))
        .expect("strong localization evidence validates");
    bridge
        .observe_localization_evidence(&evidence, TimestampMs::new(50), &correlation)
        .expect("current-attempt localization evidence is accepted");
    let execution_view = bridge
        .group_shared_view(plan, &group_id, &context_id, TimestampMs::new(50))
        .expect("Runtime execution view is readable");
    assert_eq!(
        execution_view.entries()[1].execution_status(),
        Some(RemoteExecutionStatus::Accepted)
    );
    assert_eq!(
        execution_view.entries()[0].spatial_verification(),
        Some(GroupSpatialVerification::Verified)
    );
    assert_eq!(
        execution_view.entries()[0]
            .spatial_evidence()
            .map(SharedSpatialEvidence::execution_id),
        Some("execution-view")
    );
    let stale = bridge
        .group_shared_view(plan, &group_id, &context_id, TimestampMs::new(111))
        .expect("stale evidence remains inspectable");
    assert_eq!(
        stale.entries()[0].freshness(),
        Some(GroupViewFreshness::Stale)
    );
}

/// Current-attempt admission rejects superseded typed evidence before durable catalog append.
#[test]
fn localization_admission_rejects_superseded_attempt_provenance() {
    let mut bridge = IntegrationRuntimeBridge::new(
        ControlPlane::new(),
        InMemorySharedNodeState::new(),
        InMemoryEventLog::new(),
        GrpcNodeRouter::default(),
    );
    let correlation = CorrelationId::new("stale-localization-test").expect("correlation valid");
    let command = ExecutionCommand::new(
        domain::MissionId::new("mission-map").expect("mission valid"),
        domain::TaskId::new("localize").expect("task valid"),
        domain::ExecutionGroupId::new("group-map").expect("group valid"),
        domain::RoleId::new("localizer").expect("role valid"),
        NodeId::new("dog-a").expect("node valid"),
        domain::ExecutionIntent::new(
            CapabilityContractRef::new("spatial.map", "localize", "v0").expect("contract valid"),
            BTreeMap::new(),
        )
        .expect("intent valid"),
        correlation.clone(),
    );
    bridge
        .runtime
        .prepare_dispatch("attempt-old".to_string(), command.clone(), Vec::new())
        .expect("old attempt prepares");
    let replacement = ExecutionCommand::new(
        command.mission_id().clone(),
        command.task_ref().task_id().clone(),
        command.group_id().clone(),
        command.role_id().clone(),
        NodeId::new("dog-b").expect("node valid"),
        command.intent().clone(),
        correlation.clone(),
    );
    bridge
        .runtime
        .prepare_dispatch("attempt-new".to_string(), replacement, Vec::new())
        .expect("replacement attempt prepares");
    let evidence: domain::LocalizationVerificationEvidence =
        serde_json::from_value(serde_json::json!({
            "schema": domain::LOCALIZATION_EVIDENCE_SCHEMA_V0_1,
            "map_id": "campus",
            "revision_id": "r1",
            "content_digest": format!("sha256:{}", "a".repeat(64)),
            "byte_size": 1,
            "mission_id": command.mission_id(),
            "task_id": command.task_ref().task_id(),
            "group_id": command.group_id(),
            "role_id": command.role_id(),
            "node_id": command.node_id(),
            "execution_id": "attempt-old",
            "local_attempt_id": "local-old",
            "active_local_map_id": "campus-r1",
            "mode": "localization",
            "pose_quality": {
                "metric": "translation_stddev",
                "value": "0.05",
                "threshold": "0.10",
                "unit": "m",
                "comparison": "at_most"
            },
            "frames": {"map": "map", "odom": "odom", "base": "base_link"},
            "anchor_id": "campus-origin",
            "source_observed_at_ms": 49
        }))
        .expect("strong localization evidence validates");

    assert!(!bridge.localization_evidence_is_current(&evidence));
    bridge
        .observe_localization_evidence(&evidence, TimestampMs::new(50), &correlation)
        .expect("catalog replay may ignore historical evidence without mutating Runtime");
    assert!(
        bridge
            .runtime
            .shared_spatial_evidence(command.group_id(), command.task_ref(), command.role_id(),)
            .is_none()
    );
}
