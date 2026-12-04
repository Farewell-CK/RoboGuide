"""Generic heterogeneous planning checks with interchangeable synthetic entities."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import cast

import pytest
from mission.capability_catalog import CanonicalCapabilityCatalog
from mission.entity_planning import SCHEMA, EntityPlanningEvidence, EntityPlanningUnavailable
from mission.grounding_context import GroundingContextSnapshot
from mission.grounding_reader import GroundingAcquisitionError, HttpMissionGroundingReader
from mission.models import JSONObject, MissionPlan
from mission.plan_validation import PlanValidationError
from mission.requests import MissionRequestEngine, MissionRequestLifecycle, MissionRequestStore
from test_grounding_context import FakeGroundingTransport, _dialogue
from test_requests import FakeController, FakeInterpreter, _assessment, _inventory
from test_submission_intent_origin import validate_request
from test_submission_intent_schema import CurrentPlanner

_FIXTURE = Path("scenarios/local-task-delegation")
_OP = "task.delegate@v1"
_OTHER = "sample.other@v2"


def declaration(operation: str) -> JSONObject:
    """Declare independent operation support plus the capability required by the test Role."""
    return {"operations": [operation], "capabilities": {_OP: {"task-profile": "local-task-v1"}}}


def template(bound: str | None = None) -> JSONObject:
    """Build a current Mission with a single Actor and optional exact entity grounding."""
    raw: JSONObject = json.loads((_FIXTURE / "mission-plan.json").read_bytes())
    raw["schema_version"] = "roboguide.mission-plan/v0.10"
    cast(list[JSONObject], raw["contexts"])[0]["executor_constraints"] = []
    if bound:
        actor = cast(list[JSONObject], cast(JSONObject, raw["mission"])["actors"])[0]
        actor["physical_entity"] = bound
    return raw


def projection(entities: JSONObject) -> JSONObject:
    """Return the exact closed public projection independently of the plan."""
    return {"schema_version": SCHEMA, "routing_revision": 3, "entities": entities}


def reader(document: JSONObject) -> HttpMissionGroundingReader:
    """Capture the real GroundingContext using three deterministic GET responses."""
    return HttpMissionGroundingReader(
        "http://controller",
        "http://artifact",
        1,
        8,
        8,
        FakeGroundingTransport(
            {
                "http://controller/v1/state/records?object_class=world": {
                    "schema": "roboguide.state-query/v0.1",
                    "records": [],
                },
                "http://artifact/v1/memories": {
                    "schema": "roboguide.memory-catalog/v0.1",
                    "memories": [],
                },
                "http://controller/v1/planning/entities": document,
            }
        ),
        entity_planning_enabled=True,
    )


@pytest.mark.parametrize(
    ("supporting", "other"), [("first", "second"), ("second", "first"), ("renamed", "another")]
)
def test_binding_depends_only_on_declaration(supporting: str, other: str) -> None:
    """Swapping declarations or renaming entities changes only the corresponding eligibility."""
    evidence = EntityPlanningEvidence.from_json(
        projection({supporting: declaration(_OP), other: declaration(_OTHER)})
    )
    evidence.validate_plan(MissionPlan.from_json(template()))
    evidence.validate_plan(MissionPlan.from_json(template(supporting)))
    with pytest.raises(PlanValidationError) as rejected:
        evidence.validate_plan(MissionPlan.from_json(template(other)))
    assert rejected.value.validation_errors[0]["path"] == "/tasks/0/roles/0"


def test_shared_actor_requires_one_common_witness() -> None:
    """Two devices with disjoint operations cannot implement one Actor's two-step plan."""
    raw = template()
    tasks = cast(list[JSONObject], raw["tasks"])
    second = deepcopy(tasks[0])
    second.update(id="second", depends_on=[tasks[0]["id"]])
    role = cast(list[JSONObject], second["roles"])[0]
    cast(JSONObject, role["execution_intent"])["operation"] = {
        "namespace": "sample",
        "name": "other",
        "version": "v2",
    }
    tasks.append(second)
    plan = MissionPlan.from_json(raw)
    left, right = declaration(_OP), declaration(_OTHER)
    with pytest.raises(PlanValidationError) as rejected:
        EntityPlanningEvidence.from_json(projection({"a": left, "b": right})).validate_plan(plan)
    assert rejected.value.validation_errors[0]["path"] == "/tasks/1/roles/0"
    left["operations"] = [_OP, _OTHER]
    EntityPlanningEvidence.from_json(projection({"a": left, "b": right})).validate_plan(plan)


