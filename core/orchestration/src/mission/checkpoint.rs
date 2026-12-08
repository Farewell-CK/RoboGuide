//! Mission checkpoint, submission, and Control-authority cross-checking.

use super::super::*;
use super::serialization::mission_plan_json;
use super::timing::{
    checked_plan_timestamp, plan_latest_activation_at, validate_plan_timing_anchor,
};

impl MissionOrchestrator {
    /// Creates an empty Mission execution authority.
    pub fn new() -> Self {
        Self {
            admission_limits: MissionAdmissionLimits::default(),
            executions: CachedMissionExecutions::new(),
        }
    }

    /// Encodes the orchestration checkpoint array once for lazy copy-on-write caching.
    fn encode_executions_json(
        map: &BTreeMap<MissionId, MissionExecution>,
    ) -> Result<String, OrchestrationError> {
        let executions = map
            .values()
            .map(|execution| {
                serde_json::json!({
                    "plan": mission_plan_json(execution.plan()),
                    "plan_revisions": execution.revisions,
                    "goal_gate": execution.goal_gate,
                    "goal_receipt": execution.goal_receipt,
                    "goal_completed_at": execution.goal_completed_at,
                    "group_id": execution.group_id().as_str(),
                    "lifecycle": execution.lifecycle(),
                    "accepted_at_ms": execution.accepted_at().as_millis(),
                    "isolation": execution.isolation,
                    "failure_state": execution.failure_state,
                    "isolation_generation": execution.isolation_generation,
                    "dispatch_policy": execution.dispatch_policy,
                    "scheduling_deferrals": execution.scheduling_deferrals.iter().map(
                        |(task_id, reason)| serde_json::json!({
                            "task_id": task_id.as_str(),
                            "reason": reason,
                        })
                    ).collect::<Vec<_>>(),
                })
            })
            .collect::<Vec<_>>();
        serde_json::to_string(&executions).map_err(|error| {
            OrchestrationError::Mission(format!(
                "cannot serialize orchestration checkpoint: {error}"
            ))
        })
    }

    /// Serializes accepted Mission plans and orchestration lifecycle for process recovery.
    pub fn checkpoint_json(&self) -> Result<String, OrchestrationError> {
        Ok(self
            .executions
            .cached_entry(Self::encode_executions_json)?
            .0
            .clone())
    }

    /// Borrows the exact cached orchestration checkpoint JSON string without cloning.
    pub fn checkpoint_json_str(&self) -> Result<&str, OrchestrationError> {
        Ok(self
            .executions
            .cached_entry(Self::encode_executions_json)?
            .0
            .as_str())
    }

    /// Borrows the pre-escaped JSON string token for embedding inside a wrapper checkpoint.
    pub fn checkpoint_json_escaped_raw(
        &self,
    ) -> Result<&serde_json::value::RawValue, OrchestrationError> {
        Ok(self
            .executions
            .cached_entry(Self::encode_executions_json)?
            .1
            .as_ref())
    }

