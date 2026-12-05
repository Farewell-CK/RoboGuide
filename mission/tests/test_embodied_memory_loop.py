"""Unit tests for embodied grounding v0.6, anti-fake-freshness, briefing, and episodic loop."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import cast

import pytest
from mission.approval import ApprovalPolicy, ApprovalRule
from mission.capability_catalog import CanonicalCapabilityCatalog
from mission.controller import SubmissionReceipt
from mission.embodied_evidence import (
    FAILURE_EPISODE_SCHEMA,
    OBJECT_SIGHTING_SCHEMA,
    PASSAGE_STATE_SCHEMA,
    canonical_embodied_bytes,
)
from mission.episodic_loop import EmbodiedEpisodicCoordinator
from mission.grounding_context import (
    EMBODIED_GROUNDING_SCHEMA,
    GroundingContextSnapshot,
    GroundingFreshness,
)
from mission.grounding_reader import HttpMissionGroundingReader
from mission.intent import GroundedIntent
from mission.memory_briefing import build_memory_briefing
from mission.models import JSONObject, JSONValue, MissionPlan
from mission.request_engine import MissionRequestEngine
from mission.request_record import (
    DialogueSpeaker,
    DialogueTurn,
    DialogueTurnKind,
    IntentAssessment,
    MissionRequestError,
    MissionRequestLifecycle,
)
from mission.request_store import MissionRequestStore


class _StaticTransport:
    """Serve in-memory JSON and raw Artifact bytes for deterministic grounding tests."""

    def __init__(self, json_map: dict[str, JSONObject], bytes_map: dict[str, bytes]) -> None:
        """Store fixed URL-to-payload mappings."""
        self.json_map = json_map
        self.bytes_map = bytes_map

    def get_json(self, url: str, timeout_seconds: float) -> JSONObject:
        """Return a shallow copy of the mapped JSON response."""
        assert timeout_seconds > 0
        return dict(self.json_map[url])

    def get_bytes(self, url: str, timeout_seconds: float) -> bytes:
        """Return exact bytes for an Artifact digest URL."""
        assert timeout_seconds > 0
        return self.bytes_map[url]


def _manifest_for(
    memory_id: str,
    revision_id: str,
    kind: str,
    payload_schema: str,
    raw: bytes,
    created_at_ms: int,
    *,
    node_id: str = "dog-a",
) -> tuple[JSONObject, str]:
    """Construct a valid Memory catalog manifest and its sha256 hex suffix."""
    hex_digest = hashlib.sha256(raw).hexdigest()
    manifest: JSONObject = {
        "schema": "roboguide.memory-manifest/v0.1",
        "selector": {"memory_id": memory_id, "revision_id": revision_id},
        "kind": kind,
        "provider_id": "embodied-store",
        "owner": {"owner": "node", "node_id": node_id, "local_system_id": "robot-observer"},
        "scope": {"kind": "global"},
        "visibility": "exchangeable",
        "payload_schema": payload_schema,
        "media_type": "application/json",
        "artifact": {"content_digest": f"sha256:{hex_digest}", "byte_size": len(raw)},
        "source_mission_id": "mission-src",
        "source_execution_id": "exec-src",
        "source_task_ref": {"mission_id": "mission-src", "task_id": "task-src"},
        "created_at": {"millis": created_at_ms},
    }
    return manifest, hex_digest


def test_passage_physical_age_overrides_false_controller_freshness(tmp_path: Path) -> None:
    """Periodic polling with controller stale=False still turns Stale when sample_age_ms expires."""
    topo_path = Path("scenarios/embodied-memory-loop-v0.1/scene-topology.json")
    passage_val: JSONObject = {
        "schema_version": PASSAGE_STATE_SCHEMA,
        "passage_id": "east_door",
        "status": "closed",
        "observer_entity_id": "dog-a",
        "source_node_id": "dog-a",
        "observed_at_ms": 1_000_000,
        "sample_age_ms": 950_000,
        "max_age_ms": 900_000,
        "localization_verified": False,
        "motion_authorized": False,
    }
    state_resp: JSONObject = {
        "schema": "roboguide.state-query/v0.1",
        "observed_at_ms": 1_950_000,
        "records": [
            {
                "object": {"class": "world", "object_type": "passage", "object_id": "east_door"},
                "semantic": "observed",
                "source": "node:dog-a",
                "channel_id": "passage-east",
                "stale": False,
                "value": {
                    "payload_schema": PASSAGE_STATE_SCHEMA,
                    "value": passage_val,
                    "source_observed_at_ms": 1_000_000,
                    "received_at_ms": 1_949_500,
                    "valid_for_ms": 10_000,
                    "confidence_millionths": 900_000,
                    "source_epoch": "boot-1",
                    "sequence": 42,
                },
            }
        ],
    }
    transport = _StaticTransport(
        {
            "http://controller.test/v1/state/records?object_class=world": state_resp,
            "http://artifact.test/v1/memories?limit=64": {
                "schema": "roboguide.memory-catalog/v0.1",
                "memories": [],
            },
        },
        {},
    )
    reader = HttpMissionGroundingReader(
        "http://controller.test",
        "http://artifact.test",
        5.0,
        16,
        16,
        transport=transport,
        content_transport=transport,
        admitted_world_payload_schemas=frozenset({PASSAGE_STATE_SCHEMA}),
        scene_topology_path=topo_path,
        memory_query_limit=64,
    )
    snap = reader.capture(
        "req-age",
        (
            DialogueTurn(
                "t1",
                DialogueSpeaker.USER,
                DialogueTurnKind.INSTRUCTION,
                "Navigate to meeting_room",
                1_950_000,
            ),
        ),
        1_950_000,
    )
    assert snap.schema_version == EMBODIED_GROUNDING_SCHEMA
    assert len(snap.state_evidence) == 1
    assert snap.state_evidence[0].freshness is GroundingFreshness.STALE
    restored = GroundingContextSnapshot.from_json(snap.to_json())
    assert restored == snap


@pytest.mark.parametrize("ensure_ascii", [True, False])
def test_briefing_compression_conflict_volatility_and_priors(ensure_ascii: bool) -> None:
    """Briefing collapses metadata noise (>35x smaller), flags conflicts, and maps short refs."""
    topo_path = Path("scenarios/embodied-memory-loop-v0.1/scene-topology.json")
    now_ms = 2_000_000

    # Two conflicting Fresh observations on east_door
    p_a: JSONObject = {
        "schema_version": PASSAGE_STATE_SCHEMA,
        "passage_id": "east_door",
        "status": "open",
        "observer_entity_id": "dog-a",
        "source_node_id": "dog-a",
        "observed_at_ms": now_ms - 180_000,
        "sample_age_ms": 180_000,
        "max_age_ms": 900_000,
        "localization_verified": False,
        "motion_authorized": False,
    }
    p_b: JSONObject = {
        "schema_version": PASSAGE_STATE_SCHEMA,
        "passage_id": "east_door",
        "status": "closed",
        "observer_entity_id": "dog-b",
        "source_node_id": "dog-b",
        "observed_at_ms": now_ms - 30_000,
        "sample_age_ms": 30_000,
        "max_age_ms": 900_000,
        "localization_verified": False,
        "motion_authorized": False,
    }

    memories: list[JSONValue] = []
    bytes_map: dict[str, bytes] = {}

    # 20 unrelated spatial map manifests (noise)
    for idx in range(20):
        noise_bytes = f"map-binary-{idx}".encode()
        hex_d = hashlib.sha256(noise_bytes).hexdigest()
        memories.append(
            {
                "schema": "roboguide.memory-manifest/v0.1",
                "selector": {"memory_id": f"aaa-noise-map-{idx:02d}", "revision_id": "r1"},
                "kind": "spatial",
                "provider_id": "spatial-store",
                "owner": {"owner": "node", "node_id": "dog-a", "local_system_id": "robonix"},
                "scope": {"kind": "global"},
                "visibility": "exchangeable",
                "payload_schema": "roboguide.spatial-memory/v0.1",
                "media_type": "application/octet-stream",
                "artifact": {"content_digest": f"sha256:{hex_d}", "byte_size": 99_000_000},
                "source_mission_id": f"mission-map-{idx}",
                "source_execution_id": f"exec-map-{idx}",
                "source_task_ref": {"mission_id": f"mission-map-{idx}", "task_id": "build"},
                "created_at": {"millis": now_ms - 500_000 - idx},
            }
        )

    # Historical volatile passage events + object sighting + failure episode
    for r_idx, st in enumerate(("open", "closed", "open"), start=1):
        p_hist = dict(p_a, memory_id="passage-east_door", status=st, observed_at_ms=100_000 * r_idx)
        raw_p = canonical_embodied_bytes(p_hist)
        m_p, hd = _manifest_for(
            "passage-east_door",
            f"r{r_idx}",
            "experience",
            PASSAGE_STATE_SCHEMA,
            raw_p,
            100_000 * r_idx,
        )
        memories.append(m_p)
        bytes_map[f"http://artifact.test/v1/artifacts/{hd}"] = raw_p

    sighting_doc: JSONObject = {
        "schema_version": OBJECT_SIGHTING_SCHEMA,
        "memory_id": "sighting-red_toolbox",
        "sighting_id": "s1",
        "object_id": "red_toolbox",
        "object_category": "工具箱",
        "region_id": "lab_b",
        "observer_entity_id": "dog-a",
        "source_node_id": "dog-a",
        "source_mission_id": "m-patrol",
        "source_task_id": "t-patrol",
        "observed_at_ms": now_ms - 600_000,
        "confidence_label": "high",
        "motion_authorized": False,
    }
    raw_s = json.dumps(
        sighting_doc, sort_keys=True, ensure_ascii=ensure_ascii, separators=(",", ":")
    ).encode("utf-8")
    m_s, hd_s = _manifest_for(
        "sighting-red_toolbox", "r1", "semantic", OBJECT_SIGHTING_SCHEMA, raw_s, now_ms - 600_000
    )
    memories.append(m_s)
    bytes_map[f"http://artifact.test/v1/artifacts/{hd_s}"] = raw_s

    failure_doc: JSONObject = {
        "schema_version": FAILURE_EPISODE_SCHEMA,
        "memory_id": "failure-north_ramp-wheeled",
        "episode_id": "ep1",
        "region_id": "north_ramp",
        "passage_id": "north_ramp_passage",
        "operation_contract": "mobility.navigate@v1",
        "executor_entity_id": "rover-b",
        "robot_kind": "wheeled",
        "failure_category": "terrain_slip",
        "summary": "slip on incline",
        "source_mission_id": "m-prev",
        "source_task_id": "t-prev",
        "recorded_at_ms": now_ms - 300_000,
    }
    raw_f = canonical_embodied_bytes(failure_doc)
    m_f, hd_f = _manifest_for(
        "failure-north_ramp-wheeled",
        "r1",
        "experience",
        FAILURE_EPISODE_SCHEMA,
        raw_f,
        now_ms - 300_000,
    )
    memories.append(m_f)
    bytes_map[f"http://artifact.test/v1/artifacts/{hd_f}"] = raw_f

    state_resp: JSONObject = {
        "schema": "roboguide.state-query/v0.1",
        "observed_at_ms": now_ms,
        "records": [
            {
                "object": {"class": "world", "object_type": "passage", "object_id": "east_door"},
                "semantic": "observed",
                "source": f"node:{node}",
                "channel_id": "passage",
                "stale": False,
                "value": {
                    "payload_schema": PASSAGE_STATE_SCHEMA,
                    "value": doc,
                    "source_observed_at_ms": doc["observed_at_ms"],
                    "received_at_ms": doc["observed_at_ms"],
                    "valid_for_ms": 900_000,
                    "confidence_millionths": 900_000,
                    "source_epoch": "boot-1",
                    "sequence": 1,
                },
            }
            for node, doc in (("dog-a", p_a), ("dog-b", p_b))
        ],
    }

    transport = _StaticTransport(
        {
            "http://controller.test/v1/state/records?object_class=world": state_resp,
            "http://artifact.test/v1/memories": {
                "schema": "roboguide.memory-catalog/v0.1",
                "memories": memories,
            },
        },
        bytes_map,
    )
    reader = HttpMissionGroundingReader(
        "http://controller.test",
        "http://artifact.test",
        5.0,
        16,
        32,
        transport=transport,
        content_transport=transport,
        admitted_world_payload_schemas=frozenset({PASSAGE_STATE_SCHEMA}),
        admitted_memory_content_schemas=frozenset(
            {PASSAGE_STATE_SCHEMA, OBJECT_SIGHTING_SCHEMA, FAILURE_EPISODE_SCHEMA}
        ),
        scene_topology_path=topo_path,
    )
    snap = reader.capture(
        "req-brief",
        (
            DialogueTurn(
                "t1",
                DialogueSpeaker.USER,
                DialogueTurnKind.INSTRUCTION,
                "Check red_toolbox and go to meeting_room",
                now_ms,
            ),
        ),
        now_ms,
    )
    raw_len = len(json.dumps(snap.to_json(), sort_keys=True))
    briefing = build_memory_briefing(snap)
    brief_text = "\n".join(briefing.summary_lines)
    assert raw_len > 20_000
    assert len(brief_text) < 1_200
    assert briefing.omitted_metadata_count == 20
    east_summary = cast(JSONObject, briefing.passage_summaries["east_door"])
    assert east_summary["conflict"] is True
    assert east_summary["history_pattern"] == "volatile"
    assert "CONFLICT (Fresh)" in brief_text
    assert "red_toolbox" in brief_text and "lab_b" in brief_text and "工具箱" in brief_text
    assert "terrain_slip" in brief_text
    for short_ref, full_id in briefing.short_ref_map.items():
        assert short_ref.startswith(("S", "M"))
        assert isinstance(full_id, str) and ":" in full_id


class _StubInterpreter:
    """Emit a deterministic GroundedIntent matching the user instruction."""

    def interpret(
        self,
        dialogue: tuple[DialogueTurn, ...],
        grounding_context: GroundingContextSnapshot,
    ) -> IntentAssessment:
        """Return a resolved GroundedIntent without ambiguity."""
        del grounding_context
        return IntentAssessment(
            objective=dialogue[-1].content,
            constraints=(),
            assumptions=(),
            open_questions=(),
        )


class _AdaptiveStubPlanner:
    """Plan inspection when east_door is Stale, and direct/detour when Fresh."""

    def plan(
        self,
        mission_id: str,
        grounded_intent: GroundedIntent,
        capability_catalog: CanonicalCapabilityCatalog,
        grounding_context: GroundingContextSnapshot,
    ) -> MissionPlan:
        """Select inspection or navigation from the snapshot's passage freshness."""
        del capability_catalog
        briefing = build_memory_briefing(grounding_context)
        east = cast(JSONObject, briefing.passage_summaries.get("east_door", {}))
        if east.get("freshness") == "Stale":
            task_op: JSONObject = {"namespace": "passage", "name": "inspect", "version": "v1"}
            cap: JSONObject = {"namespace": "passage", "name": "inspect", "version": "v1"}
            params: JSONObject = {"passage_id": "east_door"}
        elif east.get("status") == "closed":
            task_op = {"namespace": "mobility", "name": "navigate", "version": "v1"}
            cap = {"namespace": "mobility", "name": "navigate", "version": "v1"}
            params = {"destination": "west_corridor_wp"}
        else:
            task_op = {"namespace": "mobility", "name": "navigate", "version": "v1"}
            cap = {"namespace": "mobility", "name": "navigate", "version": "v1"}
            params = {"destination": "meeting_room"}
        plan_doc: JSONObject = {
            "schema_version": "roboguide.mission-plan/v0.10",
            "mission": {
                "id": mission_id,
                "objective": grounded_intent.objective,
                "actors": [{"id": "actor-1"}],
            },
            "contexts": [
                {
                    "id": "ctx-1",
                    "roles": [{"id": "role-1", "actor": "actor-1"}],
                    "relations": [],
                    "executor_constraints": [],
                    "coupling_mode": "independent",
                }
            ],
            "tasks": [
                {
                    "id": "task-1",
                    "description": "Execute selected step.",
                    "depends_on": [],
                    "context_id": "ctx-1",
                    "coupling_mode": "independent",
                    "timing": {
                        "earliest_start_offset_ms": 0,
                        "latest_start_offset_ms": None,
                        "completion_deadline_offset_ms": 30000,
                    },
                    "satisfaction": {
                        "expected_effect": "Complete bounded step.",
                        "basis": "execution-report",
                        "verifier": None,
                    },
                    "roles": [
                        {
                            "id": "r1",
                            "context_role": "role-1",
                            "resource_scope": "task",
                            "requirements": {
                                "capabilities": [{"contract": cap, "constraints": []}],
                                "resources": [
                                    {
                                        "kind": "compute",
                                        "units": 1,
                                        "allocation_mode": "divisible",
                                        "resource_class": "embodied.slots/v1",
                                    }
                                ],
                            },
                            "execution_intent": {
                                "operation": task_op,
                                "objective": "Execute bounded step.",
                                "parameters": params,
                            },
                        }
                    ],
                }
            ],
        }
        return MissionPlan.from_json(plan_doc)


