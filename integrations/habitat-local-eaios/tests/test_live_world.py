"""Offline real-loop conformance for sparse, concurrent and sequential endpoint activation."""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, cast

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
from habitat_local_eaios import live_bindings, navigation_dispatch, view_scan  # noqa: E402
from habitat_local_eaios.backend import LocalExecutionOutcome  # noqa: E402
from habitat_local_eaios.endpoint_registry import build_endpoint_registry  # noqa: E402
from habitat_local_eaios.idle_endpoint import PassiveIdleAgent  # noqa: E402
from habitat_local_eaios.live_world import (  # noqa: E402
    LiveEmosStage2Runtime,
    LiveSlotLedger,
    LiveWorldCoordinator,
)
from habitat_local_eaios.model import (  # noqa: E402
    CanonicalInvocation,
    IntegrationError,
    parse_canonical_invocation,
)
from habitat_local_eaios.shared_world import NodeEndpoint  # noqa: E402
from habitat_local_eaios.stage2_feedback import Stage2ExecutionFeedback  # noqa: E402
from habitat_local_eaios.store import ExecutionStore  # noqa: E402
from test_endpoint_registry import node_sources  # noqa: E402
from test_navigation_dispatch import OracleCommand  # noqa: E402
from test_shared_world import (  # noqa: E402
    ContractAgent,
    ContractModel,
    FakeTensor,
    FakeTorch,
    RecordingDiagnostics,
    WaitSkillPolicy,
)
from test_stage2_contract import FakeModel  # noqa: E402
from test_view_scan import BASE_TYPES, controls, vector_width  # noqa: E402


