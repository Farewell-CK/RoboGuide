"""Regression cases for bounded retrieval, passage decisions and request retries."""

import json
from pathlib import Path
from typing import cast

import pytest
from mission.approval import ApprovalPolicy
from mission.capability_catalog import CanonicalCapabilityCatalog
from mission.embodied_evidence import (
    FAILURE_EPISODE_SCHEMA,
    FAILURE_EPISODE_V2_SCHEMA,
    PASSAGE_STATE_SCHEMA,
    canonical_embodied_bytes,
)
from mission.failure_index import FailureDeadline
from mission.grounding_context import GroundingContextSnapshot
from mission.grounding_reader import HttpMissionGroundingReader
from mission.intent import GroundedIntent
from mission.memory_briefing import build_memory_briefing
from mission.models import JSONObject, JSONValue, MissionPlan
from mission.passage_planning import (
    PassagePlanningBlocked,
    PassageScope,
    PassageTask,
    select_passage_route,
)
from mission.request_engine import MissionRequestEngine
from mission.request_record import MissionRequestLifecycle
from mission.request_store import MissionRequestStore
from test_embodied_memory_loop import (
    _AdaptiveStubPlanner,
    _manifest_for,
    _NoopSubmitter,
    _passage_world_record,
    _StaticTransport,
    _StubInterpreter,
)

SCENE = Path("scenarios/crate-experience-loop-v0.1")
WORLD = "sha256:" + "1" * 64


def reader_for(
    history: list[JSONObject],
    states: list[JSONObject],
    *,
    query_limit: int | None = None,
    scene: Path = SCENE,
    unauthorized_noise: bool = False,
    schema: str = FAILURE_EPISODE_V2_SCHEMA,
    scope: PassageScope | None = None,
    deadlines: tuple[FailureDeadline, ...] = (),
    max_gaps: int = 32,
    fixture: list[_StaticTransport] | None = None,
) -> HttpMissionGroundingReader:
    """Expose per-entry selectors, canonical bodies and a separate World response."""
    manifests: list[JSONValue] = []
    bodies: dict[str, bytes] = {}
    for index, fields in enumerate(history):
        memory_id = f"failure-{index}"
        content: JSONObject = dict(
            schema_version=schema,
            memory_id=memory_id,
            episode_id=f"episode-{index}",
            region_id="pickup",
            passage_id="near_door",
            scene_id="outer-warehouse",
            world_digest=WORLD,
            operation_contract="object.relocate@v1",
            executor_entity_id="carrier-a",
            robot_kind="wheeled",
            failure_category="payload_constraint",
            summary="Loaded crate refused",
            recorded_at_ms=1000 + index,
            source_execution_id=f"exec-{index}",
            source_mission_id="mission-src",
            source_task_id="task-src",
            motion_authorized=False,
            localization_verified=False,
            applicable_conditions={"cargo_loaded": True, "refusal_code": "LOADED_CRATE_REFUSED"},
        )
        if schema == FAILURE_EPISODE_SCHEMA:
            for key in (
                "scene_id",
                "world_digest",
                "source_execution_id",
                "motion_authorized",
                "localization_verified",
                "applicable_conditions",
            ):
                del content[key]
            content["failure_category"] = "passage_blocked"
        content.update(fields)
        raw = canonical_embodied_bytes(content)
        manifest, digest = _manifest_for(memory_id, "r1", "experience", schema, raw, 1000 + index)
        manifest["source_execution_id"] = f"exec-{index}"
        if unauthorized_noise and index:
            manifest["provider_id"] = "outside"
        manifests.append(manifest)
        bodies["http://art/v1/artifacts/" + digest] = raw
    url = "http://art/v1/memories"
    if query_limit is not None:
        url += f"?limit={query_limit}"
    transport = _StaticTransport(
        {
            "http://ctrl/v1/state/records?object_class=world": {
                "schema": "roboguide.state-query/v0.1",
                "observed_at_ms": 2000000,
                "records": cast(list[JSONValue], states),
            },
            url: {
                "schema": "roboguide.memory-catalog/v0.1",
                "memories": manifests,
            },
        },
        bodies,
    )
    if fixture is not None:
        fixture.append(transport)
    return HttpMissionGroundingReader(
        "http://ctrl",
        "http://art",
        5,
        32,
        32,
        memory_query_limit=query_limit,
        passage_scope=scope,
        failure_deadlines=deadlines,
        max_gaps=max_gaps,
        transport=transport,
        content_transport=transport,
        admitted_world_payload_schemas=frozenset({PASSAGE_STATE_SCHEMA}),
        admitted_memory_content_schemas=frozenset({schema}),
        admitted_memory_providers=frozenset({"embodied-store"}),
        expected_world_digest=WORLD,
        scene_topology_path=scene / "scene-topology.json",
    )