class _MutableGroundingReader:
    """Allow tests to mutate simulated World State between deliberation and approval/replan."""

    def __init__(self, initial_status: str, initial_fresh: bool) -> None:
        """Store mutable passage status and freshness."""
        self.status = initial_status
        self.fresh = initial_fresh

    def capture(
        self,
        request_id: str,
        dialogue: tuple[DialogueTurn, ...],
        captured_at_ms: int,
    ) -> GroundingContextSnapshot:
        """Build a valid snapshot reflecting current `self.status` and `self.fresh`."""
        from mission.grounding_context import StateGroundingEvidence, dialogue_digest, evidence_id

        val: JSONObject = {
            "schema_version": PASSAGE_STATE_SCHEMA,
            "passage_id": "east_door",
            "status": self.status,
            "observer_entity_id": "dog-a",
            "source_node_id": "dog-a",
            "observed_at_ms": captured_at_ms - 10_000,
            "sample_age_ms": 10_000 if self.fresh else 950_000,
            "max_age_ms": 900_000,
            "localization_verified": False,
            "motion_authorized": False,
        }
        freshness = GroundingFreshness.FRESH if self.fresh else GroundingFreshness.STALE
        sanitized: JSONObject = {
            "object": {"class": "world", "object_type": "passage", "object_id": "east_door"},
            "semantic": "observed",
            "source": "node:dog-a",
            "channel_id": "passage",
            "payload_schema": PASSAGE_STATE_SCHEMA,
            "value": val,
            "source_observed_at_ms": captured_at_ms - 10_000,
            "received_at_ms": captured_at_ms - 10_000,
            "valid_for_ms": 900_000,
            "freshness": freshness.value,
            "confidence_millionths": 900_000,
            "source_epoch": "boot-1",
            "sequence": 1,
        }
        st = StateGroundingEvidence.from_json(
            {"evidence_id": evidence_id("state", sanitized), **sanitized}
        )
        return GroundingContextSnapshot.create(
            request_id=request_id,
            dialogue_digest=dialogue_digest(tuple(t.to_json() for t in dialogue)),
            captured_at_ms=captured_at_ms,
            state_evidence=(st,),
        )