def test_unknown_and_incompatible_attribute_are_distinct() -> None:
    """Missing evidence cannot rescue a Role whose known entity has the wrong profile."""
    row = declaration(_OP)
    row["capabilities"] = {_OP: {"task-profile": "foreign"}}
    evidence = EntityPlanningEvidence.from_json(projection({"a": row, "b": None}))
    with pytest.raises(EntityPlanningUnavailable):
        evidence.validate_plan(MissionPlan.from_json(template()))
    with pytest.raises(PlanValidationError):
        evidence.validate_plan(MissionPlan.from_json(template("a")))


@pytest.mark.parametrize("supported", [True, False])
def test_request_gates_unbound_actor_before_approval(tmp_path: Path, supported: bool) -> None:
    """Exercise production acquisition, immutable draft recording, approval and persisted replay."""
    controller = FakeController(_inventory())
    engine = MissionRequestEngine(
        MissionRequestStore(tmp_path / "requests.sqlite3"),
        FakeInterpreter([_assessment()]),
        CurrentPlanner(template()),
        controller,
        CanonicalCapabilityCatalog.load(_FIXTURE / "capability-catalog.json"),
        frozenset({_OP}),
        grounding_reader=reader(projection({"a": declaration(_OP if supported else _OTHER)})),
    )
    record = engine.create("Use a suitable executor", "draft_only")
    expected = (
        MissionRequestLifecycle.AWAITING_EXECUTION if supported else MissionRequestLifecycle.FAILED
    )
    assert record.lifecycle == expected
    assert controller.submissions == []
    assert record.grounding_context and record.grounding_context.entity_planning
    assert (
        GroundingContextSnapshot.from_json(record.grounding_context.to_json())
        == record.grounding_context
    )
    assert engine.get(record.request_id) == record
    validate_request(record.to_json())


def test_required_source_rejects_unrecognized_fields() -> None:
    """Closed projection refuses private fields rather than preserving them for a model."""
    row = declaration(_OP)
    row["node_id"] = "private"
    with pytest.raises(GroundingAcquisitionError):
        reader(projection({"a": row})).capture("test", _dialogue(), 10)


@pytest.mark.parametrize("unknown", [True, False])
def test_model_draft_distinguishes_repair_from_missing_evidence(unknown: bool) -> None:
    """The Responses planner sees the roster and records distinct model and system failures."""
    from mission.intent import GroundedIntent
    from mission.rejected_draft import DraftValidationUnavailable, RejectedPlanError
    from mission.responses import ResponsesMissionPlanner
    from test_planners import FakeTransport, _local_settings, _provider_plan, _response

    raw = template()
    raw["schema_version"] = "roboguide.mission-plan/v0.8"
    mission = cast(JSONObject, raw["mission"])
    transport = FakeTransport([_response(_provider_plan(raw))])
    planner = ResponsesMissionPlanner(_local_settings(), {"OPENAI_API_KEY": "fixture"}, transport)
    context = reader(projection({"device": None if unknown else declaration(_OTHER)})).capture(
        "request", _dialogue(), 30
    )
    with pytest.raises((DraftValidationUnavailable, RejectedPlanError)) as rejected:
        planner.plan(
            cast(str, mission["id"]),
            GroundedIntent(cast(str, mission["objective"]), (), ()),
            CanonicalCapabilityCatalog.load(_FIXTURE / "capability-catalog.json"),
            context,
        )
    assert isinstance(rejected.value, DraftValidationUnavailable if unknown else RejectedPlanError)
    assert len(transport.requests) == 1
    assert "entity_planning" in json.dumps(transport.requests[0][2])