def test_excluded_bodies_release_slots() -> None:
    """The 33rd candidate must survive 32 newer foreign exclusions within the scan budget."""
    reader = reader_for([{}] + [{"scene_id": "elsewhere"} for _ in range(32)], [])
    snapshot = reader.capture("req", (), 2000000)
    assert [row.memory_id for row in snapshot.memory_evidence] == ["failure-0"]
    assert reader.last_metrics.body_requests == 33
    assert reader.last_metrics.excluded_candidates_count == 32


def choose(reader: HttpMissionGroundingReader, cargo: bool | None = True) -> str:
    """Plan the declared pickup-to-loading leg using the full verified snapshot."""
    snapshot = reader.capture("req", (), 2_000_000)
    task = PassageTask("object.relocate@v1", "wheeled", cargo)
    return select_passage_route(snapshot, task, origin="pickup", destination="loading").route_id


@pytest.mark.parametrize("status", ["blocked", "closed"])
def test_current_observation_excludes_short_route(status: str) -> None:
    """Fresh blocking evidence wins even with no Memory and another fresh open report."""
    closed = _passage_world_record("near_door", status=status, valid_for_ms=60000)
    opened = _passage_world_record("near_door", node_id="b", valid_for_ms=60000)
    assert choose(reader_for([], [closed])) == "detour"
    assert choose(reader_for([], [closed, opened])) == "detour"
    closed["stale"] = True
    assert choose(reader_for([], [closed, opened])) == "short"


def test_same_prior_across_load_states() -> None:
    """A missing trip observation cannot convert a loaded refusal into empty permission."""
    reader = reader_for([{}], [_passage_world_record("near_door", valid_for_ms=60000)])
    assert choose(reader, True) == "detour"
    assert choose(reader, False) == "short"
    with pytest.raises(PassagePlanningBlocked, match="passage_conditions_unknown"):
        choose(reader, None)
    with pytest.raises(PassagePlanningBlocked, match="passage_conditions_unknown"):
        choose(reader_for([{"applicable_conditions": {"cargo_loaded": 1}}], []))
    with pytest.raises(PassagePlanningBlocked, match="passage_conditions_unknown"):
        choose(reader_for([{"applicable_conditions": {"cargo_loaded": True, "size": "large"}}], []))


def test_display_limit_cannot_change_route() -> None:
    """Eight newer unrelated entries cannot remove the relevant refusal from planning."""
    reader = reader_for(
        [{}]
        + [
            {"operation_contract": "mobility.navigate@v1", "passage_id": "far_door"}
            for _ in range(8)
        ],
        [],
    )
    assert choose(reader) == "detour"
    assert reader.last_metrics.body_requests == 9


def test_replacement_budget_is_bounded_even_if_gap_collection_overflows() -> None:
    """Explicit coverage loss holds the draft even after many valid isolation exclusions."""
    reader = reader_for([{}] + [{"scene_id": "elsewhere"} for _ in range(100)], [])
    with pytest.raises(PassagePlanningBlocked, match="passage_evidence_incomplete"):
        choose(reader)
    assert reader.last_metrics.body_requests == 64


def test_only_exact_prior_can_be_cleared() -> None:
    """Clearance of one episode must not implicitly override an unrelated original receipt."""
    original = reader_for([{}], []).capture("req", (), 2_000_000)
    artifact = original.memory_evidence[0].artifact
    assert artifact
    opened = _passage_world_record("near_door", valid_for_ms=60000)
    payload = cast(JSONObject, cast(JSONObject, opened["value"])["value"])
    payload.update(reason="restriction_cleared", artifact_digest=artifact["content_digest"])
    assert choose(reader_for([{}], [opened])) == "short"
    assert choose(reader_for([{}, {}], [opened])) == "detour"
    assert (
        choose(
            reader_for(
                [{}],
                [
                    opened,
                    _passage_world_record(
                        "near_door", status="closed", node_id="b", valid_for_ms=60000
                    ),
                ],
            )
        )
        == "detour"
    )


def test_no_eligible_route() -> None:
    """Two ineligible paths report a stable planning issue without an empty minimum."""
    with pytest.raises(PassagePlanningBlocked, match="no_eligible_passage_route"):
        choose(reader_for([{}, {"passage_id": "far_door"}], []))


