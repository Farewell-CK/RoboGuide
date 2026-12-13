//! Read-only Controller HTTP inventory and State view projections.

use crate::*;

/// Returns one stable Mission contract spelling for a Runtime relation family.
pub(super) fn relation_kind_name(kind: domain::ExecutionRelationKind) -> &'static str {
    match kind {
        domain::ExecutionRelationKind::RequiresActive => "requires-active",
        domain::ExecutionRelationKind::GroupMemberState => "group-member-state",
        domain::ExecutionRelationKind::SharedSpatialReference => "shared-spatial-reference",
        domain::ExecutionRelationKind::RelativePose => "relative-pose",
        domain::ExecutionRelationKind::RelativeDistance => "relative-distance",
        domain::ExecutionRelationKind::StateRequirement => "state-requirement",
        domain::ExecutionRelationKind::FreshnessRequirement => "freshness-requirement",
    }
}

/// Formats one live Runtime relation snapshot for Mission and reconciliation HTTP responses.
pub(super) fn relation_snapshot_json(
    snapshot: &runtime::RuntimeRelationSnapshot,
) -> serde_json::Value {
    let relation = snapshot.relation();
    serde_json::json!({
        "id": relation.relation_id().as_str(),
        "kind": relation_kind_name(relation.kind()),
        "source": {
            "task_id": relation.source_task_ref().task_id().as_str(),
            "role_id": relation.source_role_id().as_str(),
            "execution_id": snapshot.source_execution_id(),
        },
        "target": {
            "task_id": relation.target_task_ref().task_id().as_str(),
            "role_id": relation.target_role_id().as_str(),
            "execution_id": snapshot.target_execution_id(),
        },
        "state": format!("{:?}", snapshot.state()),
        "reconciliation_required": snapshot.reconciliation_required(),
    })
}

