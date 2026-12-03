"""Bound real-shaped model requests while keeping raw evidence and task authority intact."""

from __future__ import annotations

import json
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_ROOT = Path(__file__).parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from habitat_local_eaios.model import IntegrationError  # noqa: E402
from habitat_local_eaios.stage2_context import (  # noqa: E402
    MAX_CONTEXT_BYTES,
    MAX_RECENT_EXCHANGES,
    _message_bytes,
    bounded_messages,
    model_request_scope,
)


def test_sdk_explicit_null_fields_are_inside_the_message_byte_bound() -> None:
    """Original SDK serialization may include null fields; they cannot disappear from accounting."""

    class Message:
        """Represent an SDK assistant message with explicit null content and metadata."""

        def model_dump(self, *, mode: str, exclude_none: bool = False) -> dict[str, Any]:
            """Preserve the original SDK's explicit-null serialization behavior."""
            assert mode == "json"
            value = {"role": "assistant", "content": None, "refusal": None}
            return (
                {key: item for key, item in value.items() if item is not None}
                if exclude_none
                else value
            )

    message = Message()
    assert _message_bytes(message) >= len(json.dumps(message.model_dump(mode="json")).encode())


class Client:
    """Count SDK requests independently from original vendor history assembly."""

    def __init__(self) -> None:
        """Record exact supplied arguments without networking or response rewriting."""
        self.requests: list[dict[str, Any]] = []
        self.error: Exception | None = None

    def create(self, **kwargs: Any) -> str:
        """Keep a unique sentinel response and the original infrastructure error."""
        self.requests.append(kwargs)
        if self.error is not None:
            raise self.error
        return "original-provider-response"


def model(exchanges: int = 300) -> Any:
    """Keep the initial generated local plan, complete tools and one pending user input."""
    history: list[list[dict[str, Any]]] = [
        [
            {"role": "user", "content": "Plan the bound observation task."},
            {"role": "assistant", "content": "Search for the assigned parcel."},
        ]
    ]
    for index in range(exchanges):
        identity = f"call-{index}"
        history.append(
            [
                {"role": "user", "content": "Current observed sample: false."},
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": identity,
                            "type": "function",
                            "function": {"name": "wait", "arguments": "{}"},
                        }
                    ],
                },
                {
                    "role": "tool",
                    "tool_call_id": identity,
                    "name": "wait",
                    "content": json.dumps({"condition_holds": False, "step": index}),
                },
            ]
        )
    history.append([{"role": "user", "content": "Latest real sample and remaining budget."}])
    return SimpleNamespace(
        system_message={"role": "system", "content": "Observe parcel A; preserve both goals."},
        chat_history=history,
        window_size=None,
        client=SimpleNamespace(chat=SimpleNamespace(completions=Client())),
    )


def messages(value: Any) -> list[Any]:
    """Mirror the original client's exact full-history request assembly."""
    return [
        value.system_message,
        *(message for exchange in value.chat_history for message in exchange),
    ]


def test_bounded_complete_tail_preserves_full_evidence() -> None:
    """Hundreds of exchanges cannot evict the task or split a raw tool/receipt pair."""
    value = model()
    original = deepcopy(value.chat_history)
    selected, evidence = bounded_messages(value, messages(value))
    assert selected[0] is value.system_message
    assert selected[1:3] == value.chat_history[0]
    assert selected[-1] is value.chat_history[-1][0]
    assert len(selected) == 1 + 2 + 3 * MAX_RECENT_EXCHANGES + 1
    assert evidence["omitted_complete_exchanges"] == 300 - MAX_RECENT_EXCHANGES
    assert evidence["serialized_message_bytes_upper_bound"] <= MAX_CONTEXT_BYTES
    assert value.chat_history == original and len(value.chat_history) == 302
    calls = {call["id"] for message in selected for call in message.get("tool_calls", [])}
    assert calls == {
        message["tool_call_id"] for message in selected if message.get("role") == "tool"
    }