def test_newer_geometric_open_cannot_reuse_an_older_clearance() -> None:
    """The route and briefing must agree on the selected fresh report across channels."""
    original = reader_for([{}], []).capture("req", (), 2_000_000)
    artifact = original.memory_evidence[0].artifact
    assert artifact
    older = _passage_world_record("near_door", sample_age_ms=500, valid_for_ms=60000)
    payload = cast(JSONObject, cast(JSONObject, older["value"])["value"])
    payload.update(reason="restriction_cleared", artifact_digest=artifact["content_digest"])
    latest = _passage_world_record("near_door", node_id="b", valid_for_ms=60000)
    reader = reader_for([{}], [latest, older])
    brief = build_memory_briefing(reader.capture("req", (), 2_000_000))
    row = next(iter(brief.failure_summaries.values()))
    assert isinstance(row, dict) and row["superseded"] is False
    assert choose(reader) == "detour"


def test_rejected_candidate_after_many_exclusions_holds_route() -> None:
    """The audit bound cannot hide a rejected candidate behind unrelated exclusions."""
    history: list[JSONObject] = [{"source_execution_id": "other-attempt"}]
    history.extend({"scene_id": "elsewhere"} for _ in range(48))
    with pytest.raises(PassagePlanningBlocked, match="passage_evidence_incomplete"):
        choose(reader_for(history, []))


def test_explicit_retry_recaptures_before_drafting(tmp_path: Path) -> None:
    """A held Request needs an explicit retry and new evidence before a draft can exist."""

    class PassagePlanner(_AdaptiveStubPlanner):
        """Use the passage precondition before emitting the fixture navigation draft."""

        def plan(
            self,
            mission_id: str,
            grounded_intent: GroundedIntent,
            capability_catalog: CanonicalCapabilityCatalog,
            grounding_context: GroundingContextSnapshot,
        ) -> MissionPlan:
            """Hold when both routes are currently unavailable."""
            select_passage_route(
                grounding_context,
                PassageTask("mobility.navigate@v1", "wheeled", False),
                origin="pickup",
                destination="loading",
            )
            return super().plan(mission_id, grounded_intent, capability_catalog, grounding_context)

    states = [
        _passage_world_record(pid, status="closed", valid_for_ms=60000)
        for pid in ("near_door", "far_door")
    ]
    reader = reader_for([], states)
    submitter = _NoopSubmitter()
    catalog = Path("scenarios/embodied-memory-loop-v0.1/capability-catalog.json")
    engine = MissionRequestEngine(
        store=MissionRequestStore(tmp_path / "requests.sqlite3"),
        interpreter=_StubInterpreter(),
        planner=PassagePlanner(),
        controller=submitter,
        capability_catalog=CanonicalCapabilityCatalog.from_json(json.loads(catalog.read_bytes())),
        approval_policy=ApprovalPolicy(rules=()),
        grounding_reader=reader,
    )
    held = engine.create("Go to meeting_room", submission_mode="draft_only")
    assert held.lifecycle is MissionRequestLifecycle.BLOCKED
    assert held.issues == ("no_eligible_passage_route",)
    assert held.plan is None and held.draft_digest is None and not submitter.submitted
    states[0] = _passage_world_record("near_door", valid_for_ms=60000)
    retry = engine.retry(held.request_id)
    assert retry.lifecycle is MissionRequestLifecycle.AWAITING_EXECUTION
    assert retry.plan and retry.grounding_context != held.grounding_context
    assert not submitter.submitted


@pytest.mark.parametrize("count", [1, 10, 100, 1000])
@pytest.mark.parametrize("noise", ["foreign", "other_operation", "unauthorized"])
def test_oldest_refusal_with_growing_catalog(count: int, noise: str) -> None:
    """Separate correct detours from holds and bound Artifact reads at each catalog size."""
    fields: JSONObject = {}
    if noise == "foreign":
        fields["scene_id"] = "elsewhere"
    if noise == "other_operation":
        fields.update(operation_contract="mobility.navigate@v1", passage_id="far_door")
    reader = reader_for(
        [{}] + [fields] * (count - 1), [], unauthorized_noise=noise == "unauthorized"
    )
    if noise == "unauthorized":
        assert choose(reader) == "detour"
        assert reader.last_metrics.excluded_candidates_count == count - 1
        assert reader.last_metrics.body_requests == 1
    elif count <= 32:
        assert choose(reader) == "detour"
        assert reader.last_metrics.body_requests == count
    else:
        with pytest.raises(PassagePlanningBlocked, match="passage_evidence_incomplete"):
            choose(reader)
        assert reader.last_metrics.body_requests == (64 if noise == "foreign" else 32)