/// Projects a read-only Group shared-view snapshot with freshness and spatial verification status.
pub(super) fn group_shared_view_json(
    mission_id: &domain::MissionId,
    observed_at: domain::TimestampMs,
    snapshot: &orchestration::GroupSharedViewSnapshot,
) -> serde_json::Value {
    let entries = snapshot
        .entries()
        .iter()
        .map(|entry| {
            let field = match entry.field() {
                domain::GroupViewField::Pose => "pose",
                domain::GroupViewField::Velocity => "velocity",
                domain::GroupViewField::Observation => "observation",
                domain::GroupViewField::Execution => "execution",
            };
            serde_json::json!({
                "task_id": entry.task_ref().task_id().as_str(),
                "role_id": entry.role_id().as_str(),
                "node_id": entry.node_id().as_str(),
                "field": field,
                "state_export_id": entry.state_export_id(),
                "payload_schema": entry.payload_schema(),
                "execution_status": entry.execution_status().map(|status| format!("{status:?}")),
                "freshness": entry.freshness().map(|freshness| format!("{freshness:?}")),
                "record": entry.record(),
                "spatial_verification": entry
                    .spatial_verification()
                    .map(|verification| format!("{verification:?}")),
                "spatial_evidence": entry.spatial_evidence().map(|evidence| {
                    serde_json::json!({
                        "execution_id": evidence.execution_id(),
                        "node_id": evidence.node_id().as_str(),
                        "map_id": evidence.selector().map_id().as_str(),
                        "revision_id": evidence.selector().revision_id().as_str(),
                        "frame_id": evidence.frame_id(),
                        "received_at_ms": evidence.received_at().as_millis(),
                    })
                }),
            })
        })
        .collect::<Vec<_>>();
    serde_json::json!({
        "schema_version": "roboguide.group-shared-view/v0.1",
        "mission_id": mission_id.as_str(),
        "group_id": snapshot.group_id().as_str(),
        "context_id": snapshot.context_id().as_str(),
        "observed_at_ms": observed_at.as_millis(),
        "spatial_reference": snapshot.spatial_reference().map(|reference| {
            serde_json::json!({
                "map_id": reference.selector().map_id().as_str(),
                "revision_id": reference.selector().revision_id().as_str(),
                "frame_id": reference.frame_id(),
            })
        }),
        "entries": entries,
    })
}
/// Projects current Shared Node State for Mission Intelligence without adding decision authority.
pub(crate) fn inventory_json(
    state: &state::InMemorySharedNodeState,
    observed_at: domain::TimestampMs,
) -> serde_json::Value {
    let nodes = state
        .snapshots()
        .into_iter()
        .map(|snapshot| {
            let registration = snapshot.registration();
            serde_json::json!({
                "node_id": snapshot.node_id().as_str(),
                "reported_health": format!("{:?}", snapshot.reported_status().health()),
                "source_observed_at_ms": snapshot.reported_status().observed_at().as_millis(),
                "received_at_ms": snapshot.reported_status_received_at().as_millis(),
                "liveness": format!("{:?}", snapshot.liveness().liveness()),
                "liveness_observed_at_ms": snapshot.liveness().observed_at().as_millis(),
                "capabilities": registration.capabilities().iter().map(|capability| {
                    serde_json::json!({
                        "kind": format!("{:?}", capability.kind()).to_ascii_lowercase(),
                        "available": capability.is_available(),
                    })
                }).collect::<Vec<_>>(),
                "contracts": registration.supported_contracts().iter()
                    .filter(|contract| registration.contract_is_available(contract))
                    .map(ToString::to_string)
                    .collect::<Vec<_>>(),
                "resources": registration.resources().iter().map(|resource| {
                    let mut value = serde_json::json!({
                        "resource_id": resource.id().as_str(),
                        "kind": format!("{:?}", resource.kind()).to_ascii_lowercase(),
                        "capacity": resource.capacity(),
                    });
                    if resource.allocation_mode() == domain::ResourceAllocationMode::Divisible {
                        value["allocation_mode"] = serde_json::json!(resource.allocation_mode());
                        value["resource_class"] = serde_json::json!(resource.resource_class());
                    }
                    value
                }).collect::<Vec<_>>(),
            })
        })
        .collect::<Vec<_>>();
    serde_json::json!({
        "schema_version": "roboguide.inventory/v0.1",
        "observed_at_ms": observed_at.as_millis(),
        "nodes": nodes,
    })
}

/// Describes built-in read adapters and selectively registered node providers.
pub(super) fn state_providers_json(
    controller: &ControllerState,
    tenant: Option<&str>,
) -> serde_json::Value {
    let built_in = [
        ("mission-orchestrator", "desired"),
        ("control-plane", "committed"),
        ("shared-node-state", "reported,observed"),
        ("runtime-orchestration", "derived"),
    ]
    .into_iter()
    .map(|(provider_id, semantics)| {
        serde_json::json!({
            "provider_id": provider_id,
            "owner": "roboguide",
            "semantics": semantics.split(',').collect::<Vec<_>>(),
            "writable_via_state_api": false,
        })
    })
    .collect::<Vec<_>>();
    let nodes = controller
        .bridge
        .state()
        .snapshots()
        .into_iter()
        .filter(|snapshot| {
            tenant.is_none_or(|tenant| {
                controller.bridge.control().state_source_visible_to_tenant(
                    &domain::StateSource::Node {
                        node_id: snapshot.node_id().clone(),
                        local_system_id: domain::LocalSystemId::new("registration")
                            .expect("fixed identity"),
                    },
                    tenant,
                )
            })
        })
        .map(|snapshot| {
            let registration = snapshot.registration();
            serde_json::json!({
                "node_id": snapshot.node_id().as_str(),
                "state_exports": registration.state_exports(),
            })
        })
        .collect::<Vec<_>>();
    serde_json::json!({
        "schema": "roboguide.state-provider-catalog/v0.1",
        "built_in": built_in,
        "nodes": nodes,
        "belief_providers": controller.bridge.control().belief_policy_registry().into_iter()
            .flat_map(|registry| registry.policies.values()).filter(|policy| tenant.is_none_or(|tenant| policy.tenant_id == tenant))
            .map(|policy| serde_json::json!({"provider_id":format!("belief/{}/{}",policy.tenant_id,policy.policy_id),
                "policy_id":policy.policy_id,"revision":policy.revision,"enabled":policy.enabled,"algorithm":policy.algorithm,
                "minimum_sources":policy.minimum_sources,"payload_schema":"roboguide.belief/v0.1","writable_via_state_api":false})).collect::<Vec<_>>(),
    })
}