def test_request_parameters_response_and_raw_history_are_unchanged() -> None:
    """Only Provider-visible context changes; tools, model and original parsing stay original."""
    value = model()
    completions = value.client.chat.completions
    records: list[dict[str, Any]] = []
    before = deepcopy(value.chat_history)
    tools = [{"type": "function", "function": {"name": "wait"}}]
    original_create = completions.create
    with model_request_scope(value, records.append):
        result = completions.create(
            messages=messages(value), model="test-model", tools=tools, tool_choice="required"
        )
    assert result == "original-provider-response"
    assert completions.create == original_create
    assert completions.requests[0]["model"] == "test-model"
    assert completions.requests[0]["tools"] is tools
    assert completions.requests[0]["tool_choice"] == "required"
    assert value.chat_history == before
    assert records[0]["event"] == "model-working-context"


@pytest.mark.parametrize("location", ["system", "initial", "current"])
def test_mandatory_input_is_never_silently_truncated(location: str) -> None:
    """Oversized goals or observations refuse before a request rather than lose semantics."""
    value = model(1)
    target = (
        value.system_message
        if location == "system"
        else value.chat_history[0][0]
        if location == "initial"
        else value.chat_history[-1][0]
    )
    target["content"] = "x" * MAX_CONTEXT_BYTES
    with (
        model_request_scope(value, lambda _: None),
        pytest.raises(IntegrationError, match="budget"),
    ):
        value.client.chat.completions.create(messages=messages(value), model="test-model")
    assert value.client.chat.completions.requests == []


def test_byte_budget_keeps_only_a_contiguous_tail() -> None:
    """Large older exchanges cannot displace the newest complete context or exceed bytes."""
    value = model(10)
    for exchange in value.chat_history[1:-1]:
        exchange[0]["content"] = "x" * 40_000
    selected, evidence = bounded_messages(value, messages(value))
    assert 0 < evidence["retained_recent_exchanges"] < MAX_RECENT_EXCHANGES
    assert evidence["serialized_message_bytes_upper_bound"] <= MAX_CONTEXT_BYTES
    ids = [message["tool_call_id"] for message in selected if message.get("role") == "tool"]
    assert ids[-1] == "call-9" and ids[0] == f"call-{10 - len(ids)}"


@pytest.mark.parametrize("change", ["orphan", "missing", "duplicate"])
def test_incomplete_tool_exchanges_refuse(change: str) -> None:
    """An invalid historical tool chain cannot become a superficially valid request."""
    value = model(1)
    if change == "orphan":
        value.chat_history[1][-1]["tool_call_id"] = "another-call"
    elif change == "missing":
        value.chat_history[1].pop()
    else:
        value.chat_history[1].append(deepcopy(value.chat_history[1][-1]))
    with pytest.raises(IntegrationError, match="tool"):
        bounded_messages(value, messages(value))


def test_detached_or_already_windowed_request_refuses() -> None:
    """The boundary cannot bless an altered request as the exact original model input."""
    value = model(1)
    with pytest.raises(IntegrationError):
        bounded_messages(value, deepcopy(messages(value)))
    value.window_size = 2
    with pytest.raises(IntegrationError, match="original request"):
        bounded_messages(value, messages(value))


def test_original_provider_error_and_cleanup_are_retained() -> None:
    """No retry, extra call or leaked SDK override follows an infrastructure exception."""
    value = model(1)
    client = value.client.chat.completions
    error = TimeoutError("original provider timeout")
    client.error = error
    original = client.create
    with pytest.raises(TimeoutError) as raised, model_request_scope(value, lambda _: None):
        client.create(messages=messages(value), model="test-model")
    assert raised.value is error and len(client.requests) == 1
    assert client.create == original


def test_one_scope_cannot_add_another_model_call() -> None:
    """Unexpected repeated SDK invocation refuses before a second request reaches the client."""
    value = model(1)
    with model_request_scope(value, lambda _: None):
        value.client.chat.completions.create(messages=messages(value))
        with pytest.raises(IntegrationError):
            value.client.chat.completions.create(messages=messages(value))
    assert len(value.client.chat.completions.requests) == 1


def test_recording_failure_is_not_a_provider_retry() -> None:
    """A failed evidence sink cannot change the original request's result or multiplicity."""
    value = model(1)

    def unavailable(_: dict[str, Any]) -> None:
        """Represent an unavailable evidence volume."""
        raise OSError("evidence unavailable")

    with model_request_scope(value, unavailable):
        assert value.client.chat.completions.create(messages=messages(value)) == (
            "original-provider-response"
        )
    assert len(value.client.chat.completions.requests) == 1