class _NoopSubmitter:
    """Accept submitted MissionPlans in memory without network I/O."""

    def __init__(self) -> None:
        """Track submitted mission IDs."""
        self.submitted: list[str] = []

    def submit_plan(self, plan: MissionPlan) -> SubmissionReceipt:
        """Record submission and return an accepted receipt."""
        self.submitted.append(plan.mission.mission_id)
        return SubmissionReceipt(accepted=True, status_code=200, detail="Accepted")


def test_approval_guard_blocks_flipped_passage_and_episodic_loop_replans(tmp_path: Path) -> None:
    """Verify approval TOCTOU guard and two-episode Stale -> inspect -> navigate loop."""
    catalog = CanonicalCapabilityCatalog.from_json(
        json.loads(
            Path("scenarios/embodied-memory-loop-v0.1/capability-catalog.json").read_text(
                encoding="utf-8"
            )
        )
    )
    reader = _MutableGroundingReader(initial_status="open", initial_fresh=True)
    submitter = _NoopSubmitter()
    store = MissionRequestStore(tmp_path / "requests.sqlite3")
    engine = MissionRequestEngine(
        store=store,
        interpreter=_StubInterpreter(),
        planner=_AdaptiveStubPlanner(),
        controller=submitter,
        capability_catalog=catalog,
        approval_policy=ApprovalPolicy(rules=(ApprovalRule("nav", "mobility.navigate@v1"),)),
        grounding_reader=reader,
        verify_grounding_freshness_on_approval=True,
    )

    # 1. Approval TOCTOU guard: draft created while east_door=open, then flips to closed
    rec = engine.create("Go to meeting_room")
    assert rec.lifecycle is MissionRequestLifecycle.AWAITING_APPROVAL
    assert rec.draft_digest is not None
    reader.status = "closed"
    with pytest.raises(MissionRequestError, match="changed before approval"):
        engine.approve(rec.request_id, rec.draft_revision, rec.draft_digest)

    # 2. Episodic loop: Stale -> Episode 1 inspects -> write-back open -> Episode 2 navigates
    reader.status = "closed"
    reader.fresh = False

    def _on_inspect_complete(mission_id: str) -> JSONObject:
        """Simulate inspection write-back refreshing east_door to open."""
        assert mission_id in submitter.submitted
        reader.status = "open"
        reader.fresh = True
        return {"mission_id": mission_id, "status": "Completed"}

    coord = EmbodiedEpisodicCoordinator(engine, await_mission_completed=_on_inspect_complete)
    res = coord.run_goal("Go to meeting_room")
    assert res.exploration_triggered is True
    assert len(res.episodes) == 2
    ep1_op = res.episodes[0].plan.tasks[0].roles[0].execution.operation  # type: ignore[union-attr]
    ep2_intent = res.episodes[1].plan.tasks[0].roles[0].execution  # type: ignore[union-attr]
    assert f"{ep1_op.namespace}.{ep1_op.name}@{ep1_op.version}" == "passage.inspect@v1"
    assert dict(ep2_intent.parameters)["destination"] == "meeting_room"