def test_full_catalog_page_requires_more_evidence() -> None:
    """The catalog omits a continuation indicator, so a full limited page is inconclusive."""
    with pytest.raises(PassagePlanningBlocked, match="passage_evidence_incomplete"):
        choose(reader_for([{"scene_id": "elsewhere"}], [], query_limit=1))
    assert choose(reader_for([{}], [], query_limit=2)) == "detour"


def test_legacy_only_failure_admission_holds_on_unread_prior() -> None:
    """An applicable legacy refusal beyond the verified window still prevents dispatch."""
    assert choose(reader_for([{}], [], schema=FAILURE_EPISODE_SCHEMA)) == "detour"
    history: list[JSONObject] = [{}] + [{"operation_contract": "mobility.navigate@v1"}] * 32
    reader = reader_for(history, [], schema=FAILURE_EPISODE_SCHEMA)
    with pytest.raises(PassagePlanningBlocked, match="passage_evidence_incomplete"):
        choose(reader)
    assert reader.last_metrics.body_requests == 32


LOADED = PassageScope(PassageTask("object.relocate@v1", "wheeled", True), "pickup", "loading")


@pytest.mark.parametrize("size", [1, 10, 100, 1000])
def test_index_keeps_only_relevant_verified_failure(size: int) -> None:
    """Incremental verification narrows a mixed catalog while retaining original binding."""
    noise: list[JSONObject] = [
        {"scene_id": "elsewhere"},
        {"world_digest": "sha256:" + "2" * 64},
        {"operation_contract": "mobility.navigate@v1"},
        {"robot_kind": "drone"},
        {"passage_id": "service_door"},
        {"applicable_conditions": {"cargo_loaded": False}},
    ]
    reader = reader_for([{}] + [noise[i % 6] for i in range(size - 1)], [], scope=LOADED)
    pending = size
    while pending:
        step = reader.refresh_failure_index(max_bodies=64)
        assert step.body_requests == min(64, pending)
        assert step.pending_candidates < pending
        pending = step.pending_candidates
    assert reader.refresh_failure_index().body_requests == 0
    assert choose(reader) == "detour"
    assert reader.last_metrics.body_requests == 1
    assert reader.last_metrics.index_hits == size
    assert reader.last_metrics.excluded_candidates_count == size - 1
    with pytest.raises(PassagePlanningBlocked, match="scope_mismatch"):
        choose(reader, False)


def test_cached_identity_never_bypasses_authorization_or_provenance() -> None:
    """Revalidate selected bytes and reject new provenance even for previously excluded digests."""
    fixture: list[_StaticTransport] = []
    reader = reader_for([{}, {"scene_id": "other"}], [], scope=LOADED, fixture=fixture)
    assert reader.refresh_failure_index().body_requests == 2
    t = fixture[0]
    visible, foreign = cast(list[JSONObject], t.json_map["http://art/v1/memories"]["memories"])
    visible["visibility"] = "private"
    foreign["provider_id"] = "unknown"
    assert choose(reader) == "short" and reader.last_metrics.body_requests == 0
    assert reader.refresh_failure_index().body_requests == 0
    foreign["provider_id"] = "embodied-store"
    foreign["source_execution_id"] = "rebound"
    with pytest.raises(PassagePlanningBlocked, match="incomplete"):
        choose(reader)
    assert reader.last_metrics.body_requests == 1
    foreign["source_execution_id"] = "exec-1"
    visible["visibility"] = "exchangeable"
    for key in t.bytes_map:
        t.bytes_map[key] = b"corrupt"
    with pytest.raises(PassagePlanningBlocked, match="incomplete"):
        choose(reader)
    assert reader.last_metrics.body_requests == 1