def test_production_guard_binds_the_original_response_after_context_selection() -> None:
    """Context selection must not break raw response/receipt ownership in the real Guard path."""
    from habitat_local_eaios.stage2_contract import install_stage2_contract_guard
    from habitat_local_eaios.stage2_feedback import Stage2ExecutionFeedback
    from test_stage2_feedback import VendorAgent, _contract

    value = model(300)
    value.chat_history.pop()
    value.planning_stage, value.code_execution = False, False
    agent = VendorAgent()
    value.actions = agent.llm_model.actions

    def chat(content: str, crab_planning: bool = False) -> Any:
        """Use the original request assembly and raw tool ledger over a zero-network SDK."""
        assert not crab_planning
        value.chat_history.append([{"role": "user", "content": content}])
        response = value.client.chat.completions.create(
            messages=messages(value), model="test-model", tools=value.actions
        )
        assert response == "original-provider-response"
        value.chat_history[-1].extend(
            [
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": "fresh-call",
                            "function": {
                                "name": "nav_to_obj",
                                "arguments": '{"target_obj":"entrance:north"}',
                            },
                        }
                    ],
                },
                {
                    "role": "tool",
                    "tool_call_id": "fresh-call",
                    "name": "nav_to_obj",
                    "content": "Success",
                },
            ]
        )
        return "nav_to_obj", {"target_obj": "entrance:north"}

    value.chat = chat
    agent.llm_model = value
    contract = _contract()
    rows: list[dict[str, Any]] = []
    feedback = Stage2ExecutionFeedback(
        {agent.name: contract}, rows.append, bounded_model_context=True
    )
    restore = install_stage2_contract_guard(
        [agent], {agent.name: contract}, rows.append, feedback=feedback
    )
    try:
        result = agent.chat("latest actual observation")
        assert result["arguments"]["target_obj"] == "entrance:north"
        assert len(value.chat_history) == 302
        assert len(value.client.chat.completions.requests) == 1
        contexts = [row for row in rows if row.get("event") == "model-working-context"]
        assert contexts[0]["retained_recent_exchanges"] == MAX_RECENT_EXCHANGES
        assert contexts[0]["contract"] == contract.as_dict()
        receipt = json.loads(value.chat_history[-1][-1]["content"])
        assert receipt["tool_call_id"] == "fresh-call"
        assert receipt["local_skill_completed"] is None
    finally:
        restore()
        feedback.close()


@pytest.mark.parametrize("exchanges", [0, 1, 363])
def test_default_budget_at_sdk_boundary(exchanges: int) -> None:
    """Exercise the new default with a short request and the historical peak message shape."""
    from habitat_local_eaios.crabagent_backend import CrabAgentBackendConfig
    from habitat_local_eaios.stage2_feedback import Stage2ExecutionFeedback
    from test_stage2_feedback import _contract

    config = CrabAgentBackendConfig(Path("unused"), "59", 0, 10, 0)
    assert config.stage2_budget is not None
    feedback = Stage2ExecutionFeedback(
        {"agent_0": _contract()}, lambda row: None, stage2_budget=config.stage2_budget
    )
    value = model(exchanges)
    original = messages(value)
    with feedback.request_context("agent_0", value):
        value.client.chat.completions.create(messages=original, tools=["unchanged"])
    sent = value.client.chat.completions.requests[0]["messages"]
    if exchanges < 2:
        assert sent == original
    else:
        assert len(sent) == 28 and len(original) == 1093
    assert sent[:3] == original[:3] and sent[-1] == original[-1]
    assert messages(value) == original


