//! In-process M2 control-plane experiments. Only synthetic NodeGateways are constructed.
mod compute;
mod deadline;
mod safety;

use control::ControlPlane;
use domain::*;
use orchestration::{MissionOrchestrator, decode_mission_plan};
use ports::NodeGateway;
use serde_json::{Value, json};
use state::InMemorySharedNodeState;
use std::collections::{BTreeMap, BTreeSet};
use std::time::Instant;
use testkit::{FakeNode, InMemoryEventLog};

fn ms(time: u64) -> TimestampMs {
    TimestampMs::new(time)
}

/// A single independent Ready task, with an operation-scoped role and a one-unit slot.
fn plan(name: &str, operation: &str, resource: &str, deadline: Option<u64>) -> MissionPlan {
    let op = json!({"namespace":"compute","name":operation,"version":"v1"});
    decode_mission_plan(&json!({
        "schema_version":"roboguide.mission-plan/v0.7",
        "mission":{"id":name,"objective":"write the job token","actors":[{"id":"actor"}]},
        "contexts":[{"id":"ctx","roles":[{"id":"participant","actor":"actor"}],
            "relations":[],"coupling_mode":"independent"}],
        "tasks":[{"id":"work","description":"write job token","context_id":"ctx","depends_on":[],
            "timing":{"earliest_start_offset_ms":0,"latest_start_offset_ms":null,"completion_deadline_offset_ms":deadline},
            "satisfaction":{"expected_effect":"job token written","basis":"execution-report","verifier":null},
            "roles":[{"id":operation,"context_role":"participant","resource_scope":"task",
               "requirements":{"capabilities":[{"contract":op,"constraints":[]}],"resources":[{"kind":resource,"units":1}]},
               "execution_intent":{"operation":op,"objective":"write job token","parameters":{"token":name}}}]}]
    }).to_string()).unwrap()
}

fn registration(name: &str, kind: ResourceKind) -> NodeRegistration {
    let ops = ["work", "infer"].map(|op| OperationRef::new("compute", op, "v1").unwrap());
    NodeRegistration::new_with_contracts(
        NodeId::new(name).unwrap(),
        LocalRuntime::new("fake", "1").unwrap(),
        NodeContractVersion::v0_6(),
        vec![Capability::new(CapabilityKind::Compute, true)],
        ops.iter()
            .map(|op| op.as_legacy_contract().clone())
            .collect(),
        vec![Resource::new(ResourceId::new(format!("slot-{name}")).unwrap(), kind, 1).unwrap()],
    )
    .with_operation_support(
        ops.into_iter()
            .map(|op| OperationSupport::new(op, LocalSystemId::new("default").unwrap()))
            .collect(),
    )
    .unwrap()
}

struct Rig<E = InMemoryEventLog> {
    control: ControlPlane,
    state: InMemorySharedNodeState,
    missions: MissionOrchestrator,
    events: E,
    trace: CorrelationId,
    nodes: BTreeMap<NodeId, FakeNode>,
}

impl Rig {
    fn new(names: &[&str], kind: ResourceKind) -> Self {
        Self::with_events(names, kind, InMemoryEventLog::new())
    }
}