    /// Restores accepted Mission plans and rejects malformed orchestration evidence.
    pub fn restore_json(json: &str) -> Result<Self, OrchestrationError> {
        let executions: Vec<serde_json::Value> = serde_json::from_str(json).map_err(|error| {
            OrchestrationError::Mission(format!("cannot restore orchestration checkpoint: {error}"))
        })?;
        let mut restored = Self::new();
        for value in executions {
            let plan_value = value.get("plan").ok_or_else(|| {
                OrchestrationError::Mission("checkpoint misses MissionPlan".to_string())
            })?;
            let plan =
                decode_mission_plan(&serde_json::to_string(plan_value).map_err(|error| {
                    OrchestrationError::Mission(format!("invalid MissionPlan checkpoint: {error}"))
                })?)?;
            SupportedMechanismProfile::current().validate(&plan)?;
            let group_id = ExecutionGroupId::new(
                value
                    .get("group_id")
                    .and_then(serde_json::Value::as_str)
                    .ok_or_else(|| {
                        OrchestrationError::Mission("checkpoint misses Group identity".to_string())
                    })?,
            )
            .map_err(|error| OrchestrationError::Mission(error.to_string()))?;
            let lifecycle: MissionExecutionLifecycle =
                serde_json::from_value(value.get("lifecycle").cloned().ok_or_else(|| {
                    OrchestrationError::Mission("checkpoint misses Mission lifecycle".to_string())
                })?)
                .map_err(|error| {
                    OrchestrationError::Mission(format!("invalid Mission lifecycle: {error}"))
                })?;
            let accepted_at = TimestampMs::new(
                value
                    .get("accepted_at_ms")
                    .and_then(serde_json::Value::as_u64)
                    .unwrap_or(0),
            );
            validate_plan_timing_anchor(&plan, accepted_at)?;
            let mut scheduling_deferrals = BTreeMap::new();
            let deferral_values = value
                .get("scheduling_deferrals")
                .map(|value| {
                    value.as_array().ok_or_else(|| {
                        OrchestrationError::Mission(
                            "checkpoint scheduling deferrals must be an array".to_string(),
                        )
                    })
                })
                .transpose()?
                .cloned()
                .unwrap_or_default();
            for deferral in deferral_values {
                let task_id = TaskId::new(
                    deferral
                        .get("task_id")
                        .and_then(serde_json::Value::as_str)
                        .ok_or_else(|| {
                            OrchestrationError::Mission(
                                "checkpoint scheduling deferral misses Task identity".to_string(),
                            )
                        })?,
                )
                .map_err(|error| OrchestrationError::Mission(error.to_string()))?;
                let reason_text = deferral
                    .get("reason")
                    .and_then(serde_json::Value::as_str)
                    .filter(|reason| !reason.is_empty())
                    .ok_or_else(|| {
                        OrchestrationError::Mission(
                            "checkpoint scheduling deferral misses reason".to_string(),
                        )
                    })?;
                let reason: SchedulingDeferral =
                    serde_json::from_value(serde_json::Value::String(reason_text.to_string()))
                        .map_err(|error| {
                            OrchestrationError::Mission(format!(
                                "unknown checkpoint scheduling deferral: {error}"
                            ))
                        })?;
                if !plan
                    .task_graph()
                    .tasks()
                    .iter()
                    .any(|task| task.requirement().task_ref().task_id() == &task_id)
                    || scheduling_deferrals.insert(task_id, reason).is_some()
                {
                    return Err(OrchestrationError::Mission(
                        "checkpoint scheduling deferral references an unknown or duplicate Task"
                            .to_string(),
                    ));
                }
            }
            let execution = MissionExecution {
                goal_receipt: value
                    .get("goal_receipt")
                    .filter(|value| !value.is_null())
                    .map(|value| {
                        value.as_str().map(str::to_string).ok_or_else(|| {
                            OrchestrationError::Mission("invalid goal receipt identity".into())
                        })
                    })
                    .transpose()?,
                goal_completed_at: value
                    .get("goal_completed_at")
                    .filter(|value| !value.is_null())
                    .map(|value| {
                        serde_json::from_value(value.clone()).map_err(|error| {
                            OrchestrationError::Mission(format!(
                                "invalid goal completion time: {error}"
                            ))
                        })
                    })
                    .transpose()?,
                goal_gate: value
                    .get("goal_gate")
                    .filter(|value| !value.is_null())
                    .map(|value| {
                        value.as_str().map(str::to_string).ok_or_else(|| {
                            OrchestrationError::Mission("invalid original goal gate".into())
                        })
                    })
                    .transpose()?,
                revisions: value
                    .get("plan_revisions")
                    .map(|versions| {
                        serde_json::from_value(versions.clone()).map_err(|error| {
                            OrchestrationError::Mission(format!(
                                "invalid plan revision history: {error}"
                            ))
                        })
                    })
                    .transpose()?
                    .unwrap_or_default(),
                dispatch_policy: value
                    .get("dispatch_policy")
                    .map(|policy| {
                        serde_json::from_value(policy.clone())
                            .map_err(|error| OrchestrationError::Mission(error.to_string()))
                    })
                    .transpose()?
                    .unwrap_or_default(),
                isolation: value
                    .get("isolation")
                    .filter(|value| !value.is_null())
                    .map(|value| {
                        serde_json::from_value::<MissionIsolation>(value.clone()).map_err(|error| {
                            OrchestrationError::Mission(format!(
                                "invalid isolation checkpoint: {error}"
                            ))
                        })
                    })
                    .transpose()?,
                failure_state: value
                    .get("failure_state")
                    .filter(|value| !value.is_null())
                    .map(|value| {
                        serde_json::from_value::<MissionFailureState>(value.clone()).map_err(
                            |error| {
                                OrchestrationError::Mission(format!(
                                    "invalid Mission failure checkpoint: {error}"
                                ))
                            },
                        )
                    })
                    .transpose()?,
                isolation_generation: value
                    .get("isolation_generation")
                    .map(|value| {
                        value.as_u64().ok_or_else(|| {
                            OrchestrationError::Mission("invalid isolation generation".into())
                        })
                    })
                    .transpose()?
                    .unwrap_or(0),
                plan,
                group_id,
                lifecycle,
                accepted_at,
                scheduling_deferrals,
            };
            if let Some(failure) = &execution.failure_state {
                failure.validate_checkpoint(execution.accepted_at)?;
            }
            super::revision::validate_version_chain(&execution)?;
            if let Some(hold) = &execution.isolation {
                hold.failure.validate_checkpoint(execution.accepted_at)?;
                if execution
                    .failure_state
                    .as_ref()
                    .is_some_and(|failure| failure != &hold.failure)
                    || ((hold.failure.count > 0
                        || !hold.failure.fingerprint.is_empty()
                        || hold.failure.quarantined)
                        && execution.failure_state.is_none())
                {
                    return Err(OrchestrationError::Mission(
                        "Mission hold differs from failure-state authority".into(),
                    ));
                }
            }
            if execution.is_crash_loop_quarantined()
                && execution.isolation.is_none()
                && matches!(
                    execution.lifecycle,
                    MissionExecutionLifecycle::Accepted
                        | MissionExecutionLifecycle::Running
                        | MissionExecutionLifecycle::Cancelling
                )
            {
                return Err(OrchestrationError::Mission(
                    "nonterminal quarantine requires a retained hold".into(),
                ));
            }
            if execution.isolation.as_ref().is_some_and(|hold| {
                hold.generation == 0
                    || hold.generation != execution.isolation_generation
                    || hold.isolated_at < execution.accepted_at
            }) || (execution.isolation.is_some()
                && !matches!(
                    execution.lifecycle,
                    MissionExecutionLifecycle::Accepted
                        | MissionExecutionLifecycle::Running
                        | MissionExecutionLifecycle::Cancelling
                ))
            {
                return Err(OrchestrationError::Mission(
                    "inconsistent Mission execution isolation checkpoint".into(),
                ));
            }
            let mission_id = execution.plan.goal().mission_id().clone();
            if restored.executions.insert(mission_id, execution).is_some() {
                return Err(OrchestrationError::Mission(
                    "orchestration checkpoint contains duplicate Mission".to_string(),
                ));
            }
        }
        super::dispatch_policy::validate_restored_policy(&restored)?;
        Ok(restored)
    }