def test_group_preserves_uncleared_siblings_and_member_audit() -> None:
    """A clearance splits only its own digest from an otherwise equivalent group."""
    states: list[JSONObject] = []
    reader = reader_for([{} for _ in range(100)], states, scope=LOADED)
    assert reader.refresh_failure_index(max_bodies=64).pending_candidates == 36
    assert reader.refresh_failure_index(max_bodies=64).pending_candidates == 0
    snap = reader.capture("req", (), 2_000_000)
    assert len(snap.memory_evidence) == reader.last_metrics.body_requests == 1
    assert reader.last_metrics.grouped_candidates == 99
    ((ref, members),) = reader.last_metrics.failure_groups
    assert ref == snap.memory_evidence[0].evidence_id and len(set(members)) == 100
    brief = build_memory_briefing(snap)
    assert cast(JSONObject, next(iter(brief.failure_summaries.values())))["receipt_count"] == 100
    assert len(json.dumps(brief.to_json())) <= 6000
    opened = _passage_world_record("near_door", valid_for_ms=60000)
    payload = cast(JSONObject, cast(JSONObject, opened["value"])["value"])
    payload.update(reason="restriction_cleared", artifact_digest=members[0])
    states.append(opened)
    assert choose(reader) == "detour"
    assert reader.last_metrics.body_requests == 2
    assert members[0] not in reader.last_metrics.failure_groups[0][1]
    assert reader.last_metrics.grouped_candidates == 98
    brief = build_memory_briefing(reader.capture("req", (), 2_000_000))
    assert {cast(JSONObject, row)["phase"] for row in brief.failure_summaries.values()} == {
        "active",
        "superseded",
    }


def test_expiry_uses_assigned_deadlines_and_never_authorizes_a_route() -> None:
    """Deadlines follow Mission policy even for a future publisher wall clock."""
    history: list[JSONObject] = [{"recorded_at_ms": 10**14}]
    raw = reader_for(history, []).capture("req", (), 1).memory_evidence[0]
    assert raw.artifact
    rule = FailureDeadline(str(raw.artifact["content_digest"]), 200, 400)
    reader = reader_for(
        history + [{"scene_id": "foreign"}] * 40, [], scope=LOADED, deadlines=(rule,), max_gaps=1
    )
    for now, phase in [(199, "active"), (200, "needs_review"), (400, "expired")]:
        snap = reader.capture("req", (), now)
        snap = GroundingContextSnapshot.from_json(snap.to_json())
        brief = build_memory_briefing(snap)
        assert cast(JSONObject, next(iter(brief.failure_summaries.values())))["phase"] == phase
        if phase == "active":
            assert (
                select_passage_route(
                    snap, LOADED.task, origin="pickup", destination="loading"
                ).route_id
                == "detour"
            )
        else:
            with pytest.raises(PassagePlanningBlocked, match="conditions_unknown"):
                select_passage_route(snap, LOADED.task, origin="pickup", destination="loading")


def test_tenant_scoped_index_rechecks_each_authority() -> None:
    """Even identical admitted metadata cannot inherit a different tenant's verified entry."""
    from mission.security_context import HTTP_TENANT

    reader = reader_for([{"scene_id": "other"}], [], scope=LOADED)
    with_tenant = HTTP_TENANT.set(("a", False))
    try:
        assert reader.refresh_failure_index().body_requests == 1
        assert reader.refresh_failure_index().body_requests == 0
        HTTP_TENANT.set(("b", False))
        assert reader.refresh_failure_index().body_requests == 1
    finally:
        HTTP_TENANT.reset(with_tenant)


def test_review_transition_requires_a_new_draft_before_approval(tmp_path: Path) -> None:
    """Refuse stale approval when a locally assigned review deadline crosses during deliberation."""
    from mission.approval import ApprovalRule
    from mission.request_record import MissionRequestError

    artifact = reader_for([{}], []).capture("id", (), 1).memory_evidence[0].artifact
    assert artifact
    rule = FailureDeadline(str(artifact["content_digest"]), 200, 400)
    # This independent approval probe uses a generic navigation planner, outside the
    # dedicated one-crossing task profile.
    reader = reader_for([{}], [], deadlines=(rule,))
    submitter = _NoopSubmitter()
    catalog = Path("scenarios/embodied-memory-loop-v0.1/capability-catalog.json")
    now = 100
    engine = MissionRequestEngine(
        store=MissionRequestStore(tmp_path / "requests.sqlite3"),
        interpreter=_StubInterpreter(),
        planner=_AdaptiveStubPlanner(),
        controller=submitter,
        capability_catalog=CanonicalCapabilityCatalog.from_json(json.loads(catalog.read_bytes())),
        approval_policy=ApprovalPolicy(rules=(ApprovalRule("nav", "mobility.navigate@v1"),)),
        grounding_reader=reader,
        clock=lambda: now,
        verify_grounding_freshness_on_approval=True,
    )
    draft = engine.create("Go to meeting_room")
    assert draft.lifecycle is MissionRequestLifecycle.AWAITING_APPROVAL and draft.draft_digest
    now = 200
    with pytest.raises(MissionRequestError, match="indexed failure evidence changed"):
        engine.approve(draft.request_id, draft.draft_revision, draft.draft_digest)
    assert not submitter.submitted