/// Describes the generic catalog and selectively registered node Memory providers.
pub(super) fn memory_providers_json(controller: &ControllerState) -> serde_json::Value {
    let nodes = controller
        .bridge
        .state()
        .snapshots()
        .into_iter()
        .map(|snapshot| {
            serde_json::json!({
                "node_id": snapshot.node_id().as_str(),
                "providers": snapshot.registration().memory_providers(),
            })
        })
        .collect::<Vec<_>>();
    serde_json::json!({
        "schema": "roboguide.memory-provider-catalog/v0.1",
        "built_in": [{
            "provider_id": "artifact-memory-catalog",
            "owner": "roboguide",
            "kinds": ["execution", "spatial", "semantic", "experience", "artifact"],
            "content_plane": "artifact-cas",
        }],
        "nodes": nodes,
    })
}

/// Federates only trusted tenant-owned Node, Mission, Group and named producer evidence before query filters.
pub(super) fn state_records_json_with_tenant(
    controller: &ControllerState,
    now: domain::TimestampMs,
    query: &std::collections::BTreeMap<&str, &str>,
    tenant: Option<&str>,
) -> serde_json::Value {
    let mut records = Vec::new();
    for mission_id in controller.orchestrator.mission_ids() {
        if tenant.is_some_and(|tenant| {
            controller.bridge.control().mission_tenant(&mission_id) != Some(tenant)
        }) {
            continue;
        }
        let execution = controller
            .orchestrator
            .execution(&mission_id)
            .expect("Mission identity came from the same orchestrator");
        records.push(state_view_record(
            "roboguide",
            "mission",
            mission_id.as_str(),
            "desired",
            "roboguide:mission-orchestrator",
            "accepted-plan",
            serde_json::json!({
                "objective": execution.plan().goal().objective(),
                "task_ids": execution.plan().task_graph().tasks().iter()
                    .map(|task| task.task_id().as_str())
                    .collect::<Vec<_>>(),
                "schema": execution.plan().schema_version(),
            }),
            None,
        ));
        records.push(state_view_record(
            "roboguide",
            "mission",
            mission_id.as_str(),
            "derived",
            "roboguide:runtime-orchestration",
            "mission-lifecycle",
            serde_json::json!({"lifecycle": format!("{:?}", execution.lifecycle())}),
            None,
        ));
    }
    for group_id in controller.bridge.control().group_ids() {
        let Some(group) = controller.bridge.control().group(&group_id) else {
            continue;
        };
        if tenant.is_some_and(|tenant| {
            controller
                .bridge
                .control()
                .mission_tenant(group.mission_id())
                != Some(tenant)
        }) {
            continue;
        }
        records.push(state_view_record(
            "roboguide",
            "execution_group",
            group_id.as_str(),
            "committed",
            "roboguide:control-plane",
            "group-commitment",
            serde_json::json!({
                "mission_id": group.mission_id().as_str(),
                "lifecycle": format!("{:?}", group.lifecycle()),
                "assignments": group.assignments().iter().map(|assignment| serde_json::json!({
                    "role_id": assignment.role_id().as_str(),
                    "node_id": assignment.node_id().as_str(),
                    "resource_ids": assignment.resource_ids().iter()
                        .map(|resource| resource.as_str()).collect::<Vec<_>>(),
                })).chain(group.task_executions().flat_map(|task| task.assignments().iter().map(|assignment| serde_json::json!({
                    "task_id": task.task_ref().task_id().as_str(),
                    "role_id": assignment.role_id().as_str(),
                    "node_id": assignment.node_id().as_str(),
                    "resource_ids": assignment.resource_ids().iter()
                        .map(|resource| resource.as_str()).collect::<Vec<_>>(),
                })))).collect::<Vec<_>>(),
            }),
            None,
        ));
    }
    for snapshot in controller.bridge.state().snapshots() {
        if tenant.is_some_and(|tenant| {
            !controller.bridge.control().state_source_visible_to_tenant(
                &domain::StateSource::Node {
                    node_id: snapshot.node_id().clone(),
                    local_system_id: domain::LocalSystemId::new("registration")
                        .expect("fixed identity"),
                },
                tenant,
            )
        }) {
            continue;
        }
        records.push(state_view_record(
            "node",
            "node",
            snapshot.node_id().as_str(),
            "reported",
            &format!("node:{}/registration", snapshot.node_id()),
            "health",
            serde_json::json!({
                "health": format!("{:?}", snapshot.reported_status().health()).to_ascii_lowercase(),
                "source_observed_at_ms": snapshot.reported_status().observed_at().as_millis(),
                "received_at_ms": snapshot.reported_status_received_at().as_millis(),
            }),
            None,
        ));
        records.push(state_view_record(
            "node",
            "node",
            snapshot.node_id().as_str(),
            "observed",
            "roboguide:shared-node-state",
            "liveness",
            serde_json::json!({
                "liveness": format!("{:?}", snapshot.liveness().liveness()).to_ascii_lowercase(),
                "observed_at_ms": snapshot.liveness().observed_at().as_millis(),
            }),
            None,
        ));
    }
    for record in controller.bridge.state_records().records() {
        if tenant.is_some_and(|tenant| {
            !controller
                .bridge
                .control()
                .state_source_visible_to_tenant(record.key().source(), tenant)
        }) {
            continue;
        }
        let key = record.key();
        records.push(state_view_record(
            &format!("{:?}", key.object().class()).to_ascii_lowercase(),
            key.object().object_type(),
            key.object().object_id(),
            &format!("{:?}", key.semantic()).to_ascii_lowercase(),
            &key.source().to_string(),
            key.channel_id(),
            serde_json::json!({
                "payload_schema": record.payload_schema(),
                "value": record.value(),
                "source_observed_at_ms": record.source_observed_at().map(domain::TimestampMs::as_millis),
                "received_at_ms": record.received_at().as_millis(),
                "valid_for_ms": record.valid_for_ms(),
                "confidence_millionths": record.confidence_millionths(),
                "source_epoch": record.source_epoch(),
                "sequence": record.sequence(),
            }),
            Some(record.is_stale_at(now)),
        ));
    }
    records.retain(|record| state_record_matches(record, query));
    serde_json::json!({
        "schema": "roboguide.state-query/v0.1",
        "observed_at_ms": now.as_millis(),
        "records": records,
    })
}