class _DelayedMemoryTransport(_StaticTransport):
    """Inject a controllable delay on Memory catalog reads to exercise freeze-time rechecks."""

    def __init__(
        self,
        json_map: dict[str, JSONObject],
        bytes_map: dict[str, bytes],
        *,
        memory_delay_seconds: float = 0.0,
    ) -> None:
        """Initialize mapped responses and optional Memory read latency."""
        super().__init__(json_map, bytes_map)
        self.memory_delay_seconds = memory_delay_seconds

    def get_json(self, url: str, timeout_seconds: float) -> JSONObject:
        """Sleep before serving Memory catalog responses when delay is configured."""
        if "/v1/memories" in url and self.memory_delay_seconds > 0:
            time.sleep(self.memory_delay_seconds)
        return super().get_json(url, timeout_seconds)


def _passage_world_record(
    passage_id: str,
    *,
    status: str = "open",
    now_ms: int = 2_000_000,
    valid_for_ms: int = 100,
    max_age_ms: int = 900_000,
    sample_age_ms: int = 0,
    node_id: str = "dog-a",
) -> JSONObject:
    """Build one Controller World State passage record with explicit TTL and physical age."""
    return {
        "object": {"class": "world", "object_type": "passage", "object_id": passage_id},
        "semantic": "observed",
        "source": f"node:{node_id}",
        "channel_id": f"passage-{passage_id}",
        "stale": False,
        "value": {
            "payload_schema": PASSAGE_STATE_SCHEMA,
            "value": {
                "schema_version": PASSAGE_STATE_SCHEMA,
                "passage_id": passage_id,
                "status": status,
                "observer_entity_id": node_id,
                "source_node_id": node_id,
                "observed_at_ms": now_ms - sample_age_ms,
                "sample_age_ms": sample_age_ms,
                "max_age_ms": max_age_ms,
                "localization_verified": False,
                "motion_authorized": False,
            },
            "source_observed_at_ms": now_ms - sample_age_ms,
            "received_at_ms": now_ms,
            "valid_for_ms": valid_for_ms,
            "confidence_millionths": 900_000,
            "source_epoch": "boot-1",
            "sequence": 1,
        },
    }