    /// Accepts a complete plan, creates its one default Group, and exposes initial Ready Tasks.
    pub fn submit<E: EventSink>(
        &mut self,
        plan: MissionPlan,
        group_id: ExecutionGroupId,
        control: &mut ControlPlane,
        timestamp: TimestampMs,
        correlation_id: &CorrelationId,
        events: &mut E,
    ) -> Result<&MissionExecution, OrchestrationError> {
        SupportedMechanismProfile::current().validate(&plan)?;
        let mission_id = plan.goal().mission_id().clone();
        if self.executions.contains_key(&mission_id) {
            let existing = self
                .executions
                .get(&mission_id)
                .expect("contains_key proves existing Mission authority");
            if existing.plan() == &plan && existing.group_id() == &group_id {
                return Ok(existing);
            }
            return Err(OrchestrationError::Mission(format!(
                "Mission {mission_id} already exists with a different plan or Group"
            )));
        }
        validate_plan_timing_anchor(&plan, timestamp)?;
        validate_plan_dependency_windows(&plan)?;
        self.validate_admission_capacity(&plan)?;
        control.create_mission_group(group_id.clone(), &plan, timestamp, correlation_id, events)?;
        self.executions.insert(
            mission_id.clone(),
            MissionExecution {
                goal_receipt: None,
                goal_completed_at: None,
                goal_gate: None,
                revisions: Vec::new(),
                dispatch_policy: MissionDispatchState::default(),
                isolation: None,
                failure_state: None,
                isolation_generation: 0,
                plan,
                group_id,
                lifecycle: MissionExecutionLifecycle::Accepted,
                accepted_at: timestamp,
                scheduling_deferrals: BTreeMap::new(),
            },
        );
        self.refresh_ready(&mission_id, control, timestamp, correlation_id, events)?;
        self.executions
            .get(&mission_id)
            .ok_or_else(|| OrchestrationError::Mission("accepted Mission disappeared".to_string()))
    }

    /// Returns one accepted Mission execution.
    pub fn execution(&self, mission_id: &MissionId) -> Option<&MissionExecution> {
        self.executions.get(mission_id)
    }

    /// Returns all accepted Mission identities in deterministic order.
    pub fn mission_ids(&self) -> Vec<MissionId> {
        self.executions.keys().cloned().collect()
    }

    /// Returns the accepted satisfaction basis for one Mission Task.
    pub fn task_satisfaction_basis(
        &self,
        mission_id: &MissionId,
        task_ref: &TaskRef,
    ) -> Option<&domain::TaskSatisfactionBasis> {
        self.executions
            .get(mission_id)?
            .plan()
            .task_graph()
            .tasks()
            .iter()
            .find(|task| task.requirement().task_ref() == task_ref)
            .map(domain::PlannedTask::satisfaction_basis)
    }