/// Creates one common read-facade envelope without moving authority into the API layer.
#[allow(clippy::too_many_arguments)]
pub(crate) fn state_view_record(
    object_class: &str,
    object_type: &str,
    object_id: &str,
    semantic: &str,
    source: &str,
    channel_id: &str,
    value: serde_json::Value,
    stale: Option<bool>,
) -> serde_json::Value {
    serde_json::json!({
        "object": {
            "class": object_class,
            "object_type": object_type,
            "object_id": object_id,
        },
        "semantic": semantic,
        "source": source,
        "channel_id": channel_id,
        "value": value,
        "stale": stale,
    })
}

/// Applies exact simple query filters while retaining stale records unless explicitly excluded.
pub(crate) fn state_record_matches(
    record: &serde_json::Value,
    query: &std::collections::BTreeMap<&str, &str>,
) -> bool {
    let object = &record["object"];
    let exact = [
        ("object_class", object["class"].as_str()),
        ("object_type", object["object_type"].as_str()),
        ("object_id", object["object_id"].as_str()),
        ("semantic", record["semantic"].as_str()),
        ("source", record["source"].as_str()),
        ("channel_id", record["channel_id"].as_str()),
    ];
    if exact.iter().any(|(name, actual)| {
        query
            .get(name)
            .is_some_and(|expected| Some(*expected) != *actual)
    }) {
        return false;
    }
    query
        .get("include_stale")
        .is_none_or(|include| *include != "false" || record["stale"].as_bool() != Some(true))
}