def invocation(
    task: int, actors: tuple[str, ...], *, observation: bool = False, coupled: bool = False
) -> CanonicalInvocation:
    """Use the real parser and immutable session digest for each dispatched logical slot."""
    body: dict[str, Any] = {
        "schema_version": "roboguide.execution-session/v0.1",
        "mission_id": "mission",
        "group_id": "group",
        "slots": [
            {
                "task_id": f"task-{i}",
                "role_id": "role",
                "actor_id": actor,
                "dependencies": [],
                "independent": not coupled,
            }
            for i, actor in enumerate(actors)
        ],
    }
    body["slots"].sort(key=lambda slot: (slot["task_id"], slot["role_id"]))
    body["digest"] = (
        "sha256:"
        + hashlib.sha256(
            json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    )
    return parse_canonical_invocation(
        {
            "invocation": {
                "mission_id": "mission",
                "group_id": "group",
                "task_id": f"task-{task}",
                "role_id": "role",
                "attempt_id": f"attempt-{task}",
                "operation": "observation.verify@v1" if observation else "mobility.move@v1",
                "objective": "Observe object-a" if observation else f"Navigate to target-{task}",
                "parameters": {"expected": "detected(object-a)"}
                if observation
                else {"destination": f"target-{task}"},
                "resource_ids": ["slot"],
                "execution_session": body,
            }
        }
    )


def multi_role_invocation(
    agent: int, *, observation: bool = False, with_followup: bool = False
) -> CanonicalInvocation:
    """Build concurrent Roles and an optional Control-dispatched observation successor."""
    tasks: list[tuple[str, list[str]]] = [("shared-task", [])]
    if observation or with_followup:
        tasks.append(("observe-task", ["shared-task"]))
    body: dict[str, Any] = {
        "schema_version": "roboguide.execution-session/v0.1",
        "mission_id": "mission",
        "group_id": "group",
        "slots": [
            {
                "task_id": task,
                "role_id": f"role-{slot_agent}",
                "actor_id": f"actor-{slot_agent}",
                "dependencies": dependencies,
                "independent": True,
            }
            for task, dependencies in tasks
            for slot_agent in range(2)
        ],
    }
    body["slots"].sort(key=lambda slot: (slot["task_id"], slot["role_id"]))
    body["digest"] = (
        "sha256:"
        + hashlib.sha256(
            json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    )
    return parse_canonical_invocation(
        {
            "invocation": {
                "mission_id": "mission",
                "group_id": "group",
                "task_id": "observe-task" if observation else "shared-task",
                "role_id": f"role-{agent}",
                "attempt_id": f"{'observe' if observation else 'shared'}-attempt-{agent}",
                "operation": "observation.verify@v1" if observation else "mobility.move@v1",
                "objective": f"Observe target-{agent}"
                if observation
                else f"Navigate to target-{agent}",
                "parameters": {"expected": f"detected(target-{agent})"}
                if observation
                else {"destination": f"target-{agent}"},
                "resource_ids": [f"slot-{agent}"],
                "execution_session": body,
            }
        }
    )


@dataclass
class Arguments:
    """Match original AgentArguments fields without importing the vendor runtime."""

    robot_id: str
    robot_type: str
    task_description: str
    subtask_description: str
    chat_history: list[Any]


class Flag:
    """Observe the actual high-level transition requested at a Task boundary."""

    def __init__(self) -> None:
        """Start with no forced high-level transition."""
        self.calls = 0

    def fill_(self, value: bool) -> None:
        """Record a policy-local transition without touching peers."""
        assert value is True
        self.calls += 1


class Agent(ContractAgent):
    """Vendor-shaped original model agent with counted per-attempt initialization."""

    def __init__(self, name: str) -> None:
        """Keep original chat dispatch and a zero-call initial model."""
        super().__init__(name, ContractModel("target-0", None))
        self.initialized = False
        self.initializations = 0

    def init_agent(
        self,
        robot_type: str,
        task_description: str,
        subtask_description: str,
        chat_history: Any = None,
        enable_logging: bool = False,
        logging_file: str = "",
    ) -> None:
        """Initialize one fresh attempt and retain its actual task description."""
        del robot_type, chat_history, enable_logging, logging_file
        self.initializations += 1
        self.initialized = True
        self.task_description = task_description
        self.subtask_description = subtask_description
        self.llm_model = ContractModel(task_description.removeprefix("Navigate to "), None)
        self.llm_model.actions.append(
            {"name": "wait", "parameters": {"type": "object", "properties": {}}}
        )

    def chat(self, observation: str) -> Any:
        """Preserve CrabAgent's actual post-model mapping, including exact robot injection."""
        name, parameters = super().chat(observation)
        if name == "scan_for_object":
            return {"name": name, "arguments": parameters}
        return (
            {"name": "wait", "arguments": ["500"]}
            if name in {"wait", "send_request"}
            else {"name": name, "arguments": dict(parameters, robot=self.name)}
        )


class Actor:
    """Drive the same joint actor boundary with per-endpoint original model counters."""

    policy_action_space = object()
    hidden_state_shape = (1,)
    hidden_state_shape_lens = (1,)
    policy_action_space_shape_lens = (1,)

    def __init__(self, count: int, *, fail_at: int | None = None) -> None:
        """Build distinct original policies and an optional original action failure."""
        self.calls, self.fail_at = 0, fail_at
        self.originals = [Agent(f"agent_{agent}") for agent in range(count)]
        self._active_policies = [
            SimpleNamespace(
                _name_to_idx={"wait": 1},
                _skills={1: WaitSkillPolicy()},
                _cur_call_high_level=Flag(),
                _high_level_policy=SimpleNamespace(llm_agent=agent, _skill_name_to_idx={"wait": 1}),
            )
            for agent in self.originals
        ]
        self.assignment: dict[str, Any] = {}

    def act(self, *args: Any, **kwargs: Any) -> Any:
        """Emulate original zero-action reinit, then call only current policy agents."""
        del args, kwargs
        self.calls += 1
        if self.calls == self.fail_at:
            raise RuntimeError("original actor sentinel")
        for agent, policy in enumerate(self._active_policies):
            llm = policy._high_level_policy.llm_agent
            # Native code may invalidate all agents after an all-zero previous action.
            llm.initialized = False
            arguments = self.assignment[f"agent_{agent}"]
            llm.init_agent(
                arguments.robot_type, arguments.task_description, arguments.subtask_description, []
            )
            llm.chat("current observation")
        return SimpleNamespace(
            actions=FakeTensor(),
            env_actions=FakeTensor(),
            rnn_hidden_states=FakeTensor(),
            should_inserts=None,
        )


class Gym:
    """Advance exactly one joint step with scripted original navigation finish facts."""

    def __init__(self, finish_at: Mapping[int, int], *, done_at: int | None = None) -> None:
        """Retain physical counters and original cached observation source."""
        self.steps, self.finish_at, self.done_at = 0, finish_at, done_at
        self._last_obs: dict[str, Any] = {"detected_objects": []}

    def step(self, action: Any) -> tuple[Any, float, bool, dict[str, bool]]:
        """Return actual fake sensor facts without another action or reset."""
        del action
        self.steps += 1
        return (
            {
                f"agent_{agent}_has_finished_oracle_nav": [int(self.steps >= deadline)]
                for agent, deadline in self.finish_at.items()
            },
            0.0,
            self.steps == self.done_at,
            {"pddl_success": False},
        )


class Runtime(LiveEmosStage2Runtime):
    """Keep the production live loop and bindings behind deterministic original API facades."""

    def __init__(self, directory: Path, count: int, gym: Gym, actor: Actor) -> None:
        """Prepare one already-reset world without Habitat, GPU or Provider calls."""
        self._agent_ids = tuple(range(count))
        self._config = SimpleNamespace(
            max_steps=8,
            step_period_ms=0,
            episode_id="episode",
            seed=40,
            relocation_completion_binding=False,
            subtask_mode="natural-objective",
        )
        self._runtime = {
            "torch": FakeTorch,
            "device": "cpu",
            "get_action_space_info": lambda unused: ((1,), False),
        }
        self._gym_env, self._actor = gym, actor
        self._habitat_env = SimpleNamespace(
            current_episode=SimpleNamespace(scene_id="scene", episode_id="episode"),
            episode_over=False,
            get_metrics=lambda: {"pddl_success": False},
            task=SimpleNamespace(
                actions={
                    f"agent_{agent}_oracle_nav_action": OracleCommand(
                        tuple(f"target-{i}" for i in range(32)) + ("object-a", "object-b")
                    )
                    for agent in range(count)
                },
                get_task_text_context=lambda: {},
            ),
        )
        self._habitat_env.sim = SimpleNamespace(ctrl_freq=30.0)
        for agent, policy in enumerate(actor._active_policies):
            control_world, control_policy = controls(agent=agent)
            self._habitat_env.task.actions.update(control_world.task.actions)
            policy._idx_to_name = {1: "wait"}
            policy._high_level_policy._action_space = (
                control_policy._high_level_policy._action_space
            )
        self._agent_access = SimpleNamespace(masks_shape=(1,))
        self._prepared_observations = {}
        self.test_diagnostics = RecordingDiagnostics()
        self._diagnostics = cast(Any, self.test_diagnostics)
        self._initial_positions = {str(agent): [float(agent), 0.0, 0.0] for agent in range(count)}
        self._stage2_accounting_agents = {}
        self._detection_sensors = {agent: "detected_objects" for agent in range(count)}
        self.registry = {
            "endpoints": [
                {
                    "agent_id": agent,
                    "robot_type": "robot",
                    "operations": ["mobility.move@v1", "observation.verify@v1"],
                }
                for agent in range(count)
            ]
        }
        self.directory = directory
        directory.mkdir(exist_ok=True)
        (directory / "authoritative-semantic-evidence.json").write_text(
            '{"digest":"sha256:semantic"}'
        )
        self.trace: list[int] = []

    def _require_initialized(self) -> tuple[Any, Any, Any, Any]:
        """Return one immutable set of loaded test facades."""
        return self._gym_env, self._habitat_env, self._actor, self._agent_access

    def _evidence_dir(self) -> Path:
        """Write only test-local evidence."""
        return self.directory

    def _batch(self, observations: Any) -> Any:
        """Preserve supplied observations through the fake batching facade."""
        return observations

    def _assignment_robot_types(self, text: Any) -> dict[str, str]:
        """Expose independently verified endpoint classes."""
        del text
        return {f"agent_{agent}": "robot" for agent in self._agent_ids}

    def _install_assignment(self, assignment: dict[str, Any]) -> tuple[Any, Any]:
        """Use actual mutable assignment objects at the original Stage1 boundary."""
        assert self._actor is not None
        self._actor.assignment = assignment
        return SimpleNamespace(group_discussion="bound"), "original"

    def _admit_spatial_feasibility(self, *args: Any) -> None:
        """Keep route eligibility out of this policy lifecycle test."""

    def _admit_relocation_source(self, *args: Any) -> None:
        """No relocation is dispatched in the navigation loop test."""

    def _prepare_navigation_step(self, *args: Any) -> Callable[[], None]:
        """Observe the original single-step boundary without a second simulator call."""
        return lambda: None

    def _current_skills(self, actor: Any) -> list[str]:
        """Report wait exactly for policies made passive by actual local completion."""
        return [
            "wait"
            if isinstance(policy._high_level_policy.llm_agent, PassiveIdleAgent)
            else "nav_to_obj"
            for policy in actor._active_policies
        ]

    def _oracle_nav_finished_for(self, agent: int) -> bool:
        """Only explicit returned finish sensors drive local completion."""
        del agent
        return False

    def _agent_position_for(self, agent: int) -> tuple[float, float, float]:
        """Retain observed test positions independently of completion."""
        return float(agent), 0.0, 0.0

    def _append_action_trace(self, step: int, *args: Any) -> None:
        """Record each real fake Gym step once."""
        self.trace.append(step)

    def _flush_action_trace(self) -> None:
        """No disk buffering is needed for this counted test trace."""

    def _action_trace_stats(self) -> dict[str, Any]:
        """Report the number of physical steps without inventing samples."""
        return {"steps": len(self.trace)}

    def _record_video(self, *args: Any) -> None:
        """Keep rendering absent from deterministic conformance."""

    def _retain_action_audit(self, summary: Any) -> None:
        """Retain the real audit reducer's output for inspection."""
        self.audit = summary


@pytest.fixture(autouse=True)
def vendor_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resolve only required original type boundaries without a vendor process."""
    monkeypatch.setattr(live_bindings, "_original_wait_skill_type", lambda: WaitSkillPolicy)
    monkeypatch.setattr(navigation_dispatch, "_original_action_type", lambda: OracleCommand)
    monkeypatch.setattr(view_scan, "_original_base_types", lambda: BASE_TYPES)
    monkeypatch.setattr(view_scan, "_original_vector_width", vector_width)
    monkeypatch.setattr(view_scan, "_skill_factory", lambda *args: object())
    module = ModuleType("habitat_mas.utils")
    module.AgentArguments = Arguments  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "habitat_mas.utils", module)


def task_bindings(tmp_path: Path) -> tuple[live_bindings.LivePolicyBindings, Runtime, Actor]:
    """Install production per-attempt hooks over four actual fake policies, without physics."""
    actor, gym = Actor(4), Gym({})
    runtime = Runtime(tmp_path, 4, gym, actor)
    assignment = {
        f"agent_{agent}": Arguments(f"agent_{agent}", "robot", "", "Nothing to do", [])
        for agent in range(4)
    }
    bindings = live_bindings.LivePolicyBindings(runtime, actor, assignment, lambda: 0)
    return bindings, runtime, actor


def bind_task(
    bindings: live_bindings.LivePolicyBindings, agent: int, task: int, *, relocation: bool = False
) -> CanonicalInvocation:
    """Deliver a valid fresh Task whose canonical target is never transferred to a peer."""
    request = invocation(task, ("alpha", "beta", "beta"))
    if relocation:
        body = request.as_dict()
        body["operation"] = "object.relocate@v1"
        body["objective"] = f"Relocate object-{task} to target-{task}"
        body["parameters"] = {
            "object": f"object-{task}",
            "source": f"initial-location:{task:064x}",
            "destination": f"target-{task}",
        }
        request = parse_canonical_invocation({"invocation": body})
    bindings.bind(
        agent,
        request,
        Arguments(f"agent_{agent}", "robot", request.objective, "bound task", []),
    )
    return request


class PeerModel(FakeModel):
    """Retain complete original-shaped tool identity so production skill feedback runs unmocked."""

    def chat(self, content: str, crab_planning: bool = False) -> Any:
        """Return the selected raw message with an exact call-bound synthetic vendor receipt."""
        result = super().chat(content, crab_planning=crab_planning)
        if not crab_planning:
            name, arguments = result
            identity = f"call-{self.calls}"
            self.chat_history[-1][1]["tool_calls"] = [
                {"id": identity, "function": {"name": name, "arguments": json.dumps(arguments)}}
            ]
            self.chat_history[-1][2].update(tool_call_id=identity, name=name, content="Success")
        return result


def request_model(target: str, *, relocation: bool = False) -> FakeModel:
    """Return one original-shaped raw message and retain the offered target schema."""
    model = PeerModel(("send_request", {"target_agent": target, "request": "Report your progress"}))
    if relocation:
        for name, fields in (
            ("pick", ["target_obj"]),
            ("place", ["target_obj", "target_location"]),
        ):
            model.actions.append(
                {
                    "name": name,
                    "parameters": {
                        "type": "object",
                        "properties": {field: {"type": "string"} for field in fields},
                        "required": fields,
                    },
                }
            )
    model.actions.append(
        {
            "name": "send_request",
            "parameters": {
                "type": "object",
                "properties": {"target_agent": {"type": "string"}, "request": {"type": "string"}},
                "required": ["target_agent", "request"],
            },
        }
    )
    return model


def observe_wait_exit(bindings: live_bindings.LivePolicyBindings, agent: int) -> None:
    """Supply definite original-shaped wait termination to the production feedback reducer."""
    feedback = bindings.feedbacks[agent]
    feedback.physical_step()
    feedback._termination(
        f"agent_{agent}",
        SimpleNamespace(_cur_skill_step=[1], _max_skill_steps=500),
        {"skill_name": ["wait"], "batch_idx": [0], "hl_wants_skill_term": [False]},
        ([True], [False], [False]),
        True,
        1,
    )


@pytest.mark.parametrize("enabled", [False, True])
def test_live_relocation_installs_fresh_navigation_for_each_reused_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    """Real live bindings dispatch the model's object and retain peer state across Tasks."""
    # Place observation has its own full harness. Isolate it here so this test
    # specifically composes live ownership, Guard, original mapping and navigation.
    monkeypatch.setattr(live_bindings, "RelocationCompletionBinding", lambda *args: None)
    bindings, runtime, actor = task_bindings(tmp_path)
    runtime._config.relocation_completion_binding = enabled
    assert runtime._habitat_env is not None and runtime._gym_env is not None
    action = runtime._habitat_env.task.actions["agent_0_oracle_nav_action"]
    peer = runtime._habitat_env.task.actions["agent_1_oracle_nav_action"]
    peer_before = dict(vars(peer))
    previous = None
    try:
        for task in (1, 2):
            target = f"object-{task}"
            action._poss_entities.append(SimpleNamespace(name=target))
            index = len(action._poss_entities) - 1
            action.prev_match_target_id = index
            action.prev_nav_done = action.skill_done = True
            request = bind_task(bindings, 0, task, relocation=True)
            assert bindings.contracts[0].invocation_digest == request.request_key()
            feedback = bindings.feedbacks[0]
            model = request_model("agent_1", relocation=True)
            model.response = ("nav_to_obj", {"target_obj": target})
            original: Any = actor.originals[0]
            original.llm_model = model
            mapped = original.chat("current original observation")
            assert mapped == {
                "name": "nav_to_obj",
                "arguments": {"target_obj": target, "robot": "agent_0"},
            }
            assert action.prev_nav_done is not enabled
            assert (feedback._navigation_dispatch is not None) is enabled
            if previous is not None:
                assert not previous.owns("agent_0", bindings.contracts[0])
            previous = feedback._navigation_dispatch
            action.step(index)
            assert action.skill_done is enabled
            assert model.calls == 1 and runtime._gym_env.steps == actor.calls == 0
            bindings.finish(0)
        assert vars(peer) == peer_before
        assert action.queries == (2 if enabled else 0)
    finally:
        bindings.close()


@pytest.mark.parametrize("relocation", [False, True])
def test_live_guard_accepts_only_current_model_bearing_peers(
    tmp_path: Path, relocation: bool
) -> None:
    """Late activation, completion and reuse update communication without resetting a live peer."""
    bindings, runtime, actor = task_bindings(tmp_path)
    try:
        own = bind_task(bindings, 0, 0, relocation=relocation)
        first_model = request_model("agent_1", relocation=relocation)
        cast(Any, actor.originals[0]).llm_model = first_model
        with pytest.raises(IntegrationError, match="another active agent"):
            actor.originals[0].chat("before peer activation")
        bind_task(bindings, 1, 1, relocation=relocation)
        assert actor.originals[0].chat("after peer activation")["name"] == "wait"
        observe_wait_exit(bindings, 0)
        assert actor.originals[0].dispatches == 1
        assert first_model.offered_actions is not None
        message = next(
            tool for tool in first_model.offered_actions if tool["name"] == "send_request"
        )
        assert message["parameters"]["properties"]["target_agent"]["enum"] == ["agent_1"]
        assert bindings.feedbacks[0].request_peer_names("agent_0") == frozenset({"agent_1"})
        assert bindings.feedbacks[1].request_peer_names("agent_1") == frozenset({"agent_0"})
        cast(Any, actor.originals[1]).llm_model = request_model("agent_0", relocation=relocation)
        assert actor.originals[1].chat("reciprocal peer request")["name"] == "wait"
        observe_wait_exit(bindings, 1)
        assert (
            bindings.feedbacks[0].peer_execution_scope("agent_0")["operation_delegation_supported"]
            is False
        )
        bindings.finish(1)
        with pytest.raises(IntegrationError, match="another active agent"):
            actor.originals[0].chat("completed peers cannot receive requests")
        assert bindings.feedbacks[0].peer_execution_scope("agent_0")["peers"] == []
        later = bind_task(bindings, 1, 2, relocation=relocation)
        scope = bindings.feedbacks[0].peer_execution_scope("agent_0")
        assert scope["peers"][0]["canonical_contract"]["invocation_digest"] == later.request_key()
        assert actor.originals[0].chat("new peer attempt")["name"] == "wait"
        observe_wait_exit(bindings, 0)
        assert actor.originals[0].initializations == 1
        assert bindings.feedbacks[0]._contracts["agent_0"].invocation_digest == own.request_key()
        assert runtime._gym_env is not None
        assert actor.calls == runtime._gym_env.steps == 0
        cast(Any, actor.originals[0]).llm_model = request_model("agent_2", relocation=relocation)
        with pytest.raises(IntegrationError, match="another active agent"):
            actor.originals[0].chat("registered but unassigned endpoint")
    finally:
        bindings.close()


def test_failed_live_binding_does_not_advertise_a_peer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failed native initialization rolls back its guard without changing current peer authority."""
    bindings, _, actor = task_bindings(tmp_path)

    def fail_init(*args: Any, **kwargs: Any) -> None:
        """Fail before the attempted endpoint becomes a model-bearing peer."""
        raise RuntimeError("native init sentinel")

    try:
        bind_task(bindings, 0, 0)
        monkeypatch.setattr(actor.originals[1], "init_agent", fail_init)
        with pytest.raises(RuntimeError, match="native init sentinel"):
            bind_task(bindings, 1, 1)
        assert bindings.feedbacks[0].request_peer_names("agent_0") == frozenset()
        assert actor.originals[0].initializations == 1
        assert actor.originals[0].chat("untouched own navigation")["arguments"] == {
            "target_obj": "target-0",
            "robot": "agent_0",
        }
    finally:
        bindings.close()


@pytest.mark.parametrize("count", [1, 2, 3, 4])
def test_sparse_and_sequential_tasks_use_only_assigned_model(tmp_path: Path, count: int) -> None:
    """No endpoint barrier or extra reset; original model initializes exactly once per Task."""
    actor, gym = Actor(count), Gym({0: 1})
    runtime = Runtime(tmp_path, count, gym, actor)
    first, second = invocation(0, ("one", "one")), invocation(1, ("one", "one"))
    outcomes: list[LocalExecutionOutcome] = []
    ready = False
    sent = False

    def arrivals() -> Mapping[int, CanonicalInvocation]:
        """Deliver the next authentic Control assignment only after first local completion."""
        nonlocal sent
        if ready and not sent:
            sent = True
            return {0: second}
        return {}

    def completed(agent: int, request: CanonicalInvocation, outcome: LocalExecutionOutcome) -> None:
        """Count exact completion and enable the simulated next Control dispatch."""
        nonlocal ready
        assert agent == 0 and request in (first, second)
        ready = True
        outcomes.append(outcome)

    _, summary = runtime.execute_live(
        {0: first}, arrivals, lambda: False, lambda *args: None, completed, 0.1
    )
    assert gym.steps == actor.calls == 2
    assert actor.originals[0].initializations == 2
    assert all(agent.initializations == agent.dispatches == 0 for agent in actor.originals[1:])
    assert all(
        outcome.state == "COMPLETED" and not outcome.benchmark_task_achieved for outcome in outcomes
    )
    assert summary["identity"]["episode_reset_count"] == 1
    assert runtime.test_diagnostics.terminals == [(2, "all_local_slots_finished")]
    assert [
        policy._high_level_policy.llm_agent for policy in actor._active_policies
    ] == actor.originals


def test_later_endpoint_activation_preserves_running_peer(tmp_path: Path) -> None:
    """An assignment arriving between steps leaves a peer's model and skill state intact."""
    actor, gym = Actor(3), Gym({0: 3, 1: 2})
    runtime = Runtime(tmp_path, 3, gym, actor)
    first, second = invocation(0, ("left", "right")), invocation(1, ("left", "right"))
    sent = False
    results: dict[str, int] = {}

    def arrivals() -> Mapping[int, CanonicalInvocation]:
        """Simulate the second real dispatch after the first physical step."""
        nonlocal sent
        if gym.steps == 1 and not sent:
            sent = True
            return {1: second}
        return {}

    def completed(agent: int, request: CanonicalInvocation, outcome: LocalExecutionOutcome) -> None:
        """Record exact Task/step identity; completion does not stop its active peer."""
        del agent
        results[request.task_id] = outcome.simulator_steps

    _, summary = runtime.execute_live(
        {0: first}, arrivals, lambda: False, lambda *args: None, completed, 0.1
    )
    assert results == {"task-0": 3, "task-1": 2}
    assert actor.originals[0].initializations == actor.originals[1].initializations == 1
    assert actor.originals[0].llm_model.calls == 3
    assert actor.originals[1].llm_model.calls == 1
    assert actor.originals[2].initializations == 0
    assert summary["identity"]["simulator_steps"] == 3


def test_live_loop_closes_bad_terminate_endpoint_and_keeps_peer_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An original episode-abort request becomes one failed endpoint, not a long hang."""
    actor, gym = Actor(2), Gym({1: 2})
    runtime = Runtime(tmp_path, 2, gym, actor)
    first, second = invocation(0, ("left", "right")), invocation(1, ("left", "right"))

    def terminal_failure(
        feedback: Stage2ExecutionFeedback, agent_name: str
    ) -> dict[str, Any] | None:
        """Inject only the already-observed original abort at the post-step boundary."""
        pending = feedback._pending.get(agent_name)
        if agent_name == "agent_0" and pending is not None and pending.physical_steps >= 1:
            return {
                "failure_basis": "original-skill-bad-terminate",
                "tool_name": pending.document["tool_name"],
                "termination": {"bad_terminate": True},
            }
        return None

    monkeypatch.setattr(Stage2ExecutionFeedback, "terminal_failure", terminal_failure)
    completed: list[LocalExecutionOutcome] = []
    _, summary = runtime.execute_live(
        {0: first, 1: second},
        lambda: {},
        lambda: False,
        lambda *args: None,
        lambda agent, request, outcome: completed.append(outcome),
        0.1,
    )
    assert gym.steps == actor.calls == 2
    assert [outcome.state for outcome in completed] == ["FAILED", "COMPLETED"]
    assert completed[0].terminal_basis == "original-skill-bad-terminate"
    assert completed[1].local_skill_completed is True
    assert summary["termination_reason"] == "all_local_slots_finished"
    failure = json.loads((tmp_path / "live-world-failure.json").read_bytes())
    assert failure["failure_owner"] == "SUT_SYSTEM"
    assert failure["local_failure"]["termination"]["bad_terminate"] is True


def dependent_invocation(task: int) -> CanonicalInvocation:
    """Declare two independent Actor chains without inventing a dispatch for either successor."""
    body = invocation(task, ("left", "right", "left", "right")).as_dict()
    session = cast(dict[str, Any], body["execution_session"])
    for slot in session["slots"]:
        if slot["task_id"] in {"task-2", "task-3"}:
            slot["dependencies"] = ["task-0" if slot["task_id"] == "task-2" else "task-1"]
    session["digest"] = (
        "sha256:"
        + hashlib.sha256(
            json.dumps(
                {key: value for key, value in session.items() if key != "digest"},
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
    )
    return parse_canonical_invocation({"invocation": body})


@pytest.mark.parametrize("peer_finish", [1, 4])
def test_failed_predecessor_closes_after_real_peers_without_waiting_for_missing_successor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, peer_finish: int
) -> None:
    """A failed prerequisite cannot create its successor or stop an already executing peer."""
    actor, gym = Actor(2), Gym({0: 99, 1: peer_finish})
    runtime = Runtime(tmp_path, 2, gym, actor)
    observed: list[tuple[str, str, int]] = []
    sent = False

    def terminal_failure(
        feedback: Stage2ExecutionFeedback, agent_name: str
    ) -> dict[str, Any] | None:
        """Represent one actual local failure after two original steps."""
        del feedback
        if agent_name == "agent_0" and gym.steps >= 2:
            return {"failure_basis": "original-skill-bad-terminate"}
        return None

    def arrivals() -> Mapping[int, CanonicalInvocation]:
        """Control can release the successful peer's successor only before Group failure."""
        nonlocal sent
        if not sent and observed == [("task-1", "COMPLETED", 1)]:
            sent = True
            return {1: dependent_invocation(3)}
        return {}

    def completed(agent: int, request: CanonicalInvocation, outcome: LocalExecutionOutcome) -> None:
        """Retain original terminal state and physical step for each real dispatch."""
        del agent
        observed.append((request.task_id, outcome.state, outcome.simulator_steps))

    monkeypatch.setattr(Stage2ExecutionFeedback, "terminal_failure", terminal_failure)
    _, summary = runtime.execute_live(
        {0: dependent_invocation(0), 1: dependent_invocation(1)},
        arrivals,
        lambda: False,
        lambda *args: None,
        completed,
        0.01,
    )
    assert summary["termination_reason"] == "local_failure_drained"
    progress = summary["session_progress"]
    assert progress["failed_slots"] == [["task-0", "role"]]
    assert progress["active_slots"] == []
    assert progress["undispatched_slots"] == (
        [["task-2", "role"]] if peer_finish == 1 else [["task-2", "role"], ["task-3", "role"]]
    )
    assert progress["declared_slot_count"] == 4
    assert progress["terminal_slot_count"] == len(observed) == (3 if peer_finish == 1 else 2)
    assert ("task-0", "FAILED", 2) in observed
    assert ("task-1", "COMPLETED", peer_finish) in observed
    assert all(task != "task-2" for task, _, _ in observed)
    assert gym.steps == actor.calls == max(2, peer_finish)
    assert runtime.test_diagnostics.terminals == [(gym.steps, "local_failure_drained")]


@pytest.mark.parametrize("with_failure", [False, True])
def test_completed_slot_is_not_a_failed_session(with_failure: bool) -> None:
    """An unsent successor remains pending after success; only actual failure closes a session."""
    ledger = LiveSlotLedger((0, 1))
    ledger.admit(0, dependent_invocation(0))
    ledger.finish(0, failed=with_failure)
    assert not ledger.complete()
    assert ledger.failure_drained() is with_failure
    assert ledger.progress()["terminal_slot_count"] == 1
    assert ledger.progress()["dispatched_slot_count"] == 1
    assert ledger.progress()["undispatched_slots"] == [
        ["task-1", "role"],
        ["task-2", "role"],
        ["task-3", "role"],
    ]


def test_group_cancel_preserves_failed_predecessor_and_cancels_only_active_peer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Existing explicit cancellation ends a live peer without rewriting prior failure facts."""
    actor, gym = Actor(2), Gym({0: 99, 1: 99})
    runtime = Runtime(tmp_path, 2, gym, actor)

    def terminal_failure(
        feedback: Stage2ExecutionFeedback, agent_name: str
    ) -> dict[str, Any] | None:
        """Expose failure of only the first active endpoint."""
        del feedback
        return (
            {"failure_basis": "original-skill-bad-terminate"} if agent_name == "agent_0" else None
        )

    monkeypatch.setattr(Stage2ExecutionFeedback, "terminal_failure", terminal_failure)
    terminal: list[tuple[str, str]] = []
    _, summary = runtime.execute_live(
        {0: dependent_invocation(0), 1: dependent_invocation(1)},
        lambda: {},
        lambda: gym.steps == 1,
        lambda *args: None,
        lambda agent, request, outcome: terminal.append((request.task_id, outcome.state)),
        0.01,
    )
    assert terminal == [("task-0", "FAILED"), ("task-1", "CANCELLED")]
    assert gym.steps == actor.calls == 1
    assert summary["termination_reason"] == "cancellation"
    assert summary["session_progress"]["failed_slots"] == [["task-0", "role"]]
    assert summary["session_progress"]["undispatched_slots"] == [
        ["task-2", "role"],
        ["task-3", "role"],
    ]


@pytest.mark.parametrize("archive_failed", [False, True])
def test_post_reset_profile_failure_flushes_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, archive_failed: bool
) -> None:
    """A live registry/sensor failure after the one reset retains its original exception."""
    from habitat_local_eaios.shared_world import SharedEmosStage2Runtime

    runtime = Runtime(tmp_path, 2, Gym({}), Actor(2))
    monkeypatch.setattr(SharedEmosStage2Runtime, "initialize", lambda self: None)

    def fail_profile() -> None:
        """Represent failed actual loaded sensor readiness without a second reset."""
        raise IntegrationError("sensor readiness sentinel")

    monkeypatch.setattr(runtime, "_initialize_live_profile", fail_profile)
    if archive_failed:

        def fail_archive(name: str, value: object) -> None:
            """Represent unavailable diagnostic storage without replacing the startup exception."""
            raise OSError("startup archive unavailable")

        monkeypatch.setattr(runtime, "_write_json", fail_archive)
    with pytest.raises(IntegrationError, match="sensor readiness sentinel"):
        runtime.initialize()
    assert runtime.test_diagnostics.terminals == [
        (0, "execution_exception:live_initialization:IntegrationError")
    ]
    if not archive_failed:
        evidence = json.loads((tmp_path / "live-initialization-failure.json").read_bytes())
        assert evidence["exception_type"] == "IntegrationError"
        assert evidence["source_frames"][-1]["function"] == "fail_profile"
        assert evidence["physical_episode_executed"] is False
        assert "sensor readiness sentinel" not in json.dumps(evidence)
    with pytest.raises(IntegrationError, match="cannot restart"):
        runtime.initialize()


def test_successful_live_initialization_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Repeated readiness setup neither resets again nor nests the archived Local How profile."""
    from habitat_local_eaios.shared_world import SharedEmosStage2Runtime

    runtime = Runtime(tmp_path, 2, Gym({}), Actor(2))
    calls: list[str] = []
    monkeypatch.setattr(SharedEmosStage2Runtime, "initialize", lambda self: calls.append("world"))
    monkeypatch.setattr(runtime, "_initialize_live_profile", lambda: calls.append("profile"))
    runtime.initialize()
    runtime.initialize()
    assert calls == ["world", "profile"]


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize("acquisition", [False, True])
def test_loaded_perception_initialization_archives_actual_readiness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int, acquisition: bool
) -> None:
    """Exercise real post-reset readiness writers with registered sensors and no model or step."""
    from habitat_local_eaios.observation_optics import build_optics_declaration
    from habitat_local_eaios.shared_world import SharedEmosStage2Runtime

    run = tmp_path / "run"
    run.mkdir()
    templates = Path(__file__).parents[3] / "scenarios/e1-shared-world-perception"
    sources = []
    for agent in range(count):
        path = run / f"node-{chr(97 + agent)}.toml"
        path.write_bytes((templates / path.name).read_bytes())
        sources.append((agent, path))
    registry = build_endpoint_registry(tuple(sources), run)
    registry_path = run / "endpoint-registry.json"
    registry_path.write_text(json.dumps(registry))
    (run / "observation-optics-declaration.json").write_text(
        json.dumps(build_optics_declaration(tuple(sources)))
    )
    monkeypatch.setattr(
        "habitat_local_eaios.live_world.check_loaded_optics",
        lambda environment, agent, declared: {"status": "observed", "attributes": declared},
    )
    actor, gym = Actor(count), Gym({})
    runtime = Runtime(run, count, gym, actor)
    runtime._config.endpoint_registry_path = registry_path
    runtime._config.enable_observation = True
    runtime._config.enable_observation_acquisition = acquisition
    runtime._config.observation_acquisition_max_steps = 256
    runtime._config.contract_recovery_attempts = 2
    robots = {
        record["agent_id"]: type(record["robot_type"], (), {})() for record in registry["endpoints"]
    }
    sensor = type("DetectedObjectsSensor", (), {"pixel_threshold": 10, "agent_id": None})()
    environment = runtime._habitat_env
    assert environment is not None
    environment.sim = SimpleNamespace(
        ctrl_freq=30.0,
        _sensors={f"agent_{agent}_semantic": object() for agent in range(count)},
        get_agent_data=lambda agent: SimpleNamespace(articulated_agent=robots[agent]),
    )
    environment.task.sensor_suite = SimpleNamespace(sensors={"detected_objects": sensor})
    for policy in actor._active_policies:
        policy._name_to_idx["nav_to_obj"] = 2
        policy._skills[2] = object()
    (run / "local-how-profile.json").write_text(
        '{"schema_version":"roboguide.habitat-local-how-profile/v0.2"}'
    )
    resets: list[bool] = []
    monkeypatch.setattr(SharedEmosStage2Runtime, "initialize", lambda self: resets.append(True))
    runtime.initialize()
    runtime.initialize()
    readiness = json.loads((run / "perception-readiness.json").read_bytes())
    assert readiness["sensors"] == {str(agent): "detected_objects" for agent in range(count)}
    assert runtime._detection_sensors == {agent: "detected_objects" for agent in range(count)}
    assert "observation.verify@v1" in runtime.supported_operations()
    assert ("observation.acquire@v1" in runtime.supported_operations()) is acquisition
    assert resets == [True]
    assert gym.steps == actor.calls == 0
    assert all(agent.llm_model.calls == 0 for agent in actor.originals)
    assert runtime.test_diagnostics.terminals == []
    how = json.loads((run / "local-how-profile.json").read_bytes())
    if acquisition:
        from habitat_local_eaios.execution_lifecycle import (
            EXECUTION_LIFECYCLE_SCHEMA,
            unwrap_execution_lifecycle,
        )

        assert how["schema_version"] == EXECUTION_LIFECYCLE_SCHEMA
        how = unwrap_execution_lifecycle(how, live=True, relocation=False, acquisition=True)
    assert how["schema_version"] == (
        "roboguide.habitat-local-how-profile/v0.16"
        if acquisition
        else "roboguide.habitat-local-how-profile/v0.10"
    )
    if acquisition:
        from habitat_local_eaios.observation_control import observation_control_declaration
        from habitat_local_eaios.view_motion import motion_feedback_declaration
        from habitat_local_eaios.view_recovery import view_recovery_declaration

        assert how["observation_control"] == observation_control_declaration()
        assert how["navigation_dispatch"] == navigation_dispatch.navigation_dispatch_declaration()
        assert how["observation_view_search"] == view_scan.view_scan_declaration()
        assert how["observation_motion_feedback"] == motion_feedback_declaration()
        assert how["observation_viewpoint_recovery"] == view_recovery_declaration()
    else:
        assert "observation_control" not in how


@pytest.mark.parametrize("count", [1, 2, 3, 4])
@pytest.mark.parametrize("failed_predecessor", [False, True])
def test_live_pipe_relays_later_assignments_and_early_terminal_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int, failed_predecessor: bool
) -> None:
    """Exercise real parent/child IPC with one reset and two sequential Control dispatches."""
    import multiprocessing
    import threading

    from habitat_local_eaios import live_world, shared_world
    from habitat_local_eaios.crabagent_backend import CrabAgentBackendConfig

    actor, gym = Actor(count), Gym({0: 1})
    runtime = Runtime(tmp_path, count, gym, actor)
    runtime._config.endpoint_registry_path = tmp_path / "registry.json"
    starts: list[bool] = []
    monkeypatch.setattr(runtime, "initialize", lambda: starts.append(True))
    monkeypatch.setattr(runtime, "supported_operations", lambda: ("mobility.move@v1",))
    monkeypatch.setattr(runtime, "close", lambda: None)
    monkeypatch.setattr(runtime, "final_metrics", lambda: {"pddl_success": False})
    monkeypatch.setattr(live_world, "LiveEmosStage2Runtime", lambda config, ids: runtime)
    parent, child = multiprocessing.Pipe()
    thread = threading.Thread(
        target=shared_world._child_world_process,
        args=(child, runtime._config, tuple(range(count))),
        daemon=True,
    )
    thread.start()
    assert parent.poll(2)
    ready = parent.recv()
    assert ready[0] == "READY", ready
    assert "original EMOS Stage2 episode episode" in ready[1]["detail"]
    world = shared_world.ProcessWorldService(
        cast(CrabAgentBackendConfig, runtime._config), tuple(range(count))
    )
    world._connection, world._process, world._ready = parent, thread, True
    first, second = invocation(0, ("one", "one")), invocation(1, ("one", "one"))
    observed: list[str] = []
    sent = False

    def terminal_failure(
        feedback: Stage2ExecutionFeedback, agent_name: str
    ) -> dict[str, Any] | None:
        """Expose a local failure only in the failure case, preserving the original pipe path."""
        del feedback, agent_name
        return {"failure_basis": "original-skill-bad-terminate"} if failed_predecessor else None

    monkeypatch.setattr(Stage2ExecutionFeedback, "terminal_failure", terminal_failure)

    def arrivals() -> Mapping[int, CanonicalInvocation]:
        """Send the second committed Task only after reading the first early terminal."""
        nonlocal sent
        if observed and not sent and not failed_predecessor:
            sent = True
            return {0: second}
        return {}

    def completed(agent: int, request: CanonicalInvocation, outcome: LocalExecutionOutcome) -> None:
        """Consume each exact child terminal once, before the shared world ends."""
        assert agent == 0 and outcome.state == ("FAILED" if failed_predecessor else "COMPLETED")
        observed.append(request.task_id)

    try:
        _, summary = world.run_live(
            {0: first}, arrivals, lambda: False, lambda *args: None, completed, 1.0
        )
        assert starts == [True]
        assert observed == (["task-0"] if failed_predecessor else ["task-0", "task-1"])
        steps = 1 if failed_predecessor else 2
        assert gym.steps == actor.calls == steps
        assert [agent.initializations for agent in actor.originals] == [steps] + [0] * (count - 1)
        if failed_predecessor:
            assert summary["termination_reason"] == "local_failure_drained"
            assert summary["session_progress"]["undispatched_slots"] == [["task-1", "role"]]
            assert not sent
        assert summary["official_metrics"]["pddl_success"] is False
    finally:
        parent.send(("CLOSE", None))
        thread.join(timeout=2)
        parent.close()
    assert not thread.is_alive()


