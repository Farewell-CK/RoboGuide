//! One parsed HTTP object identity shared by route dispatch and both tenant checks.
use super::*;

/// Owner namespace of an object in the persisted Controller state.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(super) enum Owner {
    /// Logical Mission.
    Mission,
    /// Execution group.
    Group,
    /// Physical execution attempt.
    Execution,
}

/// A closed object operation. Named view suffixes have no write authority.
#[derive(Clone, Debug, Eq, PartialEq)]
pub(super) enum Action {
    /// Read an object or one of its supported projections.
    Read,
    /// Inspect or change a plan revision.
    PlanRevision,
    /// Cancel a Mission or one exact attempt.
    Cancel,
    /// Resume a Mission.
    Resume,
    /// Review a Mission.
    Review,
    /// Adjust scheduling priority.
    Priority,
    /// Request future allocation preemption.
    Preempt,
    /// Request stopped recovery.
    Recover,
    /// Request explicit takeover.
    Takeover,
    /// Reconcile physical stopping evidence.
    ReconcileStop,
    /// Reconcile one exact Mission relation.
    Relation(String),
}

/// Decoded identity. Only literal slashes delimit grammar, escaped UTF-8 belongs to the ID.
#[derive(Clone, Debug)]
pub(super) struct ResourceRoute {
    /// Immutable object namespace.
    owner: Owner,
    /// Original identity after exactly one decode.
    pub(super) id: String,
    /// Bound operation.
    pub(super) action: Action,
}

/// Decodes exactly one nonempty segment without normalizing domain identities.
fn segment(raw: &str) -> Result<String, &'static str> {
    let mut bytes = raw.bytes();
    let mut decoded = Vec::with_capacity(raw.len());
    while let Some(b) = bytes.next() {
        if b == b'%' {
            let mut digit = || {
                bytes
                    .next()
                    .and_then(|v| char::from(v).to_digit(16))
                    .ok_or("invalid percent escape")
            };
            decoded.push((digit()? * 16 + digit()?) as u8);
        } else {
            decoded.push(b);
        }
    }
    String::from_utf8(decoded)
        .ok()
        .filter(|s| !s.trim().is_empty())
        .ok_or("invalid UTF-8 object identity")
}

impl ResourceRoute {
    /// Recognizes object routes separately from collection-level admission.
    pub(super) fn parse(method: &str, path: &str) -> Result<Option<Self>, &'static str> {
        let Some((owner, tail)) = [
            (Owner::Mission, "/v1/missions/"),
            (Owner::Group, "/v1/groups/"),
            (Owner::Execution, "/v1/executions/"),
        ]
        .into_iter()
        .find_map(|(k, p)| path.strip_prefix(p).map(|s| (k, s))) else {
            return Ok(None);
        };
        if method == "POST"
            && owner == Owner::Mission
            && matches!(tail, "assess-initial-support" | "validate-plan")
        {
            return Ok(None);
        }
        let (raw, suffix) = tail.split_once('/').unwrap_or((tail, ""));
        let action = match (owner, method, suffix) {
            (
                Owner::Mission,
                "GET",
                "" | "status" | "tenant" | "admission" | "execution-attempts" | "recovery"
                | "shared-view" | "scheduling-costs",
            )
            | (Owner::Execution, "GET", "" | "progress" | "safety-stop" | "recovery")
            | (Owner::Group, "GET", "recovery") => Action::Read,
            (Owner::Mission, "POST" | "GET", "plan-revisions") => Action::PlanRevision,
            (Owner::Mission | Owner::Execution, "POST", "cancel") => Action::Cancel,
            (Owner::Mission, "POST", "resume") => Action::Resume,
            (Owner::Mission, "POST", "review") => Action::Review,
            (Owner::Mission, "POST", "scheduling-policy") => Action::Priority,
            (Owner::Mission, "POST", "scheduling-preemption") => Action::Preempt,
            (Owner::Execution | Owner::Group, "POST", "recover") => Action::Recover,
            (Owner::Execution, "POST", "takeover") => Action::Takeover,
            (Owner::Execution, "POST", "safety-stop/reconcile") => Action::ReconcileStop,
            (Owner::Mission, "POST", other) => {
                let rel = other
                    .strip_prefix("relations/")
                    .and_then(|s| s.strip_suffix("/reconcile"))
                    .filter(|s| !s.contains('/'))
                    .ok_or("unsupported Mission operation")?;
                Action::Relation(segment(rel)?)
            }
            _ => return Err("unknown object route or ambiguous identity"),
        };
        Ok(Some(Self {
            owner,
            id: segment(raw)?,
            action,
        }))
    }

    /// A scoped object must resolve to its one persisted Mission and exact trusted tenant.
    pub(super) fn authorize(&self, live: &ControllerState, tenant: &str) -> Result<(), String> {
        let mission = match self.owner {
            Owner::Mission => domain::MissionId::new(&self.id).ok(),
            Owner::Execution => live
                .bridge
                .execution_command(&self.id)
                .map(|c| c.mission_id().clone()),
            Owner::Group => live.orchestrator.mission_ids().into_iter().find(|id| {
                live.orchestrator
                    .execution(id)
                    .is_some_and(|m| m.group_id().as_str() == self.id)
            }),
        };
        if mission.as_ref().is_some_and(|m| {
            live.orchestrator.execution(m).is_some()
                && live.bridge.control().mission_tenant(m) == Some(tenant)
        }) {
            Ok(())
        } else {
            Err("object unavailable in authorized tenant".into())
        }
    }
}

/// Typed execution action dispositions preserve retry and storage semantics on the wire.
pub(super) enum ExecutionError {
    /// No original attempt exists in this authority.
    Missing,
    /// Another attempt now owns the logical slot.
    Stale,
    /// The original execution already finished.
    Terminal,
    /// An original stop or recovery precondition declined.
    Conflict(String),
    /// SQL, checkpoint or the application state is unavailable.
    Storage(String),
}
impl From<String> for ExecutionError {
    fn from(message: String) -> Self {
        Self::Conflict(message)
    }
}
impl ExecutionError {
    /// Formats one stable machine code alongside the original diagnostic.
    pub(super) fn response(self) -> (&'static str, serde_json::Value) {
        let (status, code, detail) = match self {
            Self::Missing => (
                "404 Not Found",
                "execution_not_found",
                "unknown execution".into(),
            ),
            Self::Stale => (
                "409 Conflict",
                "execution_superseded",
                "cancellation attempt is no longer current".into(),
            ),
            Self::Terminal => (
                "409 Conflict",
                "execution_terminal",
                "execution has already terminated".into(),
            ),
            Self::Conflict(s) => ("409 Conflict", "execution_action_conflict", s),
            Self::Storage(s) => (
                "503 Service Unavailable",
                "execution_storage_unavailable",
                s,
            ),
        };
        (status, serde_json::json!({"code":code,"error":detail}))
    }
}
