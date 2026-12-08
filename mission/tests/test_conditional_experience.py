"""Boundary tests for conditional experience hydration, attribution and causal supersession."""

import json
from pathlib import Path
from typing import cast

import pytest
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from mission.embodied_evidence import (
    FAILURE_EPISODE_V2_SCHEMA,
    PASSAGE_STATE_SCHEMA,
    canonical_embodied_bytes,
)
from mission.grounding_context import SCOPED_GROUNDING_SCHEMA, GroundingContextSnapshot
from mission.grounding_reader import HttpMissionGroundingReader
from mission.memory_briefing import build_memory_briefing
from mission.models import JSONObject, JSONValue
from test_embodied_memory_loop import _manifest_for, _passage_world_record, _StaticTransport
from test_submission_intent_schema import request_registry

WORLD = "sha256:" + "1" * 64


def capture(
    *,
    visibility: str = "exchangeable",
    scope: str = "global",
    provider: str = "embodied-store",
    field: str = "",
    value: object = None,
    reason: str = "restriction_cleared",
    stale: bool = False,
    bound: bool = True,
) -> tuple[GroundingContextSnapshot, HttpMissionGroundingReader]:
    """Run the real reader against byte-exact responses with independently varied bindings."""
    doc: JSONObject = dict(
        schema_version=FAILURE_EPISODE_V2_SCHEMA,
        memory_id="failure",
        episode_id="e",
        scene_id="outer-warehouse",
        world_digest=WORLD,
        region_id="pickup",
        passage_id="near_door",
        operation_contract="object.relocate@v1",
        executor_entity_id="a",
        robot_kind="wheeled",
        failure_category="payload_constraint",
        summary="Loaded cargo refused",
        source_mission_id="mission-src",
        source_task_id="task-src",
        source_execution_id="exec-src",
        recorded_at_ms=9000000000000,
        motion_authorized=False,
        localization_verified=False,
        applicable_conditions={"cargo_loaded": True},
    )
    if field:
        doc[field] = cast("JSONValue", value)
    raw = canonical_embodied_bytes(doc)
    manifest, digest = _manifest_for(
        "failure", "r1", "experience", FAILURE_EPISODE_V2_SCHEMA, raw, 9000000000000
    )
    manifest.update(visibility=visibility, scope={"kind": scope}, provider_id=provider)
    state = _passage_world_record("near_door", valid_for_ms=60000)
    state["stale"] = stale
    payload = cast(JSONObject, cast(JSONObject, state["value"])["value"])
    payload.update(reason=reason, artifact_digest="sha256:" + digest if bound else None)
    transport = _StaticTransport(
        {
            "http://ctrl/v1/state/records?object_class=world": {
                "schema": "roboguide.state-query/v0.1",
                "records": [state],
                "observed_at_ms": 2000000,
            },
            "http://art/v1/memories": {
                "schema": "roboguide.memory-catalog/v0.1",
                "memories": [manifest],
            },
        },
        {"http://art/v1/artifacts/" + digest: raw},
    )
    reader = HttpMissionGroundingReader(
        "http://ctrl",
        "http://art",
        3,
        4,
        4,
        transport=transport,
        content_transport=transport,
        scene_topology_path=Path("scenarios/crate-experience-loop-v0.1/scene-topology.json"),
        expected_world_digest=WORLD,
        admitted_memory_providers=frozenset({"embodied-store"}),
        admitted_world_payload_schemas=frozenset({PASSAGE_STATE_SCHEMA}),
        admitted_memory_content_schemas=frozenset({FAILURE_EPISODE_V2_SCHEMA}),
    )
    return reader.capture("req", (), 2000000), reader