def test_episode_end_and_exception_preserve_original_terminal_evidence(tmp_path: Path) -> None:
    """Early episode termination fails unfinished work; action exceptions remain original faults."""
    actor, gym = Actor(2), Gym({0: 99}, done_at=1)
    runtime = Runtime(tmp_path, 2, gym, actor)
    request = invocation(0, ("one",))
    observed: list[LocalExecutionOutcome] = []
    runtime.execute_live(
        {0: request},
        lambda: {},
        lambda: False,
        lambda *args: None,
        lambda agent, req, outcome: observed.append(outcome),
        0.1,
    )
    assert observed[0].state == "FAILED" and not observed[0].benchmark_task_achieved
    actor, gym = Actor(2, fail_at=2), Gym({0: 99})
    runtime = Runtime(tmp_path / "fault", 2, gym, actor)
    with pytest.raises(RuntimeError, match="original actor sentinel"):
        runtime.execute_live(
            {0: request}, lambda: {}, lambda: False, lambda *args: None, lambda *args: None, 0.1
        )
    assert gym.steps == 1
    assert runtime.test_diagnostics.terminals == [(1, "execution_exception:RuntimeError")]
    assert runtime.test_diagnostics.persisted_steps == [1]
    failure = json.loads((runtime.directory / "live-world-failure.json").read_bytes())
    assert failure["identity"]["simulator_steps"] == 1
    assert failure["official_metrics"]["pddl_success"] is False


