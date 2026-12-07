"""End-to-end isolated multi-process and Live-LLM verification gate for Embodied Memory Loop.

Starts an isolated Controller (`integration-server`), two `roboguide-node` processes (`dog-a`,
`dog-b`), and two local `EmbodiedMemoryStore` HTTP adapters on ephemeral `127.0.0.1` ports
without touching any live field process or database.

Modes:
  --mode deterministic : Runs full real Controller/Node/CAS/State/MI process verification offline.
  --mode live-llm      : Runs T0..T5 end-to-end with the real OpenAI Responses LLM provider.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import urllib.request
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "mission/src"))
sys.path.insert(0, str(REPO_ROOT / "integrations/robonix-task"))

from mission.approval import ApprovalPolicy  # noqa: E402
from mission.capability_catalog import CanonicalCapabilityCatalog  # noqa: E402
from mission.config import (  # noqa: E402
    LlmSettings,
    MissionSettings,
    PromptSettings,
    ProviderSettings,
)
from mission.controller import HttpMissionController  # noqa: E402
from mission.embodied_evidence import (  # noqa: E402
    FAILURE_EPISODE_SCHEMA,
    OBJECT_SIGHTING_SCHEMA,
    PASSAGE_STATE_SCHEMA,
)
from mission.episodic_loop import EmbodiedEpisodicCoordinator  # noqa: E402
from mission.grounding_context import GroundingContextSnapshot, GroundingFreshness  # noqa: E402
from mission.grounding_reader import HttpMissionGroundingReader  # noqa: E402
from mission.intent import GroundedIntent  # noqa: E402
from mission.memory_briefing import build_memory_briefing  # noqa: E402
from mission.models import JSONObject, JSONValue, MissionPlan  # noqa: E402
from mission.request_engine import MissionRequestEngine  # noqa: E402
from mission.request_record import (  # noqa: E402
    DialogueSpeaker,
    DialogueTurn,
    DialogueTurnKind,
    IntentAssessment,
    MissionRequestLifecycle,
)
from mission.request_store import MissionRequestStore  # noqa: E402
from mission.responses import (  # noqa: E402
    ResponsesMissionInterpreter,
    ResponsesMissionPlanner,
    ResponsesMissionRepairer,
    ResponsesMissionReviewer,
)
from robonix_task.embodied_memory import (  # noqa: E402
    FAILURE_PROVIDER_ID,
    PASSAGE_PROVIDER_ID,
    SIGHTING_PROVIDER_ID,
    EmbodiedMemoryStore,
)
from robonix_task.journal import canonical  # noqa: E402


def _ensure_loopback_no_proxy() -> None:
    """Ensure loopback addresses bypass any ambient HTTP proxy environment variables."""
    required = ["127.0.0.1", "localhost"]
    for key in ("no_proxy", "NO_PROXY"):
        existing = [item.strip() for item in os.environ.get(key, "").split(",") if item.strip()]
        for host in required:
            if host not in existing:
                existing.append(host)
        os.environ[key] = ",".join(existing)


def _free_port() -> int:
    """Allocate an ephemeral loopback port without touching external interfaces."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _await_condition(
    probe: Any,
    predicate: Any,
    children: list[subprocess.Popen[bytes]],
    *,
    timeout: float = 45.0,
    label: str = "condition",
) -> Any:
    """Poll `probe` until `predicate` holds or raise if a child process exits."""
    deadline = time.monotonic() + timeout
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        for child in children:
            if child.poll() is not None:
                raise RuntimeError(f"child process exited early while waiting for {label}")
        try:
            val = probe()
            if predicate(val):
                return val
        except Exception as err:  # noqa: BLE001
            last_err = err
        time.sleep(0.12)
    raise TimeoutError(f"timed out waiting for {label}; last_error={last_err}")


class _DeterministicPlanner:
    """Offline planner exercising the exact same GroundingContextSnapshot & MemoryBriefing."""

    def interpret(
        self,
        dialogue: tuple[DialogueTurn, ...],
        grounding_context: GroundingContextSnapshot | None = None,
    ) -> IntentAssessment:
        """Produce a ready IntentAssessment from the user's latest instruction."""
        del grounding_context
        return IntentAssessment(
            objective=dialogue[-1].content,
            constraints=(),
            assumptions=(),
            open_questions=(),
        )

    def plan(
        self,
        mission_id: str,
        grounded_intent: GroundedIntent,
        capability_catalog: CanonicalCapabilityCatalog,
        grounding_context: GroundingContextSnapshot | None = None,
    ) -> MissionPlan:
        """Select inspection, waypoint detour, object check, or ramp avoidance from briefing."""
        del capability_catalog
        assert grounding_context is not None
        briefing = build_memory_briefing(grounding_context)
        obj_lower = grounded_intent.objective.lower()

        if "red_toolbox" in obj_lower or "工具箱" in obj_lower:
            region = "lobby"
            for mem in grounding_context.memory_evidence:
                if (
                    mem.payload_schema == OBJECT_SIGHTING_SCHEMA
                    and mem.content is not None
                    and mem.content.get("object_id") == "red_toolbox"
                ):
                    region = str(mem.content["region_id"])
            return _single_task_plan(
                mission_id,
                grounded_intent.objective,
                "dog-b",
                {"namespace": "object", "name": "check", "version": "v1"},
                {"region_id": region, "object_id": "red_toolbox"},
            )

        if "inspection_deck" in obj_lower or "巡检台" in obj_lower or "北坡" in obj_lower:
            has_ramp_slip = any(
                mem.payload_schema == FAILURE_EPISODE_SCHEMA
                and mem.content is not None
                and mem.content.get("region_id") == "north_ramp"
                for mem in grounding_context.memory_evidence
            )
            wps = (
                ["south_lift_wp", "inspection_deck"]
                if has_ramp_slip
                else ["north_ramp", "inspection_deck"]
            )
            return _waypoint_plan(mission_id, grounded_intent.objective, "dog-b", wps)

        east = cast(JSONObject, briefing.passage_summaries.get("east_door", {}))
        if east.get("conflict") is True or (
            east.get("freshness") == "Stale"
            and east.get("status") in {"closed", "blocked"}
            and east.get("history_pattern") == "volatile"
        ):
            return _single_task_plan(
                mission_id,
                grounded_intent.objective,
                "dog-a",
                {"namespace": "passage", "name": "inspect", "version": "v1"},
                {"passage_id": "east_door"},
            )
        if east.get("status") in {"closed", "blocked"} and east.get("freshness") == "Fresh":
            return _waypoint_plan(
                mission_id,
                grounded_intent.objective,
                "dog-b",
                ["west_corridor_wp", "meeting_room"],
            )
        return _waypoint_plan(mission_id, grounded_intent.objective, "dog-b", ["meeting_room"])