def test_slow_memory_read_expires_short_ttl_passages_before_freeze_and_blocks_approval(
    tmp_path: Path,
) -> None:
    """Short-TTL passages must turn Stale after slow Memory reads and block approval."""
    topo_path = Path("scenarios/embodied-memory-loop-v0.1/scene-topology.json")
    now_ms = 2_000_000
    forty_valid_for_ttl: list[JSONValue] = [
        _passage_world_record(
            f"passage_{idx:02d}",
            now_ms=now_ms,
            valid_for_ms=100,
            max_age_ms=900_000,
        )
        for idx in range(40)
    ]
    transport = _DelayedMemoryTransport(
        {
            "http://controller.test/v1/state/records?object_class=world": {
                "schema": "roboguide.state-query/v0.1",
                "observed_at_ms": now_ms,
                "records": forty_valid_for_ttl,
            },
            "http://artifact.test/v1/memories?limit=64": {
                "schema": "roboguide.memory-catalog/v0.1",
                "memories": [],
            },
        },
        {},
        memory_delay_seconds=0.25,
    )
    reader = HttpMissionGroundingReader(
        "http://controller.test",
        "http://artifact.test",
        5.0,
        64,
        16,
        transport=transport,
        content_transport=transport,
        admitted_world_payload_schemas=frozenset({PASSAGE_STATE_SCHEMA}),
        scene_topology_path=topo_path,
        memory_query_limit=64,
    )
    turn = DialogueTurn(
        "t1",
        DialogueSpeaker.USER,
        DialogueTurnKind.INSTRUCTION,
        "Navigate to meeting_room",
        now_ms,
    )
    snap = reader.capture("req-slow-ttl", (turn,), now_ms)
    assert len(snap.state_evidence) == 40
    assert all(item.freshness is GroundingFreshness.STALE for item in snap.state_evidence)
    assert GroundingContextSnapshot.from_json(snap.to_json()) == snap

    # Also verify physical max_age_ms expiry during slow Memory read
    transport.json_map["http://controller.test/v1/state/records?object_class=world"] = {
        "schema": "roboguide.state-query/v0.1",
        "observed_at_ms": now_ms,
        "records": [
            _passage_world_record(
                f"passage_{idx:02d}",
                now_ms=now_ms,
                valid_for_ms=10_000,
                max_age_ms=100,
            )
            for idx in range(40)
        ],
    }
    snap_max_age = reader.capture("req-slow-max-age", (turn,), now_ms)
    assert len(snap_max_age.state_evidence) == 40
    assert all(item.freshness is GroundingFreshness.STALE for item in snap_max_age.state_evidence)

    # Approval recheck path uses the same HttpMissionGroundingReader and must reject expiry
    catalog = CanonicalCapabilityCatalog.from_json(
        json.loads(
            Path("scenarios/embodied-memory-loop-v0.1/capability-catalog.json").read_text(
                encoding="utf-8"
            )
        )
    )
    approval_transport = _DelayedMemoryTransport(
        {
            "http://controller.test/v1/state/records?object_class=world": {
                "schema": "roboguide.state-query/v0.1",
                "observed_at_ms": now_ms,
                "records": [
                    _passage_world_record(
                        "east_door",
                        status="open",
                        now_ms=now_ms,
                        valid_for_ms=300,
                        max_age_ms=900_000,
                    )
                ],
            },
            "http://artifact.test/v1/memories?limit=64": {
                "schema": "roboguide.memory-catalog/v0.1",
                "memories": [],
            },
        },
        {},
        memory_delay_seconds=0.0,
    )
    approval_reader = HttpMissionGroundingReader(
        "http://controller.test",
        "http://artifact.test",
        5.0,
        16,
        16,
        transport=approval_transport,
        content_transport=approval_transport,
        admitted_world_payload_schemas=frozenset({PASSAGE_STATE_SCHEMA}),
        scene_topology_path=topo_path,
        memory_query_limit=64,
    )
    submitter = _NoopSubmitter()
    engine = MissionRequestEngine(
        store=MissionRequestStore(tmp_path / "approval-ttl.sqlite3"),
        interpreter=_StubInterpreter(),
        planner=_AdaptiveStubPlanner(),
        controller=submitter,
        capability_catalog=catalog,
        approval_policy=ApprovalPolicy(rules=(ApprovalRule("nav", "mobility.navigate@v1"),)),
        grounding_reader=approval_reader,
        verify_grounding_freshness_on_approval=True,
    )
    rec = engine.create("Go to meeting_room")
    assert rec.lifecycle is MissionRequestLifecycle.AWAITING_APPROVAL
    assert rec.draft_digest is not None
    approval_transport.memory_delay_seconds = 0.6
    with pytest.raises(MissionRequestError, match="expired before approval"):
        engine.approve(rec.request_id, rec.draft_revision, rec.draft_digest)
    assert submitter.submitted == []