@pytest.mark.parametrize("conversion_raises", [False, True])
def test_optional_final_info_fault_retains_failure_identity_and_official_metrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, conversion_raises: bool
) -> None:
    """One unsupported optional value cannot erase the completed step or primary exception."""
    actor, gym = Actor(2, fail_at=2), Gym({0: 99})
    runtime = Runtime(tmp_path, 2, gym, actor)
    original_step = gym.step

    class FaultingArray:
        """Represent a failed optional device-to-JSON conversion after the real step."""

        def tolist(self) -> list[float]:
            """Retain the original read fault without changing the actor's exception."""
            raise RuntimeError("optional conversion sentinel")

    def step_with_unsupported_detail(action: Any) -> tuple[Any, float, bool, dict[str, Any]]:
        """Keep the actual step result while adding one non-serializable optional field."""
        observation, reward, done, info = original_step(action)
        return (
            observation,
            reward,
            done,
            dict(info, optional_detail=FaultingArray() if conversion_raises else object()),
        )

    monkeypatch.setattr(gym, "step", step_with_unsupported_detail)
    with pytest.raises(RuntimeError, match="original actor sentinel"):
        runtime.execute_live(
            {0: invocation(0, ("one",))},
            lambda: {},
            lambda: False,
            lambda *args: None,
            lambda *args: None,
            0.1,
        )
    failure = json.loads((runtime.directory / "live-world-failure.json").read_bytes())
    assert failure["identity"]["simulator_steps"] == gym.steps == 1
    assert failure["termination_reason"] == "execution_exception:RuntimeError"
    assert failure["official_metrics"]["pddl_success"] is False
    assert failure["final_info"] == {
        "pddl_success": False,
        "optional_detail": {"status": "unavailable", "reason": "non_json_measurement"},
    }
    assert runtime.test_diagnostics.terminals == [(1, "execution_exception:RuntimeError")]