    /// Validates restored Mission authority against Control before execution traffic is accepted.
    pub fn validate_control_authority(
        &self,
        control: &ControlPlane,
    ) -> Result<(), OrchestrationError> {
        if control.mission_goal_contracts().any(|contract| {
            self.executions
                .get(&contract.mission_id)
                .is_none_or(|execution| execution.goal_gate.as_ref() != Some(&contract.digest))
        }) {
            return Err(OrchestrationError::Mission(
                "orphan original goal authority has no accepted Mission gate".into(),
            ));
        }
        let orchestration_groups = self
            .executions
            .values()
            .flat_map(|execution| {
                std::iter::once(execution.group_id()).chain(
                    execution
                        .plan_revisions()
                        .iter()
                        .map(|version| &version.source_group_id),
                )
            })
            .collect::<BTreeSet<_>>();
        for (mission_id, execution) in self.executions.iter() {
            super::goal::validate_goal_authority(execution, control)?;
            if execution.goal_gate.as_deref()
                != control
                    .mission_goal_contract(mission_id)
                    .map(|contract| contract.digest.as_str())
            {
                return Err(OrchestrationError::Mission(
                    "original Mission goal gate differs from Control source authority".into(),
                ));
            }
            super::revision::validate_version_authority(execution, control)?;
            control.validate_mission_group_plan(execution.group_id(), execution.plan())?;
            let group = control
                .group(execution.group_id())
                .expect("Control plan validation requires the Group");
            let lifecycle_is_aligned = match execution.lifecycle() {
                MissionExecutionLifecycle::Accepted | MissionExecutionLifecycle::Running => {
                    matches!(
                        group.lifecycle(),
                        GroupLifecycle::Bound
                            | GroupLifecycle::Active
                            | GroupLifecycle::Adapted
                            | GroupLifecycle::Blocked
                    )
                }
                MissionExecutionLifecycle::Cancelling => {
                    matches!(
                        group.lifecycle(),
                        GroupLifecycle::Bound
                            | GroupLifecycle::Active
                            | GroupLifecycle::Adapted
                            | GroupLifecycle::Blocked
                    )
                }
                MissionExecutionLifecycle::Completed => {
                    group.lifecycle() == GroupLifecycle::Released
                        && group
                            .task_executions()
                            .all(|task| task.lifecycle() == TaskExecutionLifecycle::Completed)
                }
                MissionExecutionLifecycle::Failed | MissionExecutionLifecycle::Cancelled => {
                    group.lifecycle() == GroupLifecycle::Released
                }
            };
            if !lifecycle_is_aligned {
                return Err(OrchestrationError::Mission(format!(
                    "restored Mission {mission_id} lifecycle disagrees with its Execution Group"
                )));
            }
            for reservation in control
                .scheduled_tasks()
                .filter(|reservation| reservation.group_id() == execution.group_id())
            {
                let requirement = execution
                    .plan()
                    .task_graph()
                    .tasks()
                    .iter()
                    .find(|task| task.requirement().task_ref() == reservation.task_ref())
                    .map(|task| task.requirement())
                    .ok_or_else(|| {
                        OrchestrationError::Mission(
                            "restored scheduling reservation is absent from MissionPlan"
                                .to_string(),
                        )
                    })?;
                let decision = reservation.decision();
                let earliest_at = checked_plan_timestamp(
                    execution.accepted_at(),
                    requirement.timing().earliest_start_offset_ms(),
                    decision.task_ref(),
                )?;
                let duration_ms = decision
                    .duration_estimate()
                    .map(domain::TaskDurationEstimate::duration_ms)
                    .or_else(|| requirement.timing().estimated_duration_ms());
                if decision
                    .duration_estimate()
                    .is_some_and(|estimate| estimate.task_ref() != decision.task_ref())
                {
                    return Err(OrchestrationError::Mission(format!(
                        "restored scheduling decision for {} carries cross-Task duration evidence",
                        decision.task_ref()
                    )));
                }
                let expected_end = duration_ms
                    .map(|duration| {
                        checked_plan_timestamp(decision.starts_at(), duration, decision.task_ref())
                    })
                    .transpose()?;
                let expected_latest = plan_latest_activation_at(
                    requirement.timing(),
                    execution.accepted_at(),
                    decision.task_ref(),
                    duration_ms,
                )?;
                if decision.starts_at() < earliest_at
                    || decision.ends_at() != expected_end
                    || decision.latest_activation_at() != expected_latest
                    || expected_latest.is_some_and(|latest| decision.starts_at() > latest)
                {
                    return Err(OrchestrationError::Mission(format!(
                        "restored scheduling decision for {} disagrees with accepted Task timing",
                        decision.task_ref()
                    )));
                }
            }
        }
        for group_id in control.group_ids() {
            let group = control
                .group(&group_id)
                .expect("Control returned its own Group identity");
            if group.task_executions().next().is_some() && !orchestration_groups.contains(&group_id)
            {
                return Err(OrchestrationError::Mission(format!(
                    "restored Mission-level Group {group_id} has no orchestration authority"
                )));
            }
        }
        Ok(())
    }
}