def test_coordinator_respects_approval_policy_for_inspection_drafts(tmp_path: Path) -> None:
    """Coordinator must never self-approve policy-gated AwaitingApproval inspection drafts."""
    catalog = CanonicalCapabilityCatalog.from_json(
        json.loads(
            Path("scenarios/embodied-memory-loop-v0.1/capability-catalog.json").read_text(
                encoding="utf-8"
            )
        )
    )
    reader = _MutableGroundingReader(initial_status="closed", initial_fresh=False)
    submitter = _NoopSubmitter()
    engine = MissionRequestEngine(
        store=MissionRequestStore(tmp_path / "inspect-policy.sqlite3"),
        interpreter=_StubInterpreter(),
        planner=_AdaptiveStubPlanner(),
        controller=submitter,
        capability_catalog=catalog,
        approval_policy=ApprovalPolicy(rules=(ApprovalRule("inspect-gate", "passage.inspect@v1"),)),
        grounding_reader=reader,
        verify_grounding_freshness_on_approval=True,
    )
    awaited: list[str] = []

    def _unexpected_await(mission_id: str) -> JSONObject:
        """Fail if an unapproved inspection mission is ever awaited."""
        awaited.append(mission_id)
        return {"mission_id": mission_id, "status": "Completed"}

    coord = EmbodiedEpisodicCoordinator(engine, await_mission_completed=_unexpected_await)
    res = coord.run_goal("Go to meeting_room")
    assert res.exploration_triggered is False
    assert len(res.episodes) == 1
    assert res.final_record.lifecycle is MissionRequestLifecycle.AWAITING_APPROVAL
    assert submitter.submitted == []
    assert awaited == []