impl<E: ports::EventSink> Rig<E> {
    fn with_events(names: &[&str], kind: ResourceKind, events: E) -> Self {
        let mut rig = Self {
            control: ControlPlane::new(),
            state: InMemorySharedNodeState::new(),
            missions: MissionOrchestrator::new(),
            events,
            trace: CorrelationId::new("m2").unwrap(),
            nodes: BTreeMap::new(),
        };
        for name in names {
            let node = FakeNode::new(registration(name, kind));
            let reg = node.registration().clone();
            rig.control
                .register_node(
                    &mut rig.state,
                    reg.clone(),
                    node.status().unwrap(),
                    ms(0),
                    &rig.trace,
                    &mut rig.events,
                )
                .unwrap();
            rig.control
                .register_node_session(reg.node_id(), "original-session", 15000)
                .unwrap();
            rig.nodes.insert(reg.node_id().clone(), node);
        }
        rig
    }
    fn submit(&mut self, plan: MissionPlan, time: u64) -> TaskRef {
        let task = plan.task_graph().tasks()[0]
            .requirement()
            .task_ref()
            .clone();
        self.missions
            .submit(
                plan,
                ExecutionGroupId::new(format!("group-{}", task.mission_id())).unwrap(),
                &mut self.control,
                ms(time),
                &self.trace,
                &mut self.events,
            )
            .unwrap();
        task
    }
    fn command(&self, task: &TaskRef, node: NodeId) -> ExecutionCommand {
        let mission = self.missions.execution(task.mission_id()).unwrap();
        let planned = &mission.plan().task_graph().tasks()[0];
        let role = planned.requirement().roles()[0].role_id();
        ExecutionCommand::new(
            task.mission_id().clone(),
            task.task_id().clone(),
            mission.group_id().clone(),
            role.clone(),
            node,
            planned.execution_intent(role).unwrap().clone(),
            self.trace.clone(),
        )
    }
    fn activate(&mut self, command: &ExecutionCommand, time: u64) {
        self.control
            .activate_task_execution(
                command.group_id(),
                command.task_ref(),
                ms(time),
                &self.trace,
                &mut self.events,
            )
            .unwrap();
    }
    fn settle(&mut self, task: &TaskRef, time: u64) {
        self.missions
            .record_task_execution_completed(
                task.mission_id(),
                task,
                &mut self.control,
                ms(time),
                &self.trace,
                &mut self.events,
            )
            .unwrap();
        self.missions
            .satisfy_task_from_execution_report(
                task.mission_id(),
                task,
                &mut self.control,
                ms(time),
                &self.trace,
                &mut self.events,
            )
            .unwrap();
    }
}

/// A local software effect: the command actually received by the gateway writes its token.
/// The scorer checks the output slot against the independently submitted job identity.
fn write_token(
    node: &mut FakeNode,
    command: &ExecutionCommand,
    output: &mut BTreeMap<TaskRef, String>,
) {
    let event = node.execute(command).unwrap();
    assert!(matches!(event, NodeEvent::TaskCompleted { .. }));
    let received = node.executed_commands().last().unwrap();
    let ExecutionValue::String(token) = &received.intent().parameters()["token"] else {
        panic!("expected textual job token")
    };
    output.insert(received.task_ref().clone(), token.to_string());
}

/// SplitMix64 maps independent queue indices to repeatable workloads shared by all arms.
fn workload_id(seed: u64, index: u64) -> u64 {
    let mut x = seed.wrapping_add((index + 1).wrapping_mul(0x9e3779b97f4a7c15));
    x = (x ^ (x >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
    x = (x ^ (x >> 27)).wrapping_mul(0x94d049bb133111eb);
    (x ^ (x >> 31)) % 1_000_003
}

fn main() {
    let rounds: u64 = std::env::args()
        .nth(1)
        .expect("round count")
        .parse()
        .unwrap();
    assert!(rounds > 0);
    let offset: u64 = std::env::args()
        .nth(2)
        .map(|value| value.parse().unwrap())
        .unwrap_or(0);
    let seed: Option<u64> = std::env::args().nth(3).map(|s| s.parse().unwrap());
    let template = deadline::StoreTemplate::new();
    for round in std::iter::once(None).chain((offset..offset + rounds).map(Some)) {
        let recorded = round.is_some();
        let round = round.unwrap_or(offset);

        let workload = seed.map_or(round, |seed| workload_id(seed, round));
        for mut row in safety::run(workload)
            .into_iter()
            .chain(deadline::run(workload, &template))
            .chain(compute::run(workload))
        {
            if recorded {
                row["round"] = round.into();
                row["workload_id"] = workload.into();
                println!("{row}");
            }
        }
    }
}
