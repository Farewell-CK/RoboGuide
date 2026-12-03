"""Deployment-owned enforcement of canonical navigation at the EMOS tool boundary.

The original model selects its action; this module never edits it. Explicit
bounded recovery may request a new selection before any rejected tool dispatch.
Only the selected action is admitted to CrabAgent and its local skill mapping.
This profile is deliberately specific to EMOS's implemented navigation tools,
while the binding is generic over canonical invocations and destination IDs.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

from .diagnostics import BufferedJsonlWriter
from .model import (
    CanonicalMobilityInvocation,
    CanonicalObservationAcquisitionInvocation,
    CanonicalRelocationInvocation,
    IntegrationError,
)
from .stage2_feedback import Stage2ExecutionFeedback, Stage2PreparationRejected

_LOG = logging.getLogger(__name__)
_MAX_RECORD_BYTES = 65_536
_MISSING = object()
_NAVIGATION_OPERATIONS = frozenset({"mobility.move@v1", "mobility.navigate@v1"})
_RELOCATION_OPERATIONS = frozenset({"object.relocate@v1"})
_ACQUISITION_OPERATIONS = frozenset({"observation.acquire@v1"})


class Stage2ContractViolation(IntegrationError):
    """Report a rejected local action without misclassifying it as Provider failure."""

    def __init__(self, agent_name: str, action: object, reason: str) -> None:
        """Retain the selected model action and the contract failure reason."""
        self.agent_name = agent_name
        self.action = action
        self.reason = reason
        super().__init__(f"Stage2 local execution contract failed for {agent_name}: {reason}")


@dataclass
class RelocationExecutionState:
    """Track admitted and observed actions for one relocation attempt."""

    phase: str = "before_pick"
    pending_action: str | None = None
    last_completed_action: str | None = None
    allow_holding_reset: bool = False

    def admit(self, action_name: str) -> None:
        """Fence the next semantic transition until its local skill is observed."""
        self.pending_action = action_name
        self.last_completed_action = None

    def complete(self, action_name: str, succeeded: bool) -> None:
        """Apply a phase transition only from definite local skill evidence."""
        if self.pending_action != action_name and not (
            self.allow_holding_reset
            and self.pending_action is None
            and self.last_completed_action == action_name
            and succeeded
        ):
            return
        self.pending_action = None
        self.last_completed_action = action_name
        if not succeeded:
            return
        if action_name == "pick":
            self.phase = "holding"
        elif action_name == "place":
            self.phase = "placed"

    def observe(self, observation: Mapping[str, Any] | None) -> None:
        """Refresh admission from exact grasp evidence without completing a pending skill.

        A failed pick can still leave the actual object held, and a previous
        successful pick does not prove it remains held. Neither observation
        changes the original action receipt or proves placement.
        """
        if (
            observation is None
            or self.pending_action is not None
            or self.phase == "placed"
            or observation.get("status") != "observed"
        ):
            return
        released = observation.get("object_released")
        if isinstance(released, bool):
            self.phase = "before_pick" if released else "holding"


@dataclass(frozen=True)
class Stage2ExecutionContract:
    """Bind one agent's local tool authority to a committed invocation digest."""

    operation: str
    expected_destination: str | None
    invocation_digest: str | None
    expected_object: str | None = None
    expected_source: str | None = None
    attempt_id: str | None = None
    allow_view_scan: bool = False

    @classmethod
    def for_invocation(
        cls,
        invocation: CanonicalMobilityInvocation | CanonicalRelocationInvocation,
        *,
        allow_view_scan: bool = False,
    ) -> Stage2ExecutionContract:
        """Freeze the exact semantic fields required by the operation profile."""
        if invocation.operation in _ACQUISITION_OPERATIONS:
            if not isinstance(invocation, CanonicalObservationAcquisitionInvocation):
                raise IntegrationError("acquisition invocation has an incompatible type")
            return cls(
                invocation.operation,
                invocation.object_ref,
                invocation.request_key(),
                attempt_id=invocation.attempt_id,
                allow_view_scan=allow_view_scan,
            )
        if invocation.operation in _NAVIGATION_OPERATIONS:
            if not isinstance(invocation, CanonicalMobilityInvocation):
                raise IntegrationError("navigation invocation has an incompatible type")
            return cls(invocation.operation, invocation.destination, invocation.request_key())
        if invocation.operation in _RELOCATION_OPERATIONS:
            if not isinstance(invocation, CanonicalRelocationInvocation):
                raise IntegrationError("relocation invocation has an incompatible type")
            return cls(
                invocation.operation,
                invocation.destination,
                invocation.request_key(),
                invocation.object_ref,
                invocation.source,
                invocation.attempt_id,
            )
        raise IntegrationError(f"no Stage2 execution profile for {invocation.operation!r}")

    @classmethod
    def idle(cls) -> Stage2ExecutionContract:
        """Allow only non-physical actions for an agent with no committed work."""
        return cls("unassigned", None, None)

    @property
    def is_relocation(self) -> bool:
        """Return whether this contract admits the object-relocation profile."""
        return self.operation in _RELOCATION_OPERATIONS

    def as_dict(self) -> dict[str, object]:
        """Expose the immutable semantic binding beside each action decision."""
        result: dict[str, object] = {
            "profile": "emos-relocation/v0.1"
            if self.is_relocation
            else "bounded-visual-acquisition/v0.1"
            if self.operation in _ACQUISITION_OPERATIONS
            else "emos-navigation/v0.1",
            "operation": self.operation,
            "expected_destination": self.expected_destination,
            "invocation_digest": self.invocation_digest,
        }
        if self.is_relocation:
            result["expected_object"] = self.expected_object
            result["expected_source"] = self.expected_source
        if self.allow_view_scan:
            result["view_search_profile"] = "bounded-base-yaw-view-search/v0.1"
        return result

    def validate(
        self,
        agent_name: str,
        action: object,
        peer_names: frozenset[str],
        state: RelocationExecutionState | None = None,
    ) -> None:
        """Reject unauthorized or malformed tools before CrabAgent dispatch."""
        if self.is_relocation:
            self._validate_relocation(agent_name, action, peer_names, state)
            return
        self._validate_navigation(agent_name, action, peer_names)

    def advance(self, action: object, state: RelocationExecutionState) -> None:
        """Record admission without claiming that the local skill has completed."""
        if not self.is_relocation or not isinstance(action, dict):
            return
        name = action.get("name")
        if isinstance(name, str):
            state.admit(name)

    def _validate_navigation(
        self, agent_name: str, action: object, peer_names: frozenset[str]
    ) -> None:
        """Validate the existing navigation-only tool profile."""
        name, arguments = self._shape(agent_name, action)
        if name not in {"nav_to_obj", "wait", "send_request"} and not (
            name == "scan_for_object"
            and self.operation == "observation.acquire@v1"
            and self.allow_view_scan
        ):
            self._fail(agent_name, action, "tool is not authorized by this execution profile")
        if name in {"nav_to_obj", "scan_for_object"}:
            if self.expected_destination is None:
                self._fail(agent_name, action, "unassigned agent cannot navigate")
            if set(arguments) != {"target_obj"}:
                self._fail(agent_name, action, f"{name} requires exactly target_obj")
            if arguments["target_obj"] != self.expected_destination:
                self._fail(agent_name, action, "target does not match canonical destination")
        elif name == "wait":
            if arguments:
                self._fail(agent_name, action, "wait accepts no tool arguments")
        else:
            self._validate_send_request(agent_name, action, arguments, peer_names)

    def _validate_relocation(
        self,
        agent_name: str,
        action: object,
        peer_names: frozenset[str],
        state: RelocationExecutionState | None,
    ) -> None:
        """Validate an exact relocation workflow and its current phase."""
        if state is None:
            state = RelocationExecutionState()
        if state.pending_action is not None:
            self._fail(
                agent_name,
                action,
                f"previous relocation action {state.pending_action!r} has no observed completion",
            )
        name, arguments = self._shape(agent_name, action)
        if name not in {
            "nav_to_obj",
            "pick",
            "place",
            "reset_arm",
            "wait",
            "send_request",
        }:
            self._fail(agent_name, action, "tool is not authorized by this relocation profile")
        if name == "wait":
            if arguments:
                self._fail(agent_name, action, "wait accepts no tool arguments")
            return
        if name == "send_request":
            self._validate_send_request(agent_name, action, arguments, peer_names)
            return
        if name == "reset_arm":
            if arguments:
                self._fail(agent_name, action, "reset_arm accepts no tool arguments")
            if state.phase == "holding" and not state.allow_holding_reset:
                self._fail(agent_name, action, "reset_arm is not allowed while holding the object")
            return
        if name == "nav_to_obj":
            if set(arguments) != {"target_obj"}:
                self._fail(agent_name, action, "nav_to_obj requires exactly target_obj")
            if state.phase == "before_pick":
                expected = self.expected_object
            elif state.phase == "holding":
                expected = self.expected_destination
            else:
                self._fail(agent_name, action, "navigation is not allowed after placement")
            if expected is None or arguments["target_obj"] != expected:
                self._fail(agent_name, action, "navigation target does not match relocation phase")
            return
        if name == "pick":
            if state.phase != "before_pick":
                self._fail(agent_name, action, "pick is only allowed before the object is held")
            if set(arguments) != {"target_obj"} or arguments["target_obj"] != self.expected_object:
                self._fail(agent_name, action, "pick target does not match canonical object")
            return
        if state.phase != "holding":
            self._fail(agent_name, action, "place requires the object to be held")
        if set(arguments) != {"target_obj", "target_location"}:
            self._fail(agent_name, action, "place requires exactly target_obj and target_location")
        if (
            arguments["target_obj"] != self.expected_object
            or arguments["target_location"] != self.expected_destination
        ):
            self._fail(agent_name, action, "place object or destination does not match relocation")

    @staticmethod
    def _shape(agent_name: str, action: object) -> tuple[str, dict[str, object]]:
        """Require the raw action envelope before interpreting any tool fields."""
        if not isinstance(action, dict) or set(action) != {"name", "arguments"}:
            Stage2ExecutionContract._fail(
                agent_name, action, "selected action requires exactly name and arguments"
            )
        name, arguments = action["name"], action["arguments"]
        if not isinstance(name, str) or not isinstance(arguments, dict):
            Stage2ExecutionContract._fail(
                agent_name, action, "raw tool name and arguments have invalid types"
            )
        return name, arguments

    @staticmethod
    def _validate_send_request(
        agent_name: str,
        action: object,
        arguments: dict[str, object],
        peer_names: frozenset[str],
    ) -> None:
        """Validate a peer message without allowing arbitrary local tool payloads."""
        if set(arguments) != {"request", "target_agent"}:
            Stage2ExecutionContract._fail(
                agent_name, action, "send_request requires request and target_agent"
            )
        target, request = arguments["target_agent"], arguments["request"]
        if not isinstance(request, str) or not request.strip():
            Stage2ExecutionContract._fail(agent_name, action, "peer request must be non-empty text")
        if not isinstance(target, str) or target not in peer_names or target == agent_name:
            Stage2ExecutionContract._fail(
                agent_name, action, "peer request target is not another active agent"
            )

    @staticmethod
    def _fail(agent_name: str, action: object, reason: str) -> NoReturn:
        """Raise a typed local failure without repairing the candidate action."""
        raise Stage2ContractViolation(agent_name, action, reason)