def test_briefing_40_passages_respects_6000_char_cap_and_prunes_structured_fields() -> None:
    """Forty passage observations must stay within 6,000 serialized chars with consistent maps."""
    topo_path = Path("scenarios/embodied-memory-loop-v0.1/scene-topology.json")
    now_ms = 2_000_000
    failure_doc: JSONObject = {
        "schema_version": FAILURE_EPISODE_SCHEMA,
        "memory_id": "failure-north_ramp-wheeled",
        "episode_id": "ep1",
        "region_id": "north_ramp",
        "passage_id": "north_ramp_passage",
        "operation_contract": "mobility.navigate@v1",
        "executor_entity_id": "rover-b",
        "robot_kind": "wheeled",
        "failure_category": "terrain_slip",
        "summary": "slip on incline",
        "source_mission_id": "m-prev",
        "source_task_id": "t-prev",
        "recorded_at_ms": now_ms - 300_000,
    }
    raw_f = canonical_embodied_bytes(failure_doc)
    m_f, hd_f = _manifest_for(
        "failure-north_ramp-wheeled",
        "r1",
        "experience",
        FAILURE_EPISODE_SCHEMA,
        raw_f,
        now_ms - 300_000,
    )
    transport = _StaticTransport(
        {
            "http://controller.test/v1/state/records?object_class=world": {
                "schema": "roboguide.state-query/v0.1",
                "observed_at_ms": now_ms,
                "records": [
                    _passage_world_record(
                        f"passage_{idx:02d}",
                        status="open" if idx % 2 == 0 else "closed",
                        now_ms=now_ms,
                        valid_for_ms=60_000,
                        max_age_ms=900_000,
                    )
                    for idx in range(40)
                ],
            },
            "http://artifact.test/v1/memories?limit=64": {
                "schema": "roboguide.memory-catalog/v0.1",
                "memories": [m_f],
            },
        },
        {f"http://artifact.test/v1/artifacts/{hd_f}": raw_f},
    )
    reader = HttpMissionGroundingReader(
        "http://controller.test",
        "http://artifact.test",
        5.0,
        64,
        16,
        transport=transport,
        content_transport=transport,
        admitted_world_payload_schemas=frozenset({PASSAGE_STATE_SCHEMA}),
        admitted_memory_content_schemas=frozenset({FAILURE_EPISODE_SCHEMA}),
        scene_topology_path=topo_path,
        memory_query_limit=64,
    )
    snap = reader.capture(
        "req-40-brief",
        (
            DialogueTurn(
                "t1",
                DialogueSpeaker.USER,
                DialogueTurnKind.INSTRUCTION,
                "Navigate to meeting_room",
                now_ms,
            ),
        ),
        now_ms,
    )
    assert len(snap.state_evidence) == 40
    briefing = build_memory_briefing(snap)
    encoded = json.dumps(briefing.to_json(), ensure_ascii=False, sort_keys=True)
    assert len(encoded) <= 6000
    assert 0 < len(briefing.passage_summaries) < 40
    assert any(line.startswith("[Truncated]") for line in briefing.summary_lines)
    brief_text = "\n".join(briefing.summary_lines)
    assert "[FailureEpisodes]" in brief_text and "terrain_slip" in brief_text
    assert any(line.startswith("  route ") for line in briefing.summary_lines)
    for pid in briefing.passage_summaries:
        assert any(line.startswith(f"  {pid}: ") for line in briefing.summary_lines)
    for short_ref in briefing.short_ref_map:
        assert short_ref in brief_text

    tight = build_memory_briefing(snap, max_chars=260)
    tight_encoded = json.dumps(tight.to_json(), ensure_ascii=False, sort_keys=True)
    assert len(tight_encoded) <= 260