def test_ledger_rejects_duplicate_overlap_migration_and_coupled_tasks() -> None:
    """Logical bindings remain immutable; this profile never downgrades collaboration."""
    ledger = LiveSlotLedger((0, 1, 2))
    first, second = invocation(0, ("one", "one")), invocation(1, ("one", "one"))
    ledger.admit(0, first)
    with pytest.raises(IntegrationError, match="overlaps"):
        ledger.admit(0, second)
    ledger.finish(0)
    with pytest.raises(IntegrationError, match="repeats"):
        ledger.admit(0, first)
    with pytest.raises(IntegrationError, match="migrate"):
        ledger.admit(1, second)
    with pytest.raises(IntegrationError, match="independent"):
        LiveSlotLedger((0,)).admit(0, invocation(0, ("one",), coupled=True))
    ledger.admit(0, second)
    ledger.finish(0)
    assert ledger.complete()


def test_ledger_accepts_multiple_roles_of_one_task_on_distinct_endpoints() -> None:
    """A concurrent multi-role Task uses one endpoint per logical Actor Role."""
    ledger = LiveSlotLedger((0, 1))
    first, second = multi_role_invocation(0), multi_role_invocation(1)
    ledger.admit(0, first)
    ledger.admit(1, second)
    assert not ledger.complete()
    ledger.finish(0)
    ledger.finish(1)
    assert ledger.complete()