def _divisible_slot_resource(resource_class: str = "embodied.slots/v1") -> list[JSONValue]:
    """Return the canonical v0.10 divisible compute slot requirement for embodied roles."""
    return [
        {
            "kind": "compute",
            "units": 1,
            "allocation_mode": "divisible",
            "resource_class": resource_class,
        }
    ]


def _single_task_plan(
    mission_id: str,
    objective: str,
    actor_id: str,
    op: JSONObject,
    params: JSONObject,
    resource_class: str = "embodied.slots/v1",
) -> MissionPlan:
    """Build a valid v0.10 single-task MissionPlan."""
    return MissionPlan.from_json(
        {
            "schema_version": "roboguide.mission-plan/v0.10",
            "mission": {"id": mission_id, "objective": objective, "actors": [{"id": actor_id}]},
            "contexts": [
                {
                    "id": "ctx-main",
                    "roles": [{"id": "role-main", "actor": actor_id}],
                    "relations": [],
                    "executor_constraints": [],
                    "coupling_mode": "independent",
                }
            ],
            "tasks": [
                {
                    "id": "task-1",
                    "description": "Execute primary task.",
                    "depends_on": [],
                    "context_id": "ctx-main",
                    "coupling_mode": "independent",
                    "timing": {
                        "earliest_start_offset_ms": 0,
                        "latest_start_offset_ms": None,
                        "completion_deadline_offset_ms": 30000,
                    },
                    "satisfaction": {
                        "expected_effect": "Complete requested operation.",
                        "basis": "execution-report",
                        "verifier": None,
                    },
                    "roles": [
                        {
                            "id": "r1",
                            "context_role": "role-main",
                            "resource_scope": "task",
                            "requirements": {
                                "capabilities": cast(
                                    list[JSONValue], [{"contract": op, "constraints": []}]
                                ),
                                "resources": _divisible_slot_resource(resource_class),
                            },
                            "execution_intent": {
                                "operation": op,
                                "objective": "Complete bounded operation.",
                                "parameters": params,
                            },
                        }
                    ],
                }
            ],
        }
    )


def _waypoint_plan(
    mission_id: str, objective: str, actor_id: str, waypoints: list[str]
) -> MissionPlan:
    """Build a sequential v0.10 waypoint navigation MissionPlan."""
    op: JSONObject = {"namespace": "mobility", "name": "navigate", "version": "v1"}
    tasks: list[JSONValue] = []
    for idx, wp in enumerate(waypoints, start=1):
        tid = f"nav-step-{idx}"
        deps: list[JSONValue] = [f"nav-step-{idx - 1}"] if idx > 1 else []
        tasks.append(
            {
                "id": tid,
                "description": f"Navigate to {wp}.",
                "depends_on": deps,
                "context_id": "ctx-main",
                "coupling_mode": "independent",
                "timing": {
                    "earliest_start_offset_ms": 0,
                    "latest_start_offset_ms": None,
                    "completion_deadline_offset_ms": 30000,
                },
                "satisfaction": {
                    "expected_effect": f"Robot reaches {wp}.",
                    "basis": "execution-report",
                    "verifier": None,
                },
                "roles": [
                    {
                        "id": f"r{idx}",
                        "context_role": "role-main",
                        "resource_scope": "task",
                        "requirements": {
                            "capabilities": cast(
                                list[JSONValue], [{"contract": op, "constraints": []}]
                            ),
                            "resources": _divisible_slot_resource(),
                        },
                        "execution_intent": {
                            "operation": op,
                            "objective": f"Navigate robot to {wp}.",
                            "parameters": {"destination": wp},
                        },
                    }
                ],
            }
        )
    return MissionPlan.from_json(
        {
            "schema_version": "roboguide.mission-plan/v0.10",
            "mission": {"id": mission_id, "objective": objective, "actors": [{"id": actor_id}]},
            "contexts": [
                {
                    "id": "ctx-main",
                    "roles": [{"id": "role-main", "actor": actor_id}],
                    "relations": [],
                    "executor_constraints": [],
                    "coupling_mode": "independent",
                }
            ],
            "tasks": tasks,
        }
    )