def test_stalled_observations_stop_before_provider_or_dispatch() -> None:
    """Changing call IDs, tools and simulator clocks cannot renew the same negative reading."""
    from habitat_local_eaios.stage2_context import Stage2Budget, Stage2BudgetExceeded
    from habitat_local_eaios.stage2_contract import (
        Stage2ExecutionContract,
        install_stage2_contract_guard,
    )
    from habitat_local_eaios.stage2_feedback import Stage2ExecutionFeedback
    from test_live_world import Agent
    from test_observation_control import _control, _sample
    from test_shared_world import ContractModel

    control = _control()
    contract = Stage2ExecutionContract.for_invocation(control.invocation)
    model = ContractModel("marker:north", None)
    model.actions.append({"name": "wait", "parameters": {"type": "object", "properties": {}}})
    agent = Agent("agent_0")
    agent.llm_model = model
    records: list[dict[str, Any]] = []
    feedback = Stage2ExecutionFeedback(
        {agent.name: contract},
        records.append,
        observation_control=control,
        stage2_budget=Stage2Budget(max_stalled_actions=2),
    )
    restore = install_stage2_contract_guard(
        [agent], {agent.name: contract}, records.append, feedback=feedback, recovery_attempts=3
    )
    try:
        for step, action in [(10, "nav_to_obj"), (11, "wait")]:
            control.update(_sample(control, step, False))
            model.selected_tool = action
            agent.chat("Current observation")
            feedback.physical_step()
        control.update(_sample(control, 12, False))
        with pytest.raises(Stage2BudgetExceeded, match="stage2_no_progress"):
            agent.chat("Current observation")
        assert len(model.client.chat.completions.requests) == agent.dispatches == 2
        assert records[-1]["reason"] == "stage2_no_progress"
        assert records[-1]["contract"] == contract.as_dict()
        assert records[-1]["stalled_actions"] == 2
    finally:
        restore()
        feedback.close()


def test_reinitialization_refuses_long_assignment_seed() -> None:
    """An original zero-action reinitialization cannot bootstrap from a growing aliased history."""
    from habitat_local_eaios.stage2_context import Stage2BudgetExceeded, check_bootstrap_history

    value = model(2)
    check_bootstrap_history("agent_0", value.chat_history)
    with pytest.raises(Stage2BudgetExceeded, match="stage2_bootstrap_history_exhausted"):
        check_bootstrap_history("agent_0", model(15).chat_history)
    value.chat_history[0][0]["content"] = "x" * MAX_CONTEXT_BYTES
    with pytest.raises(Stage2BudgetExceeded, match="stage2_bootstrap_history_exhausted"):
        check_bootstrap_history("agent_0", value.chat_history)


def test_stall_counter_requires_distinct_consecutive_outcomes() -> None:
    """A retry shares the last action receipt and new evidence breaks the failure streak."""
    from habitat_local_eaios.stage2_context import Stage2AttemptBudget, Stage2Budget

    budget = Stage2AttemptBudget(Stage2Budget(max_stalled_actions=2))
    failed = ("failed-action", {"name": "pick"}, "skill-budget-exhausted")
    assert budget.before_selection(1, failed) is None
    assert budget.before_selection(1, failed) is None
    assert budget.stalled_actions == 1
    assert budget.before_selection(2, None) is None
    assert budget.before_selection(3, failed) is None
    assert budget.before_selection(4, failed) == "stage2_no_progress"
    assert budget.selections == 4


def test_formal_runner_keeps_original_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check the actual launcher pin and the arguments consumed by both Stage2 backends."""
    from habitat_local_eaios.__main__ import _arguments, _stage2_budget
    from habitat_local_eaios.stage2_context import Stage2Budget

    runner = _ROOT.parents[1] / "scenarios/e1-shared-world-episode-51/run-b1-roboguide.sh"
    assert "--backend shared-emos-stage2 \\\n        --formal-b1-stage2" in runner.read_text()
    argv = [
        "bridge",
        "--state-db",
        str(tmp_path / "db"),
        "--habitat-config",
        "cfg",
        "--episode-id",
        "1",
    ]
    monkeypatch.setattr(sys, "argv", argv)
    assert _stage2_budget(_arguments()) == Stage2Budget()
    monkeypatch.setattr(sys, "argv", [*argv, "--formal-b1-stage2"])
    assert _stage2_budget(_arguments()) is None
    monkeypatch.setattr(sys, "argv", [*argv, "--stage2-max-selections", "7"])
    assert _stage2_budget(_arguments()) == Stage2Budget(max_selections=7)
    monkeypatch.setattr(sys, "argv", [*sys.argv, "--formal-b1-stage2"])
    with pytest.raises(SystemExit, match="frozen"):
        _stage2_budget(_arguments())
    with pytest.raises(IntegrationError):
        Stage2Budget(max_stalled_actions=0)