class Stage2ActionAudit:
    """Stream bounded selected-tool evidence; I/O failure never permits a rejected action."""

    def __init__(
        self,
        directory: Path,
        previous_summary: dict[str, Any] | None = None,
        *,
        execution_feedback: bool = False,
    ) -> None:
        """Initialize append-only accounting for a new segment of one episode."""
        self._directory = directory
        self._previous_summary = previous_summary or {}
        self._sequence = int(self._previous_summary.get("records_seen", 0))
        self._unavailable = 0
        self._closed = False
        self.summary: dict[str, Any] | None = None
        self._stem = "stage2-execution-feedback" if execution_feedback else "stage2-action"
        self._record_schema = f"roboguide.{self._stem}/v0.1"
        filename = f"{self._stem}.jsonl" if execution_feedback else "stage2-actions.jsonl"
        self._writer = BufferedJsonlWriter(directory / filename, batch_records=1)

    def record(self, document: dict[str, Any]) -> None:
        """Freeze evidence before vendor mutation, bounding each record to 64 KiB."""
        self._sequence += 1
        row = dict(document, sequence=self._sequence)
        try:
            encoded = json.dumps(row, allow_nan=False, ensure_ascii=True)
            if len(encoded.encode("utf-8")) > _MAX_RECORD_BYTES:
                raise ValueError("selected action evidence exceeds byte limit")
            frozen = json.loads(encoded)
        except (TypeError, ValueError, OverflowError):
            self._unavailable += 1
            frozen = {
                "sequence": self._sequence,
                "schema_version": self._record_schema,
                "decision": document.get("decision"),
                "evidence_status": "unavailable",
                "reason": "action evidence is not bounded JSON",
            }
        self._writer.append(frozen)

    def note_unavailable_record(self) -> None:
        """Fence completeness after a caller-observed archival fault outside normal accounting."""
        self._unavailable += 1

    def close(self) -> None:
        """Save bounded completeness accounting without masking execution outcomes."""
        if self._closed:
            return
        self._closed = True
        flush_failed = False
        try:
            self._writer.flush()
        except Exception:  # noqa: BLE001 - evidence finalization must be fail-soft
            flush_failed = True
            _LOG.exception("Stage2 action audit flush unavailable")
        try:
            stats = self._writer.stats()
        except Exception:  # noqa: BLE001 - evidence accounting must be fail-soft
            stats = {
                "batch_capacity_records": 1,
                "flushes": 0,
                "pending_records": self._sequence,
                "records_dropped": 0,
                "records_written": 0,
                "write_failures": 1,
                "write_seconds": 0.0,
            }
            flush_failed = True
            _LOG.exception("Stage2 action audit stats unavailable")
        previous = self._previous_summary
        records_unavailable = int(previous.get("records_unavailable", 0)) + self._unavailable
        records_written = int(previous.get("records_written", 0)) + stats["records_written"]
        records_dropped = int(previous.get("records_dropped", 0)) + stats["records_dropped"]
        write_failures = int(previous.get("write_failures", 0)) + stats["write_failures"]
        summary = {
            "schema_version": f"roboguide.{self._stem}-audit/v0.1",
            "records_seen": self._sequence,
            "records_unavailable": records_unavailable,
            "max_record_bytes": _MAX_RECORD_BYTES,
            "complete": (
                not flush_failed
                and records_unavailable == 0
                and write_failures == 0
                and records_written == self._sequence
            ),
            **stats,
            "records_written": records_written,
            "records_dropped": records_dropped,
            "write_failures": write_failures,
        }
        self.summary = summary
        try:
            self._directory.mkdir(parents=True, exist_ok=True)
            (self._directory / f"{self._stem}-audit.json").write_text(
                json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
        except Exception:  # noqa: BLE001 - evidence summary must be fail-soft
            _LOG.exception("Stage2 action audit summary unavailable")


def _raw_history_length(model: Any) -> int | None:
    """Return the vendor history length only when its exchange format is readable."""
    history = getattr(model, "chat_history", None)
    if not isinstance(history, list):
        return None
    return len(history)


def _latest_tool_call_count(model: Any, previous_length: int | None) -> int | None:
    """Verify exactly one new raw Provider exchange and count its tool calls."""
    history = getattr(model, "chat_history", None)
    if (
        previous_length is None
        or not isinstance(history, list)
        or len(history) != previous_length + 1
    ):
        return None
    exchange = history[-1]
    if not isinstance(exchange, list):
        return None
    for message in reversed(exchange):
        if isinstance(message, Mapping):
            role = message.get("role")
            calls = message.get("tool_calls", _MISSING)
        else:
            role = getattr(message, "role", None)
            calls = getattr(message, "tool_calls", _MISSING)
        if role != "assistant" or calls is _MISSING:
            continue
        if not isinstance(calls, Sequence) or isinstance(calls, (str, bytes)):
            return None
        return len(calls)
    return None


def _restore_attribute(instance: Any, name: str, previous: Any) -> None:
    """Restore an instance override or remove it to reveal the original class method."""
    if previous is _MISSING:
        delattr(instance, name)
    else:
        setattr(instance, name, previous)


def _bound_navigation_tools(actions: object, destination: str) -> list[dict[str, Any]]:
    """Narrow only the original navigation argument schema to this execution's target.

    The EMOS model and tool names remain intact. The selected action still passes
    the independent raw-output contract guard before any vendor dispatch.
    """
    if not isinstance(actions, list) or not all(isinstance(action, dict) for action in actions):
        raise IntegrationError("Stage2 model tool declarations are unavailable")
    offered = deepcopy(actions)
    navigation = [action for action in offered if action.get("name") == "nav_to_obj"]
    if len(navigation) != 1:
        raise IntegrationError("Stage2 navigation tool declaration is ambiguous")
    parameters = navigation[0].get("parameters")
    properties = parameters.get("properties") if isinstance(parameters, dict) else None
    target = properties.get("target_obj") if isinstance(properties, dict) else None
    required = parameters.get("required") if isinstance(parameters, dict) else None
    if (
        not isinstance(target, dict)
        or target.get("type") != "string"
        or not isinstance(required, list)
        or "target_obj" not in required
        or (
            "enum" in target
            and (not isinstance(target["enum"], list) or destination not in target["enum"])
        )
    ):
        raise IntegrationError(
            "Stage2 navigation target schema cannot bind the committed destination"
        )
    target["enum"] = [destination]
    return offered


def _bound_observation_tools(
    actions: list[dict[str, Any]], pause_steps: int, *, viewpoint_recovery: bool = False
) -> list[dict[str, Any]]:
    """Expose only authorized observation tools and their actual bounded pause semantics."""
    offered = [
        tool for tool in actions if tool.get("name") in {"nav_to_obj", "wait", "send_request"}
    ]
    if sum(tool.get("name") == "wait" for tool in offered) != 1:
        raise IntegrationError("observation control requires an exact original wait tool")
    for tool in offered:
        if tool.get("name") == "nav_to_obj" and viewpoint_recovery:
            tool["description"] = (
                str(tool.get("description", ""))
                + " After an observed stationary scan, a fresh navigation to this same entity "
                "searches for an alternative local observation point using the loaded map and "
                "original scan-footprint checks and actual camera frustum geometry. "
                "The search is bounded to two selections and "
                "one metre from the current position, within the original acquisition budget. "
                "Missing geometry or a bounded search miss reports local recovery unavailable; "
                "a selected point does not guarantee physical arrival, detection or "
                "preservation of "
                "another Task effect. Final joint conditions still require "
                "independent verification."
            ).strip()
        if tool.get("name") in {"wait", "send_request"}:
            tool["description"] = (
                str(tool.get("description", ""))
                + f" This execution's declared local profile pauses for {pause_steps} "
                "simulator steps, then returns control for the next observed-condition decision. "
                "A pause or message does not establish detection or peer completion."
            ).strip()
    return offered


def _bound_relocation_tools(
    actions: object, object_ref: str, destination: str, *, navigation_target: str | None = None
) -> list[dict[str, Any]]:
    """Bind the original EMOS relocation arguments to exact semantic identities."""
    if not isinstance(actions, list) or not all(isinstance(action, dict) for action in actions):
        raise IntegrationError("Stage2 model tool declarations are unavailable")
    offered = deepcopy(actions)
    by_name: dict[str, list[dict[str, Any]]] = {}
    for action in offered:
        name = action.get("name")
        if isinstance(name, str):
            by_name.setdefault(name, []).append(action)
    required_tools = ("nav_to_obj", "pick", "place")
    if any(len(by_name.get(name, [])) != 1 for name in required_tools):
        raise IntegrationError("Stage2 relocation tool declarations are ambiguous")

    def bind_string_enum(name: str, field: str, value: str) -> None:
        """Restrict one required string argument to the committed semantic identity."""
        action = by_name[name][0]
        parameters = action.get("parameters")
        properties = parameters.get("properties") if isinstance(parameters, dict) else None
        target = properties.get(field) if isinstance(properties, dict) else None
        required = parameters.get("required") if isinstance(parameters, dict) else None
        if (
            not isinstance(target, dict)
            or target.get("type") != "string"
            or not isinstance(required, list)
            or field not in required
            or (
                "enum" in target
                and (not isinstance(target["enum"], list) or value not in target["enum"])
            )
        ):
            raise IntegrationError(f"Stage2 relocation {name} schema cannot bind committed {field}")
        target["enum"] = [value]

    if navigation_target is not None and navigation_target not in {object_ref, destination}:
        raise IntegrationError("Stage2 relocation schema cannot invent a navigation target")
    bind_string_enum("nav_to_obj", "target_obj", navigation_target or object_ref)
    bind_string_enum("pick", "target_obj", object_ref)
    bind_string_enum("place", "target_obj", object_ref)
    bind_string_enum("place", "target_location", destination)
    reset = by_name.get("reset_arm", [])
    if reset:
        if len(reset) != 1:
            raise IntegrationError("Stage2 relocation reset_arm declaration is ambiguous")
        parameters = reset[0].get("parameters")
        if not isinstance(parameters, dict) or parameters.get("type") != "object":
            raise IntegrationError("Stage2 relocation reset_arm schema is invalid")
    return offered


def _bound_peer_request_tools(
    actions: list[dict[str, Any]], peers: frozenset[str]
) -> list[dict[str, Any]]:
    """Offer original peer messaging only to currently model-bearing committed peers."""
    messages = [action for action in actions if action.get("name") == "send_request"]
    if not messages:
        return actions
    if len(messages) != 1:
        raise IntegrationError("Stage2 peer message declaration is ambiguous")
    tool = messages[0]
    parameters = tool.get("parameters")
    properties = parameters.get("properties") if isinstance(parameters, dict) else None
    target = properties.get("target_agent") if isinstance(properties, dict) else None
    required = parameters.get("required") if isinstance(parameters, dict) else None
    if (
        not isinstance(target, dict)
        or target.get("type") != "string"
        or not isinstance(required, list)
        or "target_agent" not in required
        or "request" not in required
    ):
        raise IntegrationError("Stage2 peer message target schema is unavailable")
    declared = target.get("enum")
    if "enum" in target:
        if not isinstance(declared, list) or any(not isinstance(name, str) for name in declared):
            raise IntegrationError("Stage2 peer message target enum is invalid")
        peers = peers.intersection(declared)
    if not peers:
        return [action for action in actions if action is not tool]
    target["enum"] = sorted(peers)
    tool["description"] = (
        str(tool.get("description", ""))
        + " Send text within the peers' committed execution scopes. This is communication; "
        "it does not delegate or reassign a task. A wait exit is not an acknowledgement "
        "or evidence of a peer action."
    ).strip()
    return actions


def _guard_agent(
    agent: Any,
    contract: Stage2ExecutionContract,
    peer_names: frozenset[str],
    record: Callable[[dict[str, Any]], None],
    feedback: Stage2ExecutionFeedback | None,
    relocation_state: RelocationExecutionState | None,
    recovery_attempts: int,
) -> Callable[[], None]:
    """Wrap one agent instance, deferring its model lookup until lazy initialization."""
    original_chat = agent.chat
    previous_chat = vars(agent).get("chat", _MISSING)
    agent_name = agent.name
    remaining_recoveries = recovery_attempts

    def request_reselection(
        error: Stage2ContractViolation | Stage2PreparationRejected, content: str
    ) -> str:
        """Spend the same original attempt budget for one evidenced, unexecuted rejection."""
        nonlocal remaining_recoveries
        if remaining_recoveries == 0:
            raise error
        remaining_recoveries -= 1
        preparation = isinstance(error, Stage2PreparationRejected)
        correction = {
            "schema_version": "roboguide.stage2-contract-recovery/v0.2"
            if preparation
            else "roboguide.stage2-contract-recovery/v0.1",
            "contract": contract.as_dict(),
            "rejected_action": error.action,
            "reason": error.reason,
            "relocation_phase": relocation_state.phase if relocation_state is not None else None,
            "remaining_recoveries": remaining_recoveries,
            "action_executed": False,
        }
        if isinstance(error, Stage2PreparationRejected):
            correction.update(
                failure_domain="local-capability-preparation",
                failure_code="bounded-viewpoint-search-miss",
                invocation_digest=error.invocation_digest,
                tool_call_id=error.tool_call_id,
                search_progress=error.progress,
            )
        try:
            record(dict(correction, decision="reselection_requested", agent_name=agent_name))
        except Exception:
            _LOG.exception("Stage2 recovery evidence unavailable")
        try:
            encoded = json.dumps(correction, sort_keys=True, allow_nan=False)
        except (TypeError, ValueError):
            raise error from None
        if len(encoded.encode()) > 16_384:
            raise error
        return f"{content}\n\nLocal execution contract feedback:\n{encoded}"

    def guarded_chat(observation: str) -> Any:
        """Validate raw model output before CrabAgent transforms or dispatches it."""
        model = getattr(agent, "llm_model", None)
        if model is None or not callable(getattr(model, "chat", None)):
            raise IntegrationError("Stage2 contract requires an initialized model")
        # These vendor options execute tools internally rather than returning an action.
        if getattr(model, "planning_stage", False) or getattr(model, "code_execution", False):
            raise IntegrationError("Stage2 contract does not support internally executing models")
        original_model_chat = model.chat
        previous_model_chat = vars(model).get("chat", _MISSING)

        def one_model_call(content: str, crab_planning: bool = False) -> Any:
            """Keep the original response intact and fence the selected execution tool."""
            phase_observation = None
            if not crab_planning and feedback is not None:
                content = feedback.before_call(agent_name, model, content)
                phase_observation = feedback.relocation_observation(agent_name, "before-model-call")
                if relocation_state is not None:
                    relocation_state.observe(phase_observation)
                if phase_observation is not None:
                    content += "\n\nCurrent relocation admission observation:\n" + json.dumps(
                        phase_observation, allow_nan=False, sort_keys=True
                    )
            history_length = _raw_history_length(model) if not crab_planning else None
            original_actions = getattr(model, "actions", _MISSING)
            bound_actions = not crab_planning and contract.expected_destination is not None
            offered_message_targets: frozenset[str] | None = None
            if bound_actions:
                if contract.is_relocation:
                    if contract.expected_object is None or contract.expected_destination is None:
                        raise IntegrationError("relocation contract is missing semantic bindings")
                    offered_actions = _bound_relocation_tools(
                        original_actions,
                        contract.expected_object,
                        contract.expected_destination,
                        navigation_target=(
                            contract.expected_destination
                            if feedback is not None
                            and feedback.has_bound_relocation_completion
                            and relocation_state is not None
                            and relocation_state.phase == "holding"
                            else None
                        ),
                    )
                else:
                    destination = contract.expected_destination
                    if destination is None:
                        raise IntegrationError("navigation contract is missing destination")
                    offered_actions = _bound_navigation_tools(original_actions, destination)
                    pause = feedback.observation_pause_steps() if feedback is not None else None
                    if pause is not None:
                        assert feedback is not None
                        scan_tool = feedback.observation_scan_tool()
                        if scan_tool is not None and any(
                            tool.get("name") == scan_tool["name"] for tool in offered_actions
                        ):
                            raise IntegrationError(
                                "local observation scan tool conflicts with vendor tools"
                            )
                        offered_actions = _bound_observation_tools(
                            offered_actions,
                            pause,
                            viewpoint_recovery=feedback.supports_viewpoint_recovery,
                        )
                        if scan_tool is not None:
                            offered_actions.append(scan_tool)
                if feedback is not None and (
                    feedback.has_live_peer_contracts
                    or (contract.is_relocation and feedback.has_bound_relocation_completion)
                ):
                    offered_actions = _bound_peer_request_tools(
                        offered_actions, feedback.request_peer_names(agent_name)
                    )
                    offered_message_targets = frozenset(
                        target
                        for tool in offered_actions
                        if tool.get("name") == "send_request"
                        for target in tool["parameters"]["properties"]["target_agent"]["enum"]
                    )
                model.actions = offered_actions
            try:
                with (
                    feedback.request_context(agent_name, model)
                    if feedback is not None and not crab_planning
                    else nullcontext()
                ):
                    result = original_model_chat(content, crab_planning=crab_planning)
            finally:
                if bound_actions:
                    _restore_attribute(model, "actions", original_actions)
            if crab_planning:
                return result
            action = (
                {"name": result[0], "arguments": result[1]}
                if isinstance(result, tuple) and len(result) == 2
                else result
            )
            error = None
            dispatch_observation = None
            provider_tool_call_count = _latest_tool_call_count(model, history_length)
            try:
                if provider_tool_call_count is None:
                    raise Stage2ContractViolation(
                        agent_name, action, "raw Provider tool-call count is unavailable"
                    )
                if provider_tool_call_count != 1:
                    raise Stage2ContractViolation(
                        agent_name,
                        action,
                        "Provider returned exactly one tool call per execution step; "
                        f"observed {provider_tool_call_count}",
                    )
                if not isinstance(result, tuple) or len(result) != 2:
                    raise Stage2ContractViolation(
                        agent_name, action, "execution model must return an action tuple"
                    )
                active_peers = (
                    feedback.request_peer_names(agent_name)
                    if feedback is not None
                    and (
                        feedback.has_live_peer_contracts
                        or (contract.is_relocation and feedback.has_bound_relocation_completion)
                    )
                    else peer_names
                )
                if feedback is not None:
                    dispatch_observation = feedback.relocation_observation(
                        agent_name, "before-tool-dispatch"
                    )
                    if relocation_state is not None:
                        relocation_state.observe(dispatch_observation)
                contract.validate(agent_name, action, active_peers, relocation_state)
                if (
                    offered_message_targets is not None
                    and action["name"] == "send_request"
                    and action["arguments"]["target_agent"] not in offered_message_targets
                ):
                    raise Stage2ContractViolation(
                        agent_name, action, "peer request target is outside the offered tool schema"
                    )
                if feedback is not None:
                    reason = feedback.action_failure(agent_name, action, dispatch_observation)
                    if reason is not None:
                        raise Stage2ContractViolation(agent_name, action, reason)
            except Stage2ContractViolation as violation:
                error = violation
            document = {
                "schema_version": "roboguide.stage2-action/v0.1",
                "agent_name": agent_name,
                "contract": contract.as_dict(),
                "selected_action": action,
                "provider_tool_call_count": provider_tool_call_count,
                "decision": "rejected" if error else "allowed",
                "reason": error.reason if error else None,
                "boundary": "before-crab-agent-dispatch",
            }
            if feedback is not None and feedback.has_bound_relocation_completion:
                document["relocation_guard_profile"] = "observed-object-relocation/v0.4"
                document["relocation_phase_observation"] = {
                    "model_input": phase_observation,
                    "before_dispatch": dispatch_observation,
                    "admission_phase": relocation_state.phase if relocation_state else None,
                }
            if feedback is not None and (
                feedback.has_bound_relocation_completion or feedback.has_live_peer_contracts
            ):
                document["peer_execution_scope"] = feedback.peer_execution_scope(agent_name)
            try:
                record(document)
            except Exception:  # noqa: BLE001 - failed evidence never authorizes a tool
                _LOG.exception("Stage2 selected action evidence unavailable")
            if error is not None:
                raise error
            if feedback is not None:
                feedback.admit(agent_name, model, action)
            if relocation_state is not None:
                contract.advance(action, relocation_state)
            return result

        def guarded_model_chat(content: str, crab_planning: bool = False) -> Any:
            """Ask the same model to reselect only after a proven pre-dispatch violation.

            The nonrenewable budget belongs to this exact bound attempt, not
            one step or one rejection. Provider errors propagate unchanged.
            No rejected action reaches CrabAgent or establishes skill completion;
            current exact grasp may refresh the separate admission phase.
            """
            while True:
                try:
                    return one_model_call(content, crab_planning)
                except Stage2ContractViolation as error:
                    if crab_planning:
                        raise
                    content = request_reselection(error, content)

        model.chat = guarded_model_chat
        try:
            current_observation = observation
            while True:
                try:
                    result = original_chat(current_observation)
                    return (
                        feedback.bind_observation_dispatch(agent_name, result)
                        if feedback is not None
                        else result
                    )
                except Stage2PreparationRejected as error:
                    if (
                        feedback is None
                        or error.agent_name != agent_name
                        or error.invocation_digest != contract.invocation_digest
                        or not feedback.owns_preparation_rejection(error)
                    ):
                        raise
                    current_observation = request_reselection(error, current_observation)
        finally:
            _restore_attribute(model, "chat", previous_model_chat)

    previous_init = vars(agent).get("init_agent", _MISSING)
    init = getattr(agent, "init_agent", None)
    guard_init = callable(init) and feedback is not None and feedback.has_budget(agent_name)
    if guard_init:
        from .stage2_bootstrap import bootstrap_scope

        def guarded_init(*args: Any, **kwargs: Any) -> Any:
            """Meter the original bootstrap without changing its messages or tools."""
            assert callable(init)
            with bootstrap_scope(agent_name, contract.as_dict(), record):
                return init(*args, **kwargs)

        agent.init_agent = guarded_init
    agent.chat = guarded_chat

    def restore() -> None:
        """Remove the execution-scoped instance hook."""
        _restore_attribute(agent, "chat", previous_chat)
        if guard_init:
            _restore_attribute(agent, "init_agent", previous_init)

    return restore


def install_stage2_contract_guard(
    agents: Sequence[Any],
    contracts: Mapping[str, Stage2ExecutionContract],
    record: Callable[[dict[str, Any]], None],
    *,
    feedback: Stage2ExecutionFeedback | None = None,
    relocation_states: Mapping[str, RelocationExecutionState] | None = None,
    recovery_attempts: int = 0,
) -> Callable[[], None]:
    """Bind all active agent instances without changing any vendor class or Prompt.

    EMOS calls these agents synchronously within ``actor.act``. Their models
    initialize lazily; instance hooks intercept only execution calls, after that
    initialization. Installation rejects missing or duplicate agent identities
    before applying any hooks. Restoration occurs on every policy-loop exit.
    """
    names = [getattr(agent, "name", None) for agent in agents]
    if type(recovery_attempts) is not int or not 0 <= recovery_attempts <= 3:
        raise IntegrationError("Stage2 contract recovery attempts must be an integer in 0..3")
    if (
        not all(isinstance(name, str) for name in names)
        or len(set(names)) != len(names)
        or set(names) != set(contracts)
        or any(not callable(getattr(agent, "chat", None)) for agent in agents)
    ):
        raise IntegrationError("active EMOS agents must match execution contracts exactly")
    callbacks: list[Callable[[], None]] = []
    peer_names = frozenset(contracts)
    states = dict(relocation_states or {})
    try:
        for agent in agents:
            contract = contracts[agent.name]
            if contract.allow_view_scan and (
                feedback is None or feedback.observation_scan_tool() is None
            ):
                raise IntegrationError("view scan contract has no loaded local implementation")
            state = states.get(agent.name) if contract.is_relocation else None
            if contract.is_relocation and state is None:
                state = RelocationExecutionState()
            callbacks.append(
                _guard_agent(
                    agent, contract, peer_names, record, feedback, state, recovery_attempts
                )
            )
    except BaseException:
        for callback in reversed(callbacks):
            callback()
        raise

    def restore() -> None:
        """Restore all hooks once; repeated cleanup calls are harmless."""
        for callback in reversed(callbacks):
            callback()
        callbacks.clear()

    return restore