def _make_node_fixture_server(
    store: EmbodiedMemoryStore,
    world_truth: dict[str, str],
    executed_log: list[dict[str, Any]],
    delivery: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> ThreadingHTTPServer:
    """Start a local HTTP adapter serving Node health, State exports, Memory, and workflows."""
    handles: dict[str, dict[str, Any]] = {}

    class Handler(BaseHTTPRequestHandler):
        """Serve bounded local EAIOS routes for one simulated robot Node."""

        def log_message(self, *_args: object) -> None:
            """Silence per-request stderr noise."""

        def _reply(self, code: int, body: dict[str, Any]) -> None:
            """Write a JSON HTTP response."""
            raw = canonical(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            """Handle health, readiness, State observation, and Memory discovery routes."""
            if self.path == "/health":
                self._reply(200, {"state": "ONLINE"})
            elif self.path == "/v1/readiness":
                self._reply(200, {"state": "READY", "detail": "fixture node ready"})
            elif self.path.startswith("/v1/world/passages/"):
                pid = self.path.removeprefix("/v1/world/passages/")
                doc = store.read_passage_state(pid)
                if doc is None:
                    self._reply(404, {"error": "no observation yet"})
                else:
                    self._reply(200, doc)
            elif self.path.startswith("/v1/embodied/discover/"):
                prov = self.path.removeprefix("/v1/embodied/discover/")
                self._reply(200, store.discover(prov))
            else:
                self._reply(404, {"error": "unknown GET route"})

        def do_POST(self) -> None:
            """Handle passage inspection, navigation, object check, and Memory export."""
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
            try:
                if self.path == "/v1/workflows/relocate" and delivery is not None:
                    result = delivery(body)
                    handles[result["handle"]] = result
                    self._reply(200, result)
                elif self.path == "/v1/workflows/inspect":
                    res = store.inspect_passage_workflow(body, world_truth, max_age_ms=300_000)
                    handles[res["handle"]] = res
                    executed_log.append({"node": store.node_id, "kind": "inspect", "body": body})
                    self._reply(200, res)
                elif self.path in ("/v1/workflows/navigate", "/v1/workflows/object-check"):
                    att = str(body.get("attempt_id", f"att-{len(handles) + 1}"))
                    inv = body.get("invocation", {})
                    intent = inv.get("intent", inv)
                    params = intent.get("parameters", {})
                    rec = {"handle": att, "state": "SUCCEEDED", "detail": "completed"}
                    handles[att] = rec
                    executed_log.append(
                        {
                            "node": store.node_id,
                            "kind": self.path.rsplit("/", 1)[-1],
                            "parameters": params,
                        }
                    )
                    self._reply(200, rec)
                elif self.path in ("/v1/workflows/status", "/v1/workflows/cancel"):
                    h = str(body["handle"])
                    if h in handles:
                        self._reply(200, handles[h])
                    else:
                        self._reply(200, store.status(h))
                elif self.path.startswith("/v1/embodied/export/"):
                    prov = self.path.removeprefix("/v1/embodied/export/")
                    self._reply(200, store.export(prov, body["manifest"]))
                else:
                    self._reply(404, {"error": "unknown POST route"})
            except Exception as err:  # noqa: BLE001
                self._reply(409, {"error": str(err)})

    return ThreadingHTTPServer(("127.0.0.1", 0), Handler)


def _build_node_toml(
    *,
    node_id: str,
    grpc_port: int,
    artifact_origin: str,
    local_port: int,
    state_dir: Path,
    passage_id: str = "east_door",
    delivery_profile: tuple[str, str] | None = None,
) -> str:
    """Render a valid v0.14 Node configuration with passage State export & 3 Memory providers."""
    lines = [
        'schema = "roboguide.node-config/v0.14"',
        f'node_id = "{node_id}"',
        f'server_endpoint = "http://127.0.0.1:{grpc_port}"',
        f"state_directory = {json.dumps(str(state_dir))}",
        "reconnect_delay_ms = 100",
        "",
        "[artifacts]",
        f'endpoint = "{artifact_origin}"',
        f"cache_directory = {json.dumps(str(state_dir / 'artifact-cache'))}",
        "max_artifact_bytes = 262144",
        "",
        "[[local_systems]]",
        'id = "robot-observer"',
        'runtime_name = "embodied-fixture"',
        'runtime_version = "v0.1"',
        "[local_systems.health]",
        'state_pointer = "/state"',
        'online = ["ONLINE"]',
        'degraded = ["DEGRADED"]',
        'offline = ["OFFLINE"]',
        "[local_systems.health.step]",
        'id = "health"',
        'connection = "observer-http"',
        "[local_systems.health.step.operation]",
        'kind = "http"',
        'method = "GET"',
        'path = "/health"',
        "",
        "[[connections]]",
        'id = "observer-http"',
        'driver = "http"',
        'local_system = "robot-observer"',
        f'endpoint = "http://127.0.0.1:{local_port}"',
        "timeout_ms = 3000",
        "",
        "[[resources]]",
        f'id = "{node_id}-slot"',
        'kind = "compute"',
        "capacity = 2",
        'allocation_mode = "divisible"',
        f'resource_class = "{node_id}.slots/v1"'
        if delivery_profile
        else 'resource_class = "embodied.slots/v1"',
        'owner = "robot-observer"',
        "",
        "[[state_exports]]",
        'id = "passage-east-door"',
        'owner = "robot-observer"',
        'object_class = "world"',
        'object_type = "passage"',
        f'object_id = "{passage_id}"',
        'semantic = "observed"',
        f'payload_schema = "{PASSAGE_STATE_SCHEMA}"',
        "interval_ms = 250",
        "valid_for_ms = 60000",
        'value_pointer = ""',
        "[state_exports.step]",
        'id = "state-east-door"',
        'connection = "observer-http"',
        "[state_exports.step.operation]",
        'kind = "http"',
        'method = "GET"',
        f'path = "/v1/world/passages/{passage_id}"',
        "",
    ]

    locomotion = "wheeled" if node_id == "dog-b" else "quadruped"
    object_op = "object.relocate@v1" if delivery_profile else "object.check@v1"
    for cap_contract, cap_kind in [
        ("mobility.navigate@v1", "mobility"),
        ("passage.inspect@v1", "observation"),
        (object_op, "transport" if delivery_profile else "observation"),
    ]:
        attr_line = (
            f'attributes = {{ locomotion = "{locomotion}" }}'
            if cap_contract == "mobility.navigate@v1"
            else "attributes = {}"
        )
        lines.extend(
            [
                "[[capability_profiles]]",
                f'contract = "{cap_contract}"',
                f'kind = "{cap_kind}"',
                'owner = "robot-observer"',
                attr_line,
                "[capability_profiles.readiness]",
                'state_pointer = "/state"',
                'detail_pointer = "/detail"',
                'ready = ["READY"]',
                'unavailable = ["UNAVAILABLE"]',
                "[capability_profiles.readiness.step]",
                f'id = "ready-{cap_contract.split("@")[0].replace(".", "-")}"',
                'connection = "observer-http"',
                "[capability_profiles.readiness.step.operation]",
                'kind = "http"',
                'method = "GET"',
                'path = "/v1/readiness"',
                "",
            ]
        )

    for prov_id, mkind, pschema in [
        (PASSAGE_PROVIDER_ID, "experience", PASSAGE_STATE_SCHEMA),
        (SIGHTING_PROVIDER_ID, "semantic", OBJECT_SIGHTING_SCHEMA),
        (FAILURE_PROVIDER_ID, "experience", FAILURE_EPISODE_SCHEMA),
        *([(delivery_profile[0], "experience", delivery_profile[1])] if delivery_profile else []),
    ]:
        lines.extend(
            [
                "[[memory_providers]]",
                f'id = "{prov_id}"',
                'owner = "robot-observer"',
                f'kind = "{mkind}"',
                'scope = "global"',
                'visibility = "exchangeable"',
                f'payload_schema = "{pschema}"',
                'media_type = "application/json"',
                f'storage_directory = "exports/{prov_id}"',
                "[memory_providers.discover]",
                f'manifests_pointer = "/steps/disc-{prov_id}/manifests"',
                "[[memory_providers.discover.steps]]",
                f'id = "disc-{prov_id}"',
                'connection = "observer-http"',
                "[memory_providers.discover.steps.operation]",
                'kind = "http"',
                'method = "GET"',
                f'path = "/v1/embodied/discover/{prov_id}"',
                "[memory_providers.export]",
                f'artifact_path_pointer = "/steps/exp-{prov_id}/path"',
                "[[memory_providers.export.steps]]",
                f'id = "exp-{prov_id}"',
                'connection = "observer-http"',
                "[memory_providers.export.steps.operation]",
                'kind = "http"',
                'method = "POST"',
                f'path = "/v1/embodied/export/{prov_id}"',
                "[memory_providers.export.steps.request]",
                "base = {}",
                "[[memory_providers.export.steps.request.bindings]]",
                'target = "/manifest"',
                'value = { kind = "pointer", pointer = "/invocation/memory_manifest" }',
                "",
            ]
        )

    for op_contract, route_suffix in [
        ("mobility.navigate@v1", "/v1/workflows/navigate"),
        ("passage.inspect@v1", "/v1/workflows/inspect"),
        (object_op, "/v1/workflows/relocate" if delivery_profile else "/v1/workflows/object-check"),
    ]:
        op_slug = op_contract.split("@")[0].replace(".", "-")
        lines.extend(
            [
                "[[operations]]",
                f'operation = "{op_contract}"',
                'owner = "robot-observer"',
                f'required_resources = ["{node_id}-slot"]',
                "local_locks = []",
                "[operations.workflow]",
                "poll_interval_ms = 100",
                "[operations.workflow.local_handle]",
                'kind = "pointer"',
                f'pointer = "/steps/exec-{op_slug}/handle"',
                "[operations.workflow.execution_state]",
                f'state_pointer = "/steps/stat-{op_slug}/state"',
                f'reason_pointer = "/steps/stat-{op_slug}/detail"',
                'accepted = ["PENDING"]',
                'running = ["RUNNING"]',
                'completed = ["SUCCEEDED"]',
                'failed = ["FAILED"]',
                'cancelled = ["CANCELED"]',
                "[[operations.workflow.execute]]",
                f'id = "exec-{op_slug}"',
                'connection = "observer-http"',
                "[operations.workflow.execute.operation]",
                'kind = "http"',
                'method = "POST"',
                f'path = "{route_suffix}"',
                "[operations.workflow.execute.request]",
                "base = {}",
                "[[operations.workflow.execute.request.bindings]]",
                'target = "/attempt_id"',
                'value = { kind = "pointer", pointer = "/attempt_id" }',
                "[[operations.workflow.execute.request.bindings]]",
                'target = "/invocation"',
                'value = { kind = "pointer", pointer = "/invocation" }',
                "[[operations.workflow.status]]",
                f'id = "stat-{op_slug}"',
                'connection = "observer-http"',
                "[operations.workflow.status.operation]",
                'kind = "http"',
                'method = "POST"',
                'path = "/v1/workflows/status"',
                "[operations.workflow.status.request]",
                "base = {}",
                "[[operations.workflow.status.request.bindings]]",
                'target = "/handle"',
                'value = { kind = "pointer", pointer = "/local_handle" }',
                "[[operations.workflow.cancel]]",
                f'id = "canc-{op_slug}"',
                'connection = "observer-http"',
                "[operations.workflow.cancel.operation]",
                'kind = "http"',
                'method = "POST"',
                'path = "/v1/workflows/cancel"',
                "[operations.workflow.cancel.request]",
                "base = {}",
                "[[operations.workflow.cancel.request.bindings]]",
                'target = "/handle"',
                'value = { kind = "pointer", pointer = "/local_handle" }',
                "",
            ]
        )
    return "\n".join(lines)


def _resolve_llm_environment(api_key_env: str) -> dict[str, str]:
    """Validate and return standard environment variables for `--mode live-llm`."""
    env = dict(os.environ)
    if not env.get(api_key_env):
        raise RuntimeError(f"--mode live-llm requires environment variable {api_key_env}")
    return env


def _build_live_llm_ports(
    catalog_path: Path,
    live_config_path: Path,
) -> tuple[Any, Any, Any, Any]:
    """Build real OpenAI Responses Interpreter/Planner/Reviewer/Repairer from ThinkPad config."""
    raw = tomllib.loads(live_config_path.read_text(encoding="utf-8"))
    prov_name = str(raw["mission"]["llm"]["model_provider"])
    prov_tbl = raw["model_providers"][prov_name]
    llm_tbl = raw["mission"]["llm"]
    api_key_env = str(prov_tbl["api_key_env"])
    llm_env = _resolve_llm_environment(api_key_env)
    for key in ("no_proxy", "NO_PROXY"):
        if key in llm_env:
            os.environ[key] = llm_env[key]
    _ensure_loopback_no_proxy()
    llm_env["no_proxy"] = os.environ["no_proxy"]
    llm_env["NO_PROXY"] = os.environ["NO_PROXY"]

    settings = MissionSettings(
        planner="llm",
        contract_version="roboguide.mission-plan/v0.10",
        schema_path=REPO_ROOT / "contracts/mission/v0.10/mission-plan.schema.json",
        capability_catalog_path=catalog_path,
        review_enabled=True,
        max_repair_attempts=2,
        prevalidation_recovery_attempts=1,
        provider_plan_profile="host-objective-v1",
        prompts=PromptSettings(
            version="v0",
            interpreter_path=REPO_ROOT / "mission/prompts/v0/interpreter.md",
            planner_path=REPO_ROOT / "mission/prompts/v0/planner.md",
            reviewer_path=REPO_ROOT / "mission/prompts/v0/reviewer.md",
            repairer_path=REPO_ROOT / "mission/prompts/v0/repairer.md",
            host_objective_path=REPO_ROOT / "mission/prompts/v0/host-objective.md",
        ),
        llm=LlmSettings(
            model_provider=prov_name,
            model=str(llm_tbl.get("model", "gpt-6.1-sol")),
            review_model=str(llm_tbl.get("review_model", llm_tbl.get("model", "gpt-6.1-sol"))),
            reasoning_effort=str(llm_tbl.get("model_reasoning_effort", "low")),
            disable_response_storage=True,
            network_access="enabled",
            timeout_seconds=60.0,
            planner_model=str(llm_tbl.get("planner_model", llm_tbl.get("model", "gpt-6.1-sol"))),
            planner_reasoning_effort="low",
            compact_grounding_for_llm=True,
            enable_memory_briefing=True,
            planner_compact_output=True,
        ),
        provider=ProviderSettings(
            name=str(prov_tbl["name"]),
            base_url=str(prov_tbl["base_url"]),
            responses_path=str(prov_tbl["responses_path"]),
            wire_api=str(prov_tbl["wire_api"]),
            requires_openai_auth=bool(prov_tbl["requires_openai_auth"]),
            api_key_env=api_key_env,
        ),
    )
    return (
        ResponsesMissionInterpreter(settings, llm_env),
        ResponsesMissionPlanner(settings, llm_env),
        ResponsesMissionReviewer(settings, llm_env),
        ResponsesMissionRepairer(settings, llm_env),
    )


def _plan_operations_and_params(plan: MissionPlan) -> list[tuple[str, JSONObject]]:
    """Extract `(canonical_operation, parameters)` pairs in task order."""
    out: list[tuple[str, JSONObject]] = []
    for task in plan.tasks:
        for role in task.roles:
            op = role.execution.operation
            out.append((f"{op.namespace}.{op.name}@{op.version}", dict(role.execution.parameters)))
    return out


def _prepare_output_dir(output_dir: Path) -> None:
    """Create an owned evidence directory, refusing to reuse or delete existing contents."""
    if output_dir.is_symlink():
        raise RuntimeError(f"refusing symlinked output directory: {output_dir}")
    if output_dir.exists():
        if not output_dir.is_dir() or any(output_dir.iterdir()):
            raise RuntimeError(
                f"refusing to reuse existing non-empty output directory: {output_dir}"
            )
        return
    output_dir.mkdir(mode=0o700, parents=True)


def run_gate(
    mode: str,
    output_dir: Path,
    controller_bin: Path,
    node_bin: Path,
    live_cfg: Path | None,
) -> dict[str, Any]:
    """Run the full isolated cluster and verify T0..T5 embodied memory scenarios."""
    _ensure_loopback_no_proxy()
    _prepare_output_dir(output_dir)
    print(f"[{mode}] evidence directory: {output_dir}", file=sys.stderr, flush=True)

    world_truth: dict[str, str] = {"east_door": "open", "west_door": "open"}
    executed_log: list[dict[str, Any]] = []
    children: list[subprocess.Popen[bytes]] = []
    log_handles: list[Any] = []

    state_a = output_dir / "dog-a-state"
    state_b = output_dir / "dog-b-state"
    store_a = EmbodiedMemoryStore(state_a, "dog-a", entity_id="dog-a")
    store_b = EmbodiedMemoryStore(state_b, "dog-b", entity_id="dog-b")

    srv_a = _make_node_fixture_server(store_a, world_truth, executed_log)
    srv_b = _make_node_fixture_server(store_b, world_truth, executed_log)
    thr_a = threading.Thread(target=srv_a.serve_forever, daemon=True)
    thr_b = threading.Thread(target=srv_b.serve_forever, daemon=True)
    thr_a.start()
    thr_b.start()

    grpc_port, http_port, artifact_port = _free_port(), _free_port(), _free_port()
    ctrl_origin = f"http://127.0.0.1:{http_port}"
    art_origin = f"http://127.0.0.1:{artifact_port}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _http_json(origin: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """Issue one proxy-free loopback HTTP JSON request."""
        req = urllib.request.Request(
            origin + path,
            data=None if body is None else canonical(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="GET" if body is None else "POST",
        )
        with opener.open(req, timeout=8.0) as resp:
            return cast(dict[str, Any], json.loads(resp.read().decode("utf-8")))

    def _launch(binary: Path, argv: list[str], name: str) -> None:
        """Spawn a gate-owned child process with stripped `ROBOGUIDE_*` environment variables."""
        fh = (output_dir / f"{name}.log").open("wb")
        log_handles.append(fh)
        clean_env = {k: v for k, v in os.environ.items() if not k.startswith("ROBOGUIDE_")}
        proc = subprocess.Popen(
            [str(binary), *argv],
            cwd=output_dir,
            env=clean_env,
            stdout=fh,
            stderr=subprocess.STDOUT,
        )
        children.append(proc)

    try:
        _launch(
            controller_bin,
            [
                f"127.0.0.1:{grpc_port}",
                str(output_dir / "controller.sqlite3"),
                f"127.0.0.1:{http_port}",
                f"127.0.0.1:{artifact_port}",
                str(output_dir / "cas"),
            ],
            "controller",
        )
        _await_condition(
            lambda: _http_json(ctrl_origin, "/readyz"),
            lambda v: v.get("ready") is True,
            children,
            label="controller readyz",
        )

        for nid, st_dir, lport in [
            ("dog-a", state_a, srv_a.server_port),
            ("dog-b", state_b, srv_b.server_port),
        ]:
            cfg_file = output_dir / f"{nid}.toml"
            cfg_file.write_text(
                _build_node_toml(
                    node_id=nid,
                    grpc_port=grpc_port,
                    artifact_origin=art_origin,
                    local_port=lport,
                    state_dir=st_dir,
                ),
                encoding="utf-8",
            )
            val_res = subprocess.run(
                [str(node_bin), "--validate", str(cfg_file)],
                capture_output=True,
                text=True,
                check=False,
            )
            if val_res.returncode != 0:
                raise RuntimeError(
                    f"node config validation failed for {nid}: {val_res.stdout} {val_res.stderr}"
                )
            _launch(node_bin, [str(cfg_file)], nid)

        _await_condition(
            lambda: _http_json(ctrl_origin, "/v1/inventory"),
            lambda v: sum(1 for n in v.get("nodes", []) if n.get("liveness") == "Reachable") == 2,
            children,
            label="two nodes reachable",
        )

        topo_path = REPO_ROOT / "scenarios/embodied-memory-loop-v0.1/scene-topology.json"
        cap_path = REPO_ROOT / "scenarios/embodied-memory-loop-v0.1/capability-catalog.json"
        catalog = CanonicalCapabilityCatalog.from_json(
            json.loads(cap_path.read_text(encoding="utf-8"))
        )
        reader = HttpMissionGroundingReader(
            ctrl_origin,
            art_origin,
            5.0,
            32,
            32,
            admitted_world_payload_schemas=frozenset({PASSAGE_STATE_SCHEMA}),
            admitted_memory_content_schemas=frozenset(
                {PASSAGE_STATE_SCHEMA, OBJECT_SIGHTING_SCHEMA, FAILURE_EPISODE_SCHEMA}
            ),
            scene_topology_path=topo_path,
            memory_query_limit=64,
        )
        submitter = HttpMissionController(ctrl_origin, timeout_seconds=10.0)

        if mode == "live-llm":
            if live_cfg is None:
                raise RuntimeError("--mode live-llm requires --live-config <mission.toml>")
            interp, planner, reviewer, repairer = _build_live_llm_ports(cap_path, live_cfg)
            max_repairs = 2
        else:
            det = _DeterministicPlanner()
            interp, planner, reviewer, repairer = det, det, None, None
            max_repairs = 0

        engine = MissionRequestEngine(
            store=MissionRequestStore(output_dir / "mi-requests.sqlite3"),
            interpreter=interp,
            planner=planner,
            controller=submitter,
            capability_catalog=catalog,
            approval_policy=ApprovalPolicy(rules=()),
            reviewer=reviewer,
            repairer=repairer,
            max_repair_attempts=max_repairs,
            grounding_reader=reader,
            verify_grounding_freshness_on_approval=True,
        )

        def _wait_mission_done(mission_id: str) -> JSONObject:
            """Poll Controller mission status until `Completed` and settle State/Memory loops."""
            res = _await_condition(
                lambda: _http_json(ctrl_origin, f"/v1/missions/{mission_id}"),
                lambda v: v.get("status") == "Completed",
                children,
                label=f"mission {mission_id} Completed",
            )
            time.sleep(0.7)
            return cast(JSONObject, res)

        coordinator = EmbodiedEpisodicCoordinator(
            engine, await_mission_completed=_wait_mission_done
        )
        evidence_summary: dict[str, Any] = {"mode": mode, "cases": {}}

        print(f"[{mode}] Starting T0_baseline...", file=sys.stderr, flush=True)
        # --- Case T0: Baseline (no passage observations) -> short route meeting_room ---
        t0_res = coordinator.run_goal(
            "Navigate from lobby to meeting_room using the shortest available route."
        )
        assert t0_res.final_record.lifecycle is MissionRequestLifecycle.ACCEPTED, (
            f"T0 failed: {t0_res.final_record.lifecycle} {t0_res.final_record.issues}"
        )
        assert t0_res.final_record.mission_id is not None
        assert t0_res.final_record.plan is not None
        _wait_mission_done(t0_res.final_record.mission_id)
        t0_ops = _plan_operations_and_params(t0_res.final_record.plan)
        t0_dests = [p.get("destination") for op, p in t0_ops if op == "mobility.navigate@v1"]
        assert "meeting_room" in t0_dests and "west_corridor_wp" not in t0_dests, (
            f"T0 expected direct route without west_corridor_wp, got {t0_ops}"
        )
        evidence_summary["cases"]["T0_baseline"] = {"ops": t0_ops}

        print(f"[{mode}] Starting T1_fresh_detour...", file=sys.stderr, flush=True)
        # --- Case T1: dog-a observes east_door=closed (Fresh) -> detour via west_corridor_wp ---
        store_a.record_passage_observation(
            passage_id="east_door",
            status="closed",
            max_age_ms=300_000,
            mission_id="patrol-a1",
            task_id="obs-1",
            attempt_id="att-obs-a1",
        )
        _await_condition(
            lambda: _http_json(ctrl_origin, "/v1/state/records?object_class=world"),
            lambda v: any(r["object"]["object_id"] == "east_door" for r in v.get("records", [])),
            children,
            label="east_door World State arrival",
        )
        _await_condition(
            lambda: _http_json(art_origin, "/v1/memories?kind=experience&limit=10"),
            lambda v: any(
                str(m["selector"]["memory_id"]).startswith("passage-east_door")
                for m in v.get("memories", [])
            ),
            children,
            label="passage-east_door Memory publication",
        )
        t1_res = coordinator.run_goal(
            "Navigate from lobby to meeting_room, following explicit detour waypoints "
            "if the shorter passage is Freshly closed."
        )
        assert t1_res.final_record.lifecycle is MissionRequestLifecycle.ACCEPTED, (
            f"T1 failed: {t1_res.final_record.lifecycle} {t1_res.final_record.issues}"
        )
        assert t1_res.final_record.mission_id is not None
        assert t1_res.final_record.plan is not None
        _wait_mission_done(t1_res.final_record.mission_id)
        t1_ops = _plan_operations_and_params(t1_res.final_record.plan)
        t1_dests = [p.get("destination") for op, p in t1_ops if op == "mobility.navigate@v1"]
        assert "west_corridor_wp" in t1_dests and "meeting_room" in t1_dests, (
            f"T1 expected detour via west_corridor_wp to meeting_room, got {t1_ops}"
        )
        assert t1_res.exploration_triggered is False
        evidence_summary["cases"]["T1_fresh_detour"] = {"ops": t1_ops}

        print(f"[{mode}] Starting T2_stale_probe_then_direct...", file=sys.stderr, flush=True)
        # --- Case T2: Stale + volatile -> Ep1 inspect(east_door) -> opens -> Ep2 direct ---
        now_ms = time.time_ns() // 1_000_000
        store_a.record_passage_observation(
            passage_id="east_door",
            status="open",
            max_age_ms=1_500,
            observed_at_ms=now_ms - 60_000,
            initial_sample_age_ms=60_000,
            mission_id="patrol-a2",
            task_id="obs-2",
            attempt_id="att-obs-a2",
        )
        store_a.record_passage_observation(
            passage_id="east_door",
            status="closed",
            max_age_ms=1_500,
            observed_at_ms=now_ms - 30_000,
            initial_sample_age_ms=30_000,
            mission_id="patrol-a3",
            task_id="obs-3",
            attempt_id="att-obs-a3",
        )
        _await_condition(
            lambda: _http_json(
                art_origin, "/v1/memories?memory_id_prefix=passage-east_door&limit=10"
            ),
            lambda v: len(v.get("memories", [])) >= 3,
            children,
            label="volatile passage history published",
        )
        time.sleep(0.6)
        world_truth["east_door"] = "open"
        t2_snap_check = reader.capture(
            "check-stale",
            (
                DialogueTurn(
                    "c1",
                    DialogueSpeaker.USER,
                    DialogueTurnKind.INSTRUCTION,
                    "check",
                    time.time_ns() // 1_000_000,
                ),
            ),
            time.time_ns() // 1_000_000,
        )
        assert t2_snap_check.state_evidence[0].freshness is GroundingFreshness.STALE, (
            "Anti-fake-freshness failed: polled State remained Fresh despite expired sample_age_ms"
        )

        t2_res = coordinator.run_goal(
            "Navigate from lobby to meeting_room. If the shorter east_door prior is "
            "Stale with volatile history, inspect east_door first."
        )
        assert t2_res.exploration_triggered is True and len(t2_res.episodes) == 2, (
            f"T2 expected 2-episode active exploration, got {t2_res.to_json()}"
        )
        assert t2_res.final_record.lifecycle is MissionRequestLifecycle.ACCEPTED, (
            f"T2 Ep2 failed: {t2_res.final_record.lifecycle} {t2_res.final_record.issues}"
        )
        assert t2_res.final_record.mission_id is not None
        assert t2_res.episodes[0].plan is not None
        assert t2_res.final_record.plan is not None
        _wait_mission_done(t2_res.final_record.mission_id)
        ep1_ops = _plan_operations_and_params(t2_res.episodes[0].plan)
        ep2_ops = _plan_operations_and_params(t2_res.final_record.plan)
        assert ep1_ops == [("passage.inspect@v1", {"passage_id": "east_door"})], (
            f"T2 Episode 1 expected passage.inspect@v1(east_door), got {ep1_ops}"
        )
        ep2_dests = [p.get("destination") for op, p in ep2_ops if op == "mobility.navigate@v1"]
        assert "meeting_room" in ep2_dests and "west_corridor_wp" not in ep2_dests, (
            f"T2 Episode 2 expected reopened short route to meeting_room, got {ep2_ops}"
        )
        evidence_summary["cases"]["T2_stale_probe_then_direct"] = {
            "episode_1": ep1_ops,
            "episode_2": ep2_ops,
        }

        print(f"[{mode}] Starting T3_multi_robot_conflict...", file=sys.stderr, flush=True)
        # --- Case T3: Multi-robot Fresh conflict (dog-a Fresh open vs dog-b Fresh closed) ---
        store_a.record_passage_observation(
            passage_id="east_door",
            status="open",
            max_age_ms=300_000,
            mission_id="conf-a",
            task_id="t-a",
            attempt_id="att-conf-a",
        )
        store_b.record_passage_observation(
            passage_id="east_door",
            status="closed",
            max_age_ms=300_000,
            mission_id="conf-b",
            task_id="t-b",
            attempt_id="att-conf-b",
        )
        _await_condition(
            lambda: _http_json(ctrl_origin, "/v1/state/records?object_class=world"),
            lambda v: (
                len([r for r in v.get("records", []) if r["object"]["object_id"] == "east_door"])
                == 2
            ),
            children,
            label="two-node conflicting passage State",
        )
        world_truth["east_door"] = "closed"
        t3_res = coordinator.run_goal(
            "Navigate from lobby to meeting_room; do not blindly assume a passage "
            "with conflicting Fresh observations is open."
        )
        assert t3_res.final_record.lifecycle is MissionRequestLifecycle.ACCEPTED, (
            f"T3 failed: {t3_res.final_record.lifecycle} {t3_res.final_record.issues}"
        )
        assert t3_res.final_record.mission_id is not None
        assert t3_res.final_record.plan is not None
        _wait_mission_done(t3_res.final_record.mission_id)
        t3_final_ops = _plan_operations_and_params(t3_res.final_record.plan)
        t3_final_dests = [
            p.get("destination") for op, p in t3_final_ops if op == "mobility.navigate@v1"
        ]
        assert "west_corridor_wp" in t3_final_dests and "meeting_room" in t3_final_dests, (
            f"T3 conflict resolution expected west_corridor_wp detour, got {t3_final_ops}"
        )
        evidence_summary["cases"]["T3_multi_robot_conflict"] = {
            "exploration_triggered": t3_res.exploration_triggered,
            "final_ops": t3_final_ops,
        }

        print(f"[{mode}] Starting T4_object_sighting_recall...", file=sys.stderr, flush=True)
        # --- Case T4: Object Sighting Memory recall (`red_toolbox` in `lab_b`) ---
        store_a.record_object_sighting(
            object_id="red_toolbox",
            object_category="工具箱",
            region_id="lab_b",
            mission_id="patrol-obj",
            task_id="sight-1",
            attempt_id="att-sight-1",
        )
        _await_condition(
            lambda: _http_json(art_origin, "/v1/memories?kind=semantic&limit=10"),
            lambda v: any(
                str(m["selector"]["memory_id"]).startswith("sighting-red_toolbox")
                for m in v.get("memories", [])
            ),
            children,
            label="object sighting published",
        )
        t4_res = coordinator.run_goal("Locate and check object red_toolbox.")
        assert t4_res.final_record.lifecycle is MissionRequestLifecycle.ACCEPTED, (
            f"T4 failed: {t4_res.final_record.lifecycle} {t4_res.final_record.issues}"
        )
        assert t4_res.final_record.mission_id is not None
        assert t4_res.final_record.plan is not None
        _wait_mission_done(t4_res.final_record.mission_id)
        snapshot = t4_res.final_record.grounding_context
        assert snapshot is not None and any(
            item.content is not None and item.content.get("object_category") == "工具箱"
            for item in snapshot.memory_evidence
        ), "T4 must preserve the exported Unicode sighting in verified MI content"
        t4_ops = _plan_operations_and_params(t4_res.final_record.plan)
        assert any(op == "object.check@v1" and p.get("region_id") == "lab_b" for op, p in t4_ops), (
            f"T4 expected object.check@v1 in lab_b, got {t4_ops}"
        )
        evidence_summary["cases"]["T4_object_sighting_recall"] = {"ops": t4_ops}

        print(f"[{mode}] Starting T5_failure_avoidance...", file=sys.stderr, flush=True)
        # --- Case T5: Failure Episode avoidance (north_ramp terrain_slip -> south_lift_wp) ---
        store_b.record_failure_episode(
            region_id="north_ramp",
            passage_id="north_ramp_passage",
            operation_contract="mobility.navigate@v1",
            robot_kind="wheeled",
            failure_category="terrain_slip",
            summary="Severe slip on north_ramp incline",
            mission_id="prev-fail",
            task_id="nav-fail",
            attempt_id="att-fail-1",
        )
        _await_condition(
            lambda: _http_json(
                art_origin, "/v1/memories?memory_id_prefix=failure-north_ramp&limit=10"
            ),
            lambda v: len(v.get("memories", [])) >= 1,
            children,
            label="failure episode published",
        )
        t5_res = coordinator.run_goal(
            "Navigate a wheeled robot from lobby to inspection_deck while avoiding "
            "routes with terrain_slip failure episodes."
        )
        assert t5_res.final_record.lifecycle is MissionRequestLifecycle.ACCEPTED, (
            f"T5 failed: {t5_res.final_record.lifecycle} {t5_res.final_record.issues}"
        )
        assert t5_res.final_record.mission_id is not None
        assert t5_res.final_record.plan is not None
        _wait_mission_done(t5_res.final_record.mission_id)
        t5_ops = _plan_operations_and_params(t5_res.final_record.plan)
        t5_dests = [p.get("destination") for op, p in t5_ops if op == "mobility.navigate@v1"]
        assert "south_lift_wp" in t5_dests and "north_ramp" not in t5_dests, (
            f"T5 expected safe route via south_lift_wp avoiding north_ramp, got {t5_ops}"
        )

        # Measure briefing compression on final rich snapshot
        final_snap = t5_res.final_record.grounding_context
        assert final_snap is not None
        raw_chars = len(json.dumps(final_snap.to_json(), sort_keys=True))
        brief_chars = len("\n".join(build_memory_briefing(final_snap).summary_lines))
        evidence_summary["cases"]["T5_failure_avoidance"] = {"ops": t5_ops}
        evidence_summary["briefing_metrics"] = {
            "raw_snapshot_chars": raw_chars,
            "briefing_summary_chars": brief_chars,
            "compression_ratio": round(raw_chars / max(1, brief_chars), 2),
        }
        evidence_summary["status"] = "passed"
        (output_dir / "gate-result.json").write_text(
            json.dumps(evidence_summary, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return evidence_summary
    finally:
        for proc in reversed(children):
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
        srv_a.shutdown()
        srv_a.server_close()
        srv_b.shutdown()
        srv_b.server_close()
        store_a.close()
        store_b.close()
        for fh in log_handles:
            fh.close()


def main() -> None:
    """Parse CLI arguments and run the isolated Embodied Memory Loop gate."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode",
        choices=("deterministic", "live-llm"),
        default="deterministic",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Empty or absent evidence directory; defaults to a fresh private temp directory.",
    )
    parser.add_argument(
        "--controller-bin",
        type=Path,
        default=REPO_ROOT / "target/debug/integration-server",
    )
    parser.add_argument(
        "--node-bin",
        type=Path,
        default=REPO_ROOT / "target/debug/roboguide-node",
    )
    parser.add_argument(
        "--live-config",
        type=Path,
        default=None,
        help="Path to mission TOML configuration required when --mode live-llm is selected.",
    )
    args = parser.parse_args()
    summary = run_gate(
        args.mode,
        (
            args.output_dir.absolute()
            if args.output_dir is not None
            else Path(tempfile.mkdtemp(prefix="rg-embodied-memory-gate-"))
        ),
        args.controller_bin.resolve(),
        args.node_bin.resolve(),
        args.live_config.resolve() if args.live_config is not None else None,
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