@pytest.mark.parametrize(
    ("scope", "visibility", "provider", "expected"),
    [
        ("local", "exchangeable", "embodied-store", "scope_not_global"),
        ("global", "private", "embodied-store", "visibility_not_exchangeable"),
        ("global", "exchangeable", "other", "provider_not_admitted"),
    ],
)
def test_prefetch_exclusions(scope: str, visibility: str, provider: str, expected: str) -> None:
    """Excluded selectors are visible to audit and generate zero body requests."""
    snap, reader = capture(scope=scope, visibility=visibility, provider=provider)
    assert not snap.memory_evidence and reader.last_metrics.body_requests == 0
    assert [(g.code, g.detail) for g in snap.gaps] == [
        ("memory_candidate_excluded", f"failure@r1: {expected}")
    ]


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("world_digest", "sha256:" + "2" * 64),
        ("scene_id", "other"),
        ("source_task_id", "alien"),
        ("source_execution_id", "alien"),
        ("source_mission_id", "alien"),
        ("motion_authorized", True),
        ("applicable_conditions", {"cargo": []}),
    ],
)
def test_reject_wrong_binding_or_contract(field: str, bad: object) -> None:
    """Digest verification cannot promote a foreign, misattributed or malformed prior."""
    snap, reader = capture(field=field, value=bad)
    assert reader.last_metrics.body_requests == 1 and snap.gaps
    assert all(i.content is None for i in snap.memory_evidence)


@pytest.mark.parametrize(
    ("reason", "stale", "bound", "superseded"),
    [
        ("restriction_cleared", False, True, True),
        ("restriction_cleared", True, True, False),
        ("ordinary_open", False, True, False),
        ("restriction_cleared", False, False, False),
    ],
)
def test_recovery_requires_qualified_causal_observation(
    reason: str, stale: bool, bound: bool, superseded: bool
) -> None:
    """Publisher clock skew, stale evidence and geometry alone cannot clear the prior."""
    snap, _ = capture(reason=reason, stale=stale, bound=bound)
    assert snap.schema_version == SCOPED_GROUNDING_SCHEMA
    schema = json.loads(
        Path("contracts/mission/grounding-context-v0.7/grounding-context.schema.json").read_text()
    )
    Draft202012Validator(schema, registry=request_registry()).validate(snap.to_json())
    assert GroundingContextSnapshot.from_json(snap.to_json()) == snap
    brief = build_memory_briefing(snap)
    (summary,) = brief.failure_summaries.values()
    assert isinstance(summary, dict) and summary["superseded"] is superseded
    if superseded:
        assert str(summary["superseded_by_ref"]) in brief.short_ref_map
    assert (
        len(json.dumps(build_memory_briefing(snap, max_chars=400).to_json(), ensure_ascii=False))
        <= 400
    )


def test_approval_requires_continued_load_clearance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A still-open door losing its specific load clearance cannot authorize the held draft."""
    from mission.approval import ApprovalPolicy, ApprovalRule
    from mission.capability_catalog import CanonicalCapabilityCatalog
    from mission.request_engine import MissionRequestEngine
    from mission.request_record import MissionRequestError
    from mission.request_store import MissionRequestStore
    from test_embodied_memory_loop import _AdaptiveStubPlanner, _NoopSubmitter, _StubInterpreter

    _, reader = capture()
    _, current = capture(reason="ordinary_open")
    catalog = CanonicalCapabilityCatalog.from_json(
        json.loads(Path("scenarios/embodied-memory-loop-v0.1/capability-catalog.json").read_text())
    )
    submitter = _NoopSubmitter()
    engine = MissionRequestEngine(
        store=MissionRequestStore(tmp_path / "approvals.sqlite"),
        interpreter=_StubInterpreter(),
        planner=_AdaptiveStubPlanner(),
        controller=submitter,
        capability_catalog=catalog,
        approval_policy=ApprovalPolicy(rules=(ApprovalRule("nav", "mobility.navigate@v1"),)),
        grounding_reader=reader,
        verify_grounding_freshness_on_approval=True,
    )
    draft = engine.create("Deliver the crate")
    assert draft.draft_digest is not None
    monkeypatch.setattr(reader, "capture", current.capture)
    with pytest.raises(MissionRequestError, match="clearance changed"):
        engine.approve(draft.request_id, draft.draft_revision, draft.draft_digest)
    assert submitter.submitted == []