def test_ledger_rejects_invalid_multi_role_topology_before_mutation() -> None:
    """Direct dispatch cannot bypass task cardinality, Actor identity or endpoint exclusion."""
    first, second = multi_role_invocation(0), multi_role_invocation(1)
    single = LiveSlotLedger((0,))
    with pytest.raises(IntegrationError, match="role count"):
        single.admit(0, first)
    assert single.session is None and not single.seen

    body = first.as_dict()
    session = cast(dict[str, Any], body["execution_session"])
    session["slots"][1]["actor_id"] = "actor-0"
    session.pop("digest")
    session["digest"] = (
        "sha256:"
        + hashlib.sha256(
            json.dumps(session, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    )
    duplicate = parse_canonical_invocation({"invocation": body})
    ledger = LiveSlotLedger((0, 1))
    with pytest.raises(IntegrationError, match="distinct logical Actors"):
        ledger.admit(0, duplicate)
    assert ledger.session is None and not ledger.seen

    ledger.admit(0, first)
    ledger.finish(0)
    with pytest.raises(IntegrationError, match="reuse one endpoint"):
        ledger.admit(0, second)
    assert len(ledger.seen) == 1 and not ledger.active
    ledger.admit(1, second)
    ledger.finish(1)
    assert ledger.complete()


@pytest.mark.parametrize("count", [32, 33])
def test_ledger_slot_budget_counts_roles(count: int) -> None:
    """The immutable session budget is exact slot coverage, independent of Task grouping."""
    ledger = LiveSlotLedger((0,))
    request = invocation(0, ("one",) * count)
    if count == 32:
        ledger.admit(0, request)
        assert len(ledger.session.slots) == 32
    else:
        with pytest.raises(IntegrationError, match="bounded independent"):
            ledger.admit(0, request)
        assert ledger.session is None


def test_multi_role_loop_waits_for_control_followup_without_restarting_peers(
    tmp_path: Path,
) -> None:
    """Early Role completion preserves its peer; only explicit dispatch activates cached reads."""
    actor, gym = Actor(2), Gym({0: 1, 1: 3})
    runtime = Runtime(tmp_path, 2, gym, actor)
    simulator = SimpleNamespace(
        habitat_config=SimpleNamespace(object_ids_start=100), scene_obj_ids=[42, 43]
    )
    assert runtime._habitat_env is not None
    runtime._habitat_env.task.pddl_problem = SimpleNamespace(
        get_ordered_entities_list=lambda: [SimpleNamespace(name=f"target-{i}") for i in range(2)],
        sim_info=SimpleNamespace(
            search_for_entity=lambda entity: int(entity.name[-1]), sim=simulator
        ),
    )
    gym._last_obs = {"detected_objects": [142, 143]}
    navigation = {agent: multi_role_invocation(agent, with_followup=True) for agent in range(2)}
    results: dict[tuple[str, int], int] = {}
    sent = False

    def arrivals() -> Mapping[int, CanonicalInvocation]:
        """Represent a later Control dispatch after both prerequisite Role terminal facts."""
        nonlocal sent
        if len(results) == 2 and not sent:
            assert gym.steps == 3
            sent = True
            return {agent: multi_role_invocation(agent, observation=True) for agent in range(2)}
        return {}

    def completed(agent: int, request: CanonicalInvocation, outcome: LocalExecutionOutcome) -> None:
        """Bind each terminal fact to its actual Role without asserting official success."""
        assert outcome.state == "COMPLETED" and not outcome.benchmark_task_achieved
        results[(request.task_id, agent)] = outcome.simulator_steps

    _, summary = runtime.execute_live(
        navigation, arrivals, lambda: False, lambda *args: None, completed, 0.1
    )
    assert results == {
        ("shared-task", 0): 1,
        ("shared-task", 1): 3,
        ("observe-task", 0): 3,
        ("observe-task", 1): 3,
    }
    assert actor.calls == gym.steps == 3
    assert [agent.initializations for agent in actor.originals] == [1, 1]
    assert [agent.llm_model.calls for agent in actor.originals] == [1, 3]
    reads = [json.loads(path.read_bytes()) for path in tmp_path.glob("observation-*.json")]
    assert len(reads) == 2
    assert all(read["condition_holds"] is True and read["simulator_steps"] == 3 for read in reads)
    assert summary["identity"]["episode_reset_count"] == 1
    assert runtime.test_diagnostics.terminals == [(3, "all_local_slots_finished")]


def test_perception_negative_read_completes_only_observation(tmp_path: Path) -> None:
    """A cached negative observation calls neither a model nor actor/Gym nor official success."""
    actor, gym = Actor(2), Gym({})
    runtime = Runtime(tmp_path, 2, gym, actor)
    assert runtime._habitat_env is not None
    simulator = SimpleNamespace(
        habitat_config=SimpleNamespace(object_ids_start=100),
        scene_obj_ids=list(range(8)),
        ctrl_freq=30.0,
    )
    runtime._habitat_env.task.pddl_problem = SimpleNamespace(
        get_ordered_entities_list=lambda: [SimpleNamespace(name="object-a")],
        sim_info=SimpleNamespace(search_for_entity=lambda entity: 7, sim=simulator),
    )
    runtime._habitat_env.sim = simulator

    def forbidden_context() -> Any:
        """Original text acquisition can sample RNG and is forbidden for a cached read."""
        raise AssertionError("observation activated original text context acquisition")

    runtime._habitat_env.task.get_task_text_context = forbidden_context
    completed: list[LocalExecutionOutcome] = []
    runtime.execute_live(
        {1: invocation(0, ("observer",), observation=True)},
        lambda: {},
        lambda: False,
        lambda *args: None,
        lambda agent, request, outcome: completed.append(outcome),
        0.1,
    )
    assert actor.calls == gym.steps == 0
    assert all(agent.initializations == 0 for agent in actor.originals)
    assert completed[0].state == "COMPLETED" and not completed[0].local_skill_completed
    observation = json.loads(next(tmp_path.glob("observation-*.json")).read_bytes())
    assert observation["condition_holds"] is False and observation["status"] == "observed"
    assert "pddl_success" not in observation


@pytest.mark.parametrize("undispatched_successor", [False, True])
@pytest.mark.parametrize("per_step_pause", [False, True])
@pytest.mark.parametrize(
    "detected_at,budget,world_limit,expected_state,expected_steps",
    [
        (3, 4, 8, "COMPLETED", 3),
        (None, 4, 8, "FAILED", 4),
        (560, 256, 4000, "FAILED", 256),
        (560, 4000, 4000, "COMPLETED", 560),
    ],
)
def test_active_acquisition_requires_actual_detection_not_navigation_completion(
    tmp_path: Path,
    detected_at: int | None,
    budget: int,
    world_limit: int,
    expected_state: str,
    expected_steps: int,
    undispatched_successor: bool,
    per_step_pause: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Use the exact declared lifetime; long approaches never renew the original budget."""
    from habitat_local_eaios import live_world as live_module
    from habitat_local_eaios.observation_control import ObservationAcquisitionControl

    original_control = ObservationAcquisitionControl

    def control(*args: Any, **kwargs: Any) -> Any:
        """Isolate pause policy from model-request policy while using the actual live loop."""
        return original_control(*args, **dict(kwargs, per_step_pause=per_step_pause))

    monkeypatch.setattr(live_module, "ObservationAcquisitionControl", control)

    class DetectionGym(Gym):
        """Update only the returned original sensor cache at a prescribed physical step."""

        def step(self, action: Any) -> tuple[Any, float, bool, dict[str, bool]]:
            """Count one original step and expose observed detection independently of navigation."""
            result = super().step(action)
            self._last_obs["detected_objects"] = [107] if self.steps == detected_at else []
            return result

    actor, gym = Actor(2), DetectionGym({0: 1})
    runtime = Runtime(tmp_path, 2, gym, actor)
    runtime._config.max_steps = world_limit
    runtime._config.enable_observation_acquisition = True
    runtime._config.observation_acquisition_max_steps = budget
    runtime.registry["endpoints"][0]["operations"].append("observation.acquire@v1")
    assert runtime._habitat_env is not None
    simulator = SimpleNamespace(
        habitat_config=SimpleNamespace(object_ids_start=100),
        scene_obj_ids=list(range(8)),
        ctrl_freq=30.0,
    )
    runtime._habitat_env.task.pddl_problem = SimpleNamespace(
        get_ordered_entities_list=lambda: [SimpleNamespace(name="object-a")],
        sim_info=SimpleNamespace(search_for_entity=lambda entity: 7, sim=simulator),
    )
    runtime._habitat_env.sim = simulator
    actors = ("observer", "observer") if undispatched_successor else ("observer",)
    request_body = invocation(0, actors, observation=True).as_dict()
    request_body.update(operation="observation.acquire@v1", objective="Navigate to object-a")
    request = parse_canonical_invocation({"invocation": request_body})
    terminal: list[LocalExecutionOutcome] = []
    _, summary = runtime.execute_live(
        {0: request},
        lambda: {},
        lambda: False,
        lambda *args: None,
        lambda agent, request, outcome: terminal.append(outcome),
        0.1,
    )
    assert actor.calls == gym.steps == expected_steps
    assert terminal[0].state == expected_state
    assert terminal[0].local_skill_completed is False
    if undispatched_successor and expected_state == "FAILED":
        assert summary["termination_reason"] == "local_failure_drained"
        assert summary["session_progress"]["undispatched_slots"] == [["task-1", "role"]]
    assert summary["identity"]["episode_reset_count"] == 1
    receipt = json.loads(next(tmp_path.glob("observation-*.json")).read_bytes())
    assert receipt["condition_holds"] is (detected_at is not None and detected_at <= expected_steps)
    assert receipt["acquisition_steps"] == expected_steps
    assert receipt["acquisition_max_steps"] == budget
    assert actor.originals[1].initializations == 0


def test_active_acquisition_guard_retains_exact_entity_binding() -> None:
    """A new motion-permitting capability does not authorize another target or manipulation."""
    from habitat_local_eaios.stage2_contract import Stage2ContractViolation, Stage2ExecutionContract

    body = invocation(0, ("observer",), observation=True).as_dict()
    body["operation"] = "observation.acquire@v1"
    request = parse_canonical_invocation({"invocation": body})
    contract = Stage2ExecutionContract.for_invocation(request)
    contract.validate(
        "observer", {"name": "nav_to_obj", "arguments": {"target_obj": "object-a"}}, frozenset()
    )
    for action in (
        {"name": "nav_to_obj", "arguments": {"target_obj": "object-b"}},
        {"name": "pick", "arguments": {"target_obj": "object-a"}},
    ):
        with pytest.raises(Stage2ContractViolation):
            contract.validate("observer", action, frozenset())
    with pytest.raises(IntegrationError, match="no Stage2 execution profile"):
        Stage2ExecutionContract.for_invocation(invocation(0, ("observer",), observation=True))


def test_perception_diagnostics_flush_even_when_terminal_sampling_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed actor and final cache read preserve prior rows and the original exception."""
    from habitat_local_eaios import live_world as live_module
    from habitat_local_eaios.perception import cached_detection_observations

    monkeypatch.setenv("ROBOGUIDE_B1_PHYSICAL_DIAGNOSTICS", "1")
    actor, gym = Actor(2, fail_at=3), Gym({0: 99})
    runtime = Runtime(tmp_path, 2, gym, actor)
    runtime._config.enable_observation_acquisition = True
    runtime._config.observation_acquisition_max_steps = 256
    runtime.registry["endpoints"][0]["operations"].append("observation.acquire@v1")
    env = runtime._habitat_env
    assert env is not None
    env.sim = SimpleNamespace(
        habitat_config=SimpleNamespace(object_ids_start=100), scene_obj_ids=[42], ctrl_freq=30.0
    )
    env.task.sensor_suite = SimpleNamespace(
        sensors={"detected_objects": SimpleNamespace(agent_id=None, pixel_threshold=2)}
    )
    env.task.pddl_problem = SimpleNamespace(
        get_ordered_entities_list=lambda: [SimpleNamespace(name="object-a")],
        sim_info=SimpleNamespace(
            sim=env.sim,
            search_for_entity=lambda entity: 0,
            get_entity_pos=lambda entity: (0.0, 0.0, 0.0),
        ),
    )
    original_cache = cached_detection_observations

    def failed_terminal_cache(*args: Any) -> Any:
        """Fail the final optional read only, after two original fake physical steps."""
        if actor.calls == 3:
            raise OSError("terminal cache unavailable")
        return original_cache(*args)

    monkeypatch.setattr(live_module, "cached_detection_observations", failed_terminal_cache)
    body = invocation(0, ("observer",), observation=True).as_dict()
    body.update(operation="observation.acquire@v1", objective="Navigate to object-a")
    request = parse_canonical_invocation({"invocation": body})
    with pytest.raises(RuntimeError, match="original actor sentinel"):
        runtime.execute_live(
            {0: request}, lambda: {}, lambda: False, lambda *args: None, lambda *args: None, 0.1
        )
    assert gym.steps == 2
    audit = json.loads((tmp_path / "perception-diagnostics-audit.json").read_bytes())
    assert audit["writer"]["records_written"] == 1
    assert audit["writer"]["pending_records"] == 0
    assert (tmp_path / "perception-diagnostics.jsonl").is_file()


def test_already_observed_acquisition_finishes_without_movement_or_model(tmp_path: Path) -> None:
    """An existing true sample needs no motion; it still cannot assert official joint success."""
    actor, gym = Actor(2), Gym({})
    runtime = Runtime(tmp_path, 2, gym, actor)
    runtime._config.enable_observation_acquisition = True
    runtime._config.observation_acquisition_max_steps = 256
    runtime.registry["endpoints"][0]["operations"].append("observation.acquire@v1")
    assert runtime._habitat_env is not None
    simulator = SimpleNamespace(
        habitat_config=SimpleNamespace(object_ids_start=100), scene_obj_ids=[42]
    )
    runtime._habitat_env.task.pddl_problem = SimpleNamespace(
        get_ordered_entities_list=lambda: [SimpleNamespace(name="object-a")],
        sim_info=SimpleNamespace(search_for_entity=lambda entity: 0, sim=simulator),
    )
    gym._last_obs["detected_objects"] = [142]
    body = invocation(0, ("observer",), observation=True).as_dict()
    body["operation"] = "observation.acquire@v1"
    request = parse_canonical_invocation({"invocation": body})
    outcomes: list[LocalExecutionOutcome] = []
    _, summary = runtime.execute_live(
        {0: request},
        lambda: {},
        lambda: False,
        lambda *args: None,
        lambda agent, request, outcome: outcomes.append(outcome),
        0.1,
    )
    assert len(outcomes) == 1 and outcomes[0].state == "COMPLETED"
    assert outcomes[0].terminal_basis == "condition-observed-true"
    assert not outcomes[0].benchmark_task_achieved
    assert actor.calls == gym.steps == 0
    assert all(agent.initializations == 0 for agent in actor.originals)
    assert summary["termination_reason"] == "all_local_slots_finished"
    receipt = json.loads(next(tmp_path.glob("observation-*.json")).read_bytes())
    assert receipt["condition_holds"] is True and receipt["acquisition_steps"] == 0


def test_local_acquisition_success_does_not_latch_the_joint_terminal_goal(tmp_path: Path) -> None:
    """Different successful observation times cannot manufacture simultaneous official truth."""

    class TransientDetectionGym(Gym):
        """Expose non-overlapping actual cached detections while leaving official failure intact."""

        def step(self, action: Any) -> tuple[Any, float, bool, dict[str, bool]]:
            """Advance exactly once and publish the detections from that same fake step."""
            result = super().step(action)
            self._last_obs = {
                "agent_0_detected_objects": [142] if self.steps == 2 else [],
                "agent_1_detected_objects": [143] if self.steps == 4 else [],
            }
            return result

    actor, gym = Actor(2), TransientDetectionGym({0: 1, 1: 1})
    runtime = Runtime(tmp_path, 2, gym, actor)
    runtime._config.enable_observation_acquisition = True
    runtime._config.observation_acquisition_max_steps = 6
    runtime._detection_sensors = {agent: f"agent_{agent}_detected_objects" for agent in range(2)}
    simulator = SimpleNamespace(
        habitat_config=SimpleNamespace(object_ids_start=100), scene_obj_ids=[42, 43], ctrl_freq=30.0
    )
    assert runtime._habitat_env is not None
    runtime._habitat_env.task.pddl_problem = SimpleNamespace(
        get_ordered_entities_list=lambda: [
            SimpleNamespace(name="object-a"),
            SimpleNamespace(name="object-b"),
        ],
        sim_info=SimpleNamespace(
            search_for_entity=lambda entity: 0 if entity.name == "object-a" else 1,
            sim=simulator,
        ),
    )
    requests = {}
    for agent, entity in enumerate(("object-a", "object-b")):
        runtime.registry["endpoints"][agent]["operations"].append("observation.acquire@v1")
        body = invocation(agent, ("observer-a", "observer-b"), observation=True).as_dict()
        body.update(
            operation="observation.acquire@v1",
            objective=f"Navigate to {entity}",
            parameters={"expected": f"detected({entity})"},
        )
        requests[agent] = parse_canonical_invocation({"invocation": body})
    terminal: dict[int, LocalExecutionOutcome] = {}
    _, summary = runtime.execute_live(
        requests,
        lambda: {},
        lambda: False,
        lambda *args: None,
        lambda agent, request, outcome: terminal.update({agent: outcome}),
        0.1,
    )
    assert actor.calls == gym.steps == 4
    assert {agent: outcome.simulator_steps for agent, outcome in terminal.items()} == {0: 2, 1: 4}
    assert all(outcome.state == "COMPLETED" for outcome in terminal.values())
    assert all(not outcome.benchmark_task_achieved for outcome in terminal.values())
    assert [agent.llm_model.calls for agent in actor.originals] == [2, 4]
    assert gym._last_obs["agent_0_detected_objects"] == []
    assert summary["final_info"]["pddl_success"] is False
    assert summary["identity"]["episode_reset_count"] == 1
    receipts = [json.loads(path.read_bytes()) for path in tmp_path.glob("observation-*.json")]
    assert sorted(receipt["simulator_steps"] for receipt in receipts) == [2, 4]
    assert all(receipt["condition_holds"] is True for receipt in receipts)


def test_live_coordinator_has_no_unused_endpoint_barrier(tmp_path: Path) -> None:
    """One of three registered endpoints can finish its one-slot session without peer dispatch."""
    import threading

    sources = node_sources(tmp_path, 3)
    registry = build_endpoint_registry(sources, tmp_path)
    path = tmp_path / "endpoint-registry.json"
    path.write_text(json.dumps(registry))
    terminal = threading.Event()

    class World:
        """Use actual coordinator callbacks with one synthetic local result."""

        def start(self) -> None:
            """No real vendor process is started for coordinator conformance."""

        def is_ready(self) -> bool:
            """Report the fake loaded world as ready."""
            return True

        def readiness_detail(self) -> str:
            """Expose a diagnostic identifying the synthetic source."""
            return "synthetic"

        def supported_operations(self) -> tuple[str, ...]:
            """Advertise exactly the fake world's navigation support."""
            return ("mobility.move@v1",)

        def run_live(
            self,
            initial: Any,
            arrivals: Any,
            cancelled: Any,
            running: Any,
            completed: Any,
            budget: Any,
        ) -> Any:
            """Return one exact assigned local terminal; no waiting for other endpoints."""
            del arrivals, cancelled, budget
            assert set(initial) == {0}
            running(0, "synthetic running")
            outcome = LocalExecutionOutcome(
                "COMPLETED",
                "synthetic local completion",
                "episode",
                "scene",
                "target-0",
                1,
                (0.0, 0.0, 0.0),
                (0.0, 0.0, 0.0),
            )
            completed(0, initial[0], outcome)
            terminal.set()
            return {0: outcome}, {
                "identity": {"simulator_steps": 1},
                "official_metrics": {"pddl_success": False},
            }

        def shutdown(self) -> None:
            """Release only the synthetic instance."""

    coordinator = LiveWorldCoordinator(World(), path, 0.1, tmp_path)
    endpoint = NodeEndpoint("node-a", 0, ExecutionStore(tmp_path / "store.sqlite3"), coordinator)
    request = invocation(0, ("one",))
    try:
        response = endpoint.accept({"invocation": request.as_dict()})
        endpoint.dispatch(str(response["execution_id"]))
        assert terminal.wait(2)
        record = endpoint.store().get(str(response["execution_id"]))
        assert record is not None and record["state"] == "COMPLETED"
    finally:
        coordinator.shutdown()


def test_missing_followup_dispatch_times_out_without_fabricating_completion(tmp_path: Path) -> None:
    """A released local endpoint can wait for Control, but an absent Task remains unfinished."""
    actor, gym = Actor(2), Gym({0: 1})
    runtime = Runtime(tmp_path, 2, gym, actor)
    _, summary = runtime.execute_live(
        {0: invocation(0, ("one", "one"))},
        lambda: {},
        lambda: False,
        lambda *args: None,
        lambda *args: None,
        0.01,
    )
    assert summary["termination_reason"] == "assignment_wait_timeout"
    assert len(summary["task_outcomes"]) == 1
    assert gym.steps == actor.calls == 1
    assert actor.originals[0].initializations == 1


@pytest.mark.parametrize(
    "failed_write", [None, "shared-world-summary.json", "task-verifier-verdict.json"]
)
@pytest.mark.parametrize("late_dispatch", [False, True])
def test_failed_predecessor_publishes_actual_terminal_world_and_closure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failed_write: str | None, late_dispatch: bool
) -> None:
    """Exercise loop, store and verifier closure without model or physics calls."""
    from habitat_local_eaios.shared_world import _archive_official_metrics
    from habitat_local_eaios.task_verifier import build_task_verifier_source
    from test_task_verifier import _semantic

    actor, gym = Actor(2), Gym({0: 99})
    runtime = Runtime(tmp_path, 2, gym, actor)
    monkeypatch.setattr(runtime, "final_metrics", lambda: {"pddl_success": False})
    semantic = _semantic()
    (tmp_path / "authoritative-semantic-evidence.json").write_text(json.dumps(semantic))
    (tmp_path / "task-verifier-source.json").write_text(
        json.dumps(build_task_verifier_source(semantic))
    )
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps(build_endpoint_registry(node_sources(tmp_path, 2), tmp_path))
    )
    actors = ("one", "other")

    def terminal_failure(feedback: Stage2ExecutionFeedback, agent_name: str) -> dict[str, Any]:
        """Observe an original local failure after the single physical step."""
        del feedback, agent_name
        if late_dispatch:
            peer.submit({"invocation": invocation(1, actors).as_dict()})
        return {"failure_basis": "original-skill-bad-terminate"}

    monkeypatch.setattr(Stage2ExecutionFeedback, "terminal_failure", terminal_failure)

    class World:
        """Keep original runtime and publication boundaries with only vendor APIs substituted."""

        def start(self) -> None:
            """The deterministic runtime already represents the one reset world."""

        def is_ready(self) -> bool:
            """Expose only the fixture's initialized runtime."""
            return True

        def readiness_detail(self) -> str:
            """Disclose that this proves software lifecycle rather than physical readiness."""
            return "deterministic world"

        def supported_operations(self) -> tuple[str, ...]:
            """Expose only the operation used in the real invocation parser."""
            return ("mobility.move@v1",)

        def run_live(self, *args: Any) -> Any:
            """Use the production loop and the child's real official-metric archival path."""
            outcomes, summary = runtime.execute_live(*args)
            _archive_official_metrics(runtime, summary)
            return outcomes, summary

        def shutdown(self) -> None:
            """No external process or simulator exists in this deterministic fixture."""

    producer = LiveWorldCoordinator(World(), registry_path, 0.01, tmp_path)
    write = producer._write_json

    def selected_failure(name: str, value: object) -> None:
        """Fail only the selected evidence writer and retain all other real publications."""
        if name == failed_write:
            raise OSError("deterministic archival fault")
        write(name, value)

    monkeypatch.setattr(producer, "_write_json", selected_failure)
    endpoint = NodeEndpoint("node-a", 0, ExecutionStore(tmp_path / "store.sqlite3"), producer)
    peer = NodeEndpoint("node-b", 1, ExecutionStore(tmp_path / "peer.sqlite3"), producer)
    try:
        response = endpoint.submit({"invocation": invocation(0, actors).as_dict()})
        producer._worker.join(timeout=2)
        assert not producer._worker.is_alive()
        status = producer.closure()
        assert status["phase"] == "closed" and status["finished"] is True
        assert status["evidence_flushed"] is (failed_write is None)
        assert status["execution_error"] is None
        progress = status["session_progress"]
        assert isinstance(progress, dict)
        assert progress["failed_slots"] == (
            [["task-0", "role"], ["task-1", "role"]] if late_dispatch else [["task-0", "role"]]
        )
        assert progress["active_slots"] == []
        assert progress["undispatched_slots"] == ([] if late_dispatch else [["task-1", "role"]])
        records = endpoint.store().all_executions()
        assert len(records) == 1
        assert endpoint.status({"execution_id": response["execution_id"]})["state"] == "FAILED"
        with pytest.raises(IntegrationError, match="consumed"):
            endpoint.accept({"invocation": invocation(1, actors).as_dict()})
        assert gym.steps == actor.calls == 1
        assert actor.originals[1].initializations == 0
        state = json.loads((tmp_path / "live-session-state.json").read_bytes())
        assert len(state["unreported_dispatches"]) == int(late_dispatch)
        if late_dispatch:
            dispatch = state["unreported_dispatches"][0]["execution"]
            assert dispatch["state"] == "FAILED"
            assert dispatch["local_outcome"] is None
            assert peer.accept({"invocation": invocation(1, actors).as_dict()})["state"] == "FAILED"
        if failed_write != "shared-world-summary.json":
            summary = json.loads((tmp_path / "shared-world-summary.json").read_bytes())
            assert summary["official_pddl_success"] is False
            assert summary["termination_reason"] == "local_failure_drained"
            assert summary["identity"]["episode_terminated"] is False
            assert len(summary["serial_task_outcomes"]) == 1
        if failed_write != "task-verifier-verdict.json":
            verdict = json.loads((tmp_path / "task-verifier-verdict.json").read_bytes())
            assert verdict["satisfied"] is False
            assert [task["task_id"] for task in verdict["tasks"]] == ["task-0"]
    finally:
        producer.shutdown()


def test_action_trace_cleanup_fault_does_not_mask_actor_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Final buffered evidence is attempted even if action audit flushing also fails."""
    actor, gym = Actor(2, fail_at=2), Gym({0: 99})
    runtime = Runtime(tmp_path, 2, gym, actor)

    def fail_flush() -> None:
        """Emulate an archival error independent of the original action exception."""
        raise OSError("trace flush sentinel")

    monkeypatch.setattr(runtime, "_flush_action_trace", fail_flush)
    with pytest.raises(RuntimeError, match="original actor sentinel"):
        runtime.execute_live(
            {0: invocation(0, ("one",))},
            lambda: {},
            lambda: False,
            lambda *args: None,
            lambda *args: None,
            0.1,
        )
    assert runtime.test_diagnostics.persisted_steps == [1]
    assert runtime.test_diagnostics.terminals == [(1, "execution_exception:RuntimeError")]


def test_unknown_observation_never_becomes_condition_or_official_false(tmp_path: Path) -> None:
    """Missing sensor cache produces explicit acquisition failure with zero physical calls."""
    runtime = Runtime(tmp_path, 1, Gym({}), Actor(1))
    outcomes, summary = runtime.execute_live(
        {0: invocation(0, ("one",), observation=True)},
        lambda: {},
        lambda: False,
        lambda *args: None,
        lambda *args: None,
        0.1,
    )
    assert outcomes[0].state == "FAILED"
    assert outcomes[0].terminal_basis == "condition-observation-unavailable"
    assert summary["identity"]["simulator_steps"] == 0
    assert runtime._actor is not None and runtime._actor.calls == 0


def test_budget_fails_one_attempt_after_one_joint_step(tmp_path: Path) -> None:
    """An exhausted endpoint contributes wait while its active peer completes."""
    from habitat_local_eaios.stage2_context import Stage2Budget

    actor, gym = Actor(2), Gym({0: 99, 1: 3})
    runtime = Runtime(tmp_path, 2, gym, actor)
    runtime._config.stage2_budget = Stage2Budget(max_selections=2)
    first, second = invocation(0, ("left", "right")), invocation(1, ("left", "right"))
    finished: list[tuple[int, str | None, LocalExecutionOutcome]] = []
    _, summary = runtime.execute_live(
        {0: first},
        lambda: {1: second} if gym.steps == 1 else {},
        lambda: False,
        lambda *args: None,
        lambda agent, call, outcome: finished.append((agent, call.attempt_id, outcome)),
        0.1,
    )
    assert actor.calls == gym.steps == 3
    assert [(i, handle, out.state) for i, handle, out in finished] == [
        (0, first.attempt_id, "FAILED"),
        (1, second.attempt_id, "COMPLETED"),
    ]
    assert finished[0][2].terminal_basis == "stage2_selection_budget_exhausted"
    assert [a.dispatches for a in actor.originals] == [2, 2]
    assert [a.initializations for a in actor.originals] == [1, 1]
    assert summary["termination_reason"] == "all_local_slots_finished"
    failure = json.loads((tmp_path / "live-world-failure.json").read_bytes())
    assert failure["local_failure"]["selections"] == 2