/// Projects only the public stop and continuation fields for operations with an exact owner.
fn planning_recovery(
    registration: &domain::NodeRegistration,
) -> BTreeMap<String, serde_json::Value> {
    registration
        .operation_support()
        .iter()
        .filter_map(|declaration| {
            let operation = declaration.operation();
            let support = registration.execution_recovery_support(operation)?.support;
            Some((
                operation.to_string(),
                serde_json::json!({
                    "stop_scope": support.stop_scope,
                    "continuation": support.continuation,
                }),
            ))
        })
        .collect()
}

/// Projects registered planning declarations from one tenant-scoped routing snapshot.
pub(super) fn planning_entities(
    controller: &ControllerState,
    tenant: &str,
    query: &str,
) -> (&'static str, serde_json::Value) {
    use ports::SharedNodeStateReader;
    let (schema, include_recovery) = match query {
        "" | "version=v0.1" => ("roboguide.entity-planning/v0.1", false),
        "version=v0.2" => ("roboguide.entity-planning/v0.2", true),
        _ => {
            return (
                "400 Bad Request",
                serde_json::json!({"error":"unsupported entity planning query"}),
            );
        }
    };
    let control = controller.bridge.control();
    let (Some(routes), Some(owners)) = (
        control.physical_entity_registry(),
        control.node_identity_registry(),
    ) else {
        return (
            "503 Service Unavailable",
            serde_json::json!({"error":"entity planning source unavailable"}),
        );
    };
    let mut entities = BTreeMap::new();
    for entry in routes.entities() {
        if !owners
            .records
            .get(entry.node_id().as_str())
            .is_some_and(|owner| {
                owner.tenant_id == tenant && owner.phase != domain::IdentityPhase::Revoked
            })
        {
            continue;
        }
        let declaration = controller
            .bridge
            .state()
            .node(entry.node_id())
            .and_then(|snapshot| {
                let registration = snapshot.registration();
                if registration.operation_support().is_empty() {
                    return None;
                }
                let operations: Vec<_> = registration
                    .operation_support()
                    .iter()
                    .map(|s| s.operation().to_string())
                    .collect();
                let capabilities: BTreeMap<_, _> = registration
                    .supported_contracts()
                    .iter()
                    .map(|contract| {
                        let attributes: BTreeMap<_, _> = registration
                            .capability_attributes()
                            .get(contract)
                            .into_iter()
                            .flatten()
                            .map(|(name, value)| {
                                let scalar = match value {
                                    domain::ExecutionValue::String(v) => serde_json::json!(v),
                                    domain::ExecutionValue::Bool(v) => serde_json::json!(v),
                                    domain::ExecutionValue::Integer(v) => serde_json::json!(v),
                                    domain::ExecutionValue::Float(v) => serde_json::json!(v),
                                };
                                (name, scalar)
                            })
                            .collect();
                        (contract.to_string(), attributes)
                    })
                    .collect();
                let mut row =
                    serde_json::json!({"operations":operations,"capabilities":capabilities});
                if include_recovery {
                    row["execution_recovery"] = serde_json::json!(planning_recovery(registration));
                }
                Some(row)
            });
        entities.insert(entry.entity_id().as_str(), declaration);
    }
    (
        "200 OK",
        serde_json::json!({"schema_version":schema,"routing_revision":routes.revision(),"entities":entities}),
    )
}
