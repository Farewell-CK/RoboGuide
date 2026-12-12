"""Exercise deterministic admission of proposals from each production Responses writer."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from mission.approval import ApprovalPolicy, ApprovalRule
from mission.capability_catalog import CanonicalCapabilityCatalog
from mission.deployment_assessment import InitialOperationAssessment
from mission.failure_index import FailureDeadline
from mission.grounding_reader import HttpMissionGroundingReader
from mission.intent import GroundedIntent
from mission.models import JSONObject, MissionPlan
from mission.passage_planning import PassageScope, PassageTask
from mission.request_engine import MissionRequestEngine
from mission.request_record import MissionRequestLifecycle
from mission.request_store import MissionRequestStore
from mission.responses import (
    ResponsesMissionPlanner,
    ResponsesMissionRepairer,
    ResponsesMissionReviewer,
)
from test_deployment_assessment import feedback
from test_embodied_memory_loop import (
    _AdaptiveStubPlanner,
    _NoopSubmitter,
    _passage_world_record,
    _StubInterpreter,
)
from test_passage_planning import reader_for
from test_planners import FakeTransport, _local_settings, _response, _review_output

SCENE = Path("scenarios/hospital-supply-loop-v0.1")
SCOPE = PassageScope(PassageTask("object.relocate@v1", "wheeled", True), "stores", "ward")
ORDER = "Deliver the tote to the ward."
CATALOG = CanonicalCapabilityCatalog.load(SCENE / "capability-catalog.json")
ACTIVE: JSONObject = dict(scene_id="hospital-north", region_id="stores", passage_id="staff_gate")


def proposed(route: str) -> JSONObject:
    """Encode the supplied route as a syntactically valid model response."""
    blank = reader_for([], []).capture("request", (), 1)
    plan: dict[str, Any] = (
        _AdaptiveStubPlanner()
        .plan("mission-fixed", GroundedIntent(ORDER, (), ()), CATALOG, blank)
        .to_json()
    )
    role = plan["tasks"][0]["roles"][0]
    op = {"namespace": "object", "name": "relocate", "version": "v1"}
    role["requirements"]["capabilities"][0]["contract"] = op
    role["execution_intent"].update(operation=op, parameters=[dict(key="route_id", value=route)])
    return _response(plan)


def historical_reader(case: str, states: list[JSONObject]) -> HttpMissionGroundingReader:
    """Distinguish the original receipt from siblings and failed coverage controls."""
    history: list[JSONObject] = [ACTIVE]
    original = reader_for(history, [], scene=SCENE).capture("req", (), 1).memory_evidence[0]
    assert original.artifact
    digest = str(original.artifact["content_digest"])
    rules: tuple[FailureDeadline, ...] = ()
    if case in {"needs_review", "expired"}:
        rules = (FailureDeadline(digest, 1, 500 if case == "needs_review" else 2),)
    if case in {"group", "cleared", "both"}:
        opened = _passage_world_record("staff_gate", valid_for_ms=60000)
        cast(JSONObject, cast(JSONObject, opened["value"])["value"]).update(
            reason="restriction_cleared", artifact_digest=digest
        )
        states.append(opened)
        if case != "cleared":
            history.extend([ACTIVE] * 40)
        if case == "both":
            history.append({**ACTIVE, "passage_id": "supply_gate"})
    if case == "incomplete":
        history.extend([{"scene_id": "hospital-south"}] * 99)
    return reader_for(history, states, scene=SCENE, scope=SCOPE, deadlines=rules)


def make_engine(
    tmp_path: Path,
    reader: HttpMissionGroundingReader,
    route: str,
    repair: str | None = None,
    *,
    review: bool = True,
    approval: bool = False,
    preflight: bool = False,
) -> tuple[MissionRequestEngine, _NoopSubmitter]:
    """Use real normalization and review with scripted responses and no remote calls."""
    local = _local_settings()
    settings = replace(
        local,
        schema_path=Path("contracts/mission/v0.10/mission-plan.schema.json"),
        llm=replace(
            local.llm,
            network_access="enabled",
            enable_memory_briefing=True,
            planner_compact_output=False,
            planner_static_prefix_cache=False,
        ),
    )
    env = {"OPENAI_API_KEY": "offline-dummy"}
    replies = [_response(_review_output())] if repair else []
    replies.append(_response({"approved": True, "issues": []}))
    submitter = _NoopSubmitter()
    if preflight:
        submitter = _PreflightSubmitter()
    engine = MissionRequestEngine(
        store=MissionRequestStore(tmp_path / "requests.sqlite"),
        interpreter=_StubInterpreter(),
        planner=ResponsesMissionPlanner(settings, env, FakeTransport([proposed(route)])),
        reviewer=ResponsesMissionReviewer(settings, env, FakeTransport(replies))
        if review
        else None,
        repairer=ResponsesMissionRepairer(settings, env, FakeTransport([proposed(repair)]))
        if repair
        else None,
        max_repair_attempts=int(bool(repair)),
        controller=submitter,
        controller_preflight_enabled=preflight,
        capability_catalog=CATALOG,
        approval_policy=ApprovalPolicy(
            rules=(ApprovalRule("delivery", SCOPE.task.operation_contract),) if approval else ()
        ),
        grounding_reader=reader,
        passage_scope=SCOPE if review else None,
        clock=lambda: 200,
        id_generator=lambda: "fixed",
    )
    return engine, submitter


@pytest.mark.parametrize(
    "case,route,repair,issue",
    [
        ("active", "staff_gate", None, "failure_active"),
        ("active", "service_gate", None, None),
        ("active", "unknown_gate", None, "crossing_not_declared"),
        ("active", "supply_gate", None, None),
        ("incomplete", "staff_gate", None, "passage_evidence_incomplete"),
        ("cleared", "staff_gate", None, None),
        ("group", "staff_gate", None, "failure_active"),
        ("group", "supply_gate", None, None),
        ("both", "supply_gate", None, "failure_active"),
        ("both", "service_gate", None, None),
        ("needs_review", "staff_gate", None, "failure_needs_review"),
        ("expired", "staff_gate", None, "failure_expired"),
        ("active", "supply_gate", "staff_gate", "failure_active"),
        ("active", "staff_gate", "supply_gate", None),
    ],
)
def test_admission_after_last_writer(
    tmp_path: Path, case: str, route: str, repair: str | None, issue: str | None
) -> None:
    """Final Review approval cannot hide an ineligible original or replacement crossing."""
    engine, submitter = make_engine(tmp_path, historical_reader(case, []), route, repair)
    initial = engine.create(ORDER, submission_mode="draft_only")
    record = engine.get(initial.request_id)
    assert not submitter.submitted and not record.submission_evidence
    assert len(record.review_history) == 1 + int(bool(repair))
    if issue:
        assert record.lifecycle is MissionRequestLifecycle.BLOCKED
        assert record.issues == (issue,) and record.plan is None and record.draft_digest is None
    else:
        assert record.lifecycle is MissionRequestLifecycle.AWAITING_EXECUTION
        assert record.plan
        params = dict(record.plan.tasks[0].roles[0].execution.parameters)
        assert params["route_id"] == (repair or route)


def test_review_disabled_does_not_bypass_guard(tmp_path: Path) -> None:
    """Hold an ineligible automatic submission without a Reviewer port."""
    engine, submitter = make_engine(
        tmp_path, historical_reader("active", []), "staff_gate", review=False
    )
    record = engine.create(ORDER)
    assert record.lifecycle is MissionRequestLifecycle.BLOCKED
    assert record.issues == ("failure_active",) and not submitter.submitted


@pytest.mark.parametrize("approval", [False, True])
def test_delayed_submission_rechecks_without_reusing_grant(tmp_path: Path, approval: bool) -> None:
    """A new closure prevents either explicit Execute or an independent risk approval."""
    states: list[JSONObject] = []
    reader = historical_reader("active", states)
    engine, submitter = make_engine(tmp_path, reader, "supply_gate", approval=approval)
    draft = engine.create(ORDER, submission_mode="draft_only")
    assert draft.draft_digest
    if approval:
        pending = engine.execute(draft.request_id, draft.draft_revision, draft.draft_digest)
        assert pending.lifecycle is MissionRequestLifecycle.AWAITING_APPROVAL
    states.append(_passage_world_record("supply_gate", status="closed", valid_for_ms=60000))
    command = engine.approve if approval else engine.execute
    held = command(draft.request_id, draft.draft_revision, draft.draft_digest)
    assert held.lifecycle is MissionRequestLifecycle.BLOCKED
    assert held.submission_intent and held.submission_intent.revision is None
    assert held.issues == ("closed_or_conflicting",) and not submitter.submitted


class _PreflightSubmitter(_NoopSubmitter):
    """Permit initial support without sending a Controller submission."""

    def __init__(self) -> None:
        """Count preflights independently of actual calls to submit_plan."""
        super().__init__()
        self.checked = 0

    def assess_initial_support(self, plan: MissionPlan) -> InitialOperationAssessment:
        """Return a positive assessment bound to exactly this draft."""
        self.checked += 1
        return feedback(plan, "not_blocked")


def test_passage_hold_after_preflight_survives_restart_and_retry(tmp_path: Path) -> None:
    """A preflight receipt cannot trap a closed-route draft in Submitting."""
    states: list[JSONObject] = []
    reader = historical_reader("active", states)
    engine, ctrl = make_engine(tmp_path, reader, "supply_gate", preflight=True)
    draft = engine.create(ORDER, submission_mode="draft_only")
    assert draft.draft_digest
    states.append(_passage_world_record("supply_gate", status="closed", valid_for_ms=60000))
    held = engine.execute(draft.request_id, draft.draft_revision, draft.draft_digest)
    assert isinstance(ctrl, _PreflightSubmitter) and ctrl.checked == 1 and not ctrl.submitted
    assert held.lifecycle is MissionRequestLifecycle.BLOCKED and held.issues == (
        "closed_or_conflicting",
    )
    assert held.plan is None and held.draft_digest is None and held.recovery_evidence is None
    assert held.submission_intent and held.submission_intent.revision is None
    assert held.submission_evidence is None
    restored, next_ctrl = make_engine(tmp_path, reader, "service_gate", preflight=True)
    assert restored.get(held.request_id).to_json() == held.to_json()
    retry = restored.retry(held.request_id)
    assert retry.lifecycle is MissionRequestLifecycle.AWAITING_EXECUTION
    assert retry.draft_revision > draft.draft_revision and retry.draft_digest
    assert retry.grounding_context != held.grounding_context and not next_ctrl.submitted
    accepted = restored.execute(retry.request_id, retry.draft_revision, retry.draft_digest)
    assert accepted.lifecycle is MissionRequestLifecycle.ACCEPTED
    assert next_ctrl.submitted == [draft.mission_id]