def test_passage_without_controller_clock_is_stale() -> None:
    """A State response without Controller observed_at_ms cannot certify passage freshness."""
    now_ms = 2_000_000
    transport = _StaticTransport(
        {
            "http://controller.test/v1/state/records?object_class=world": {
                "schema": "roboguide.state-query/v0.1",
                "records": [
                    _passage_world_record(
                        "east_door", now_ms=now_ms, valid_for_ms=60_000, max_age_ms=900_000
                    )
                ],
            },
            "http://artifact.test/v1/memories?limit=64": {
                "schema": "roboguide.memory-catalog/v0.1",
                "memories": [],
            },
        },
        {},
    )
    reader = HttpMissionGroundingReader(
        "http://controller.test",
        "http://artifact.test",
        5.0,
        16,
        16,
        transport=transport,
        content_transport=transport,
        admitted_world_payload_schemas=frozenset({PASSAGE_STATE_SCHEMA}),
        memory_query_limit=64,
    )
    turn = DialogueTurn(
        "t1", DialogueSpeaker.USER, DialogueTurnKind.INSTRUCTION, "Go to meeting_room", now_ms
    )
    snap = reader.capture("req-no-clock", (turn,), now_ms)
    assert len(snap.state_evidence) == 1
    assert snap.state_evidence[0].freshness is GroundingFreshness.STALE


def test_newly_fresh_conflict_blocks_approval_and_preserves_both_sources(tmp_path: Path) -> None:
    """A skewed inspection clock must not hide a newly fresh opposing observation at approval."""
    now = 2_000_000
    opened = _passage_world_record(
        "east_door",
        status="open",
        node_id="dog-a",
        sample_age_ms=15_000,
        valid_for_ms=90_000,
    )
    envelope = cast(JSONObject, opened["value"])
    value = cast(JSONObject, envelope["value"])
    value.update(reason="active_inspection", observed_at_ms=now + 45_000)
    envelope["source_observed_at_ms"] = value["observed_at_ms"]
    closed = _passage_world_record(
        "east_door",
        status="closed",
        node_id="dog-b",
        sample_age_ms=100,
        valid_for_ms=90_000,
    )
    closed["stale"] = True
    response: JSONObject = {
        "schema": "roboguide.state-query/v0.1",
        "observed_at_ms": now,
        "records": [opened, closed],
    }
    transport = _StaticTransport(
        {
            "http://controller.test/v1/state/records?object_class=world": response,
            "http://artifact.test/v1/memories": {
                "schema": "roboguide.memory-catalog/v0.1",
                "memories": [],
            },
        },
        {},
    )
    reader = HttpMissionGroundingReader(
        "http://controller.test",
        "http://artifact.test",
        5,
        16,
        16,
        transport=transport,
        admitted_world_payload_schemas=frozenset({PASSAGE_STATE_SCHEMA}),
    )
    catalog = CanonicalCapabilityCatalog.from_json(
        json.loads(Path("scenarios/embodied-memory-loop-v0.1/capability-catalog.json").read_text())
    )
    submitter = _NoopSubmitter()
    engine = MissionRequestEngine(
        store=MissionRequestStore(tmp_path / "requests.sqlite3"),
        interpreter=_StubInterpreter(),
        planner=_AdaptiveStubPlanner(),
        controller=submitter,
        capability_catalog=catalog,
        approval_policy=ApprovalPolicy(rules=(ApprovalRule("nav", "mobility.navigate@v1"),)),
        grounding_reader=reader,
        verify_grounding_freshness_on_approval=True,
    )
    draft = engine.create("Go to meeting_room")
    assert draft.lifecycle is MissionRequestLifecycle.AWAITING_APPROVAL
    assert draft.draft_digest is not None
    closed["stale"] = False
    cast(JSONObject, closed["value"])["sequence"] = 2
    with pytest.raises(MissionRequestError):
        engine.approve(draft.request_id, draft.draft_revision, draft.draft_digest)
    assert submitter.submitted == []
    assert engine.get(draft.request_id).lifecycle is MissionRequestLifecycle.AWAITING_APPROVAL
    briefing = build_memory_briefing(reader.capture(draft.request_id, draft.dialogue, now))
    summary = cast(JSONObject, briefing.passage_summaries["east_door"])
    assert summary["conflict"] is True
    assert len(cast(list[JSONValue], summary["refs"])) == 2
    assert "15s" in " ".join(briefing.summary_lines)
