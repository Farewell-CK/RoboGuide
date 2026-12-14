"""Offline coordination guidance, provider delivery, and unchanged contract fences."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from mission.capability_catalog import (
    CAPABILITY_CATALOG_V04_SCHEMA,
    CAPABILITY_CATALOG_V05_SCHEMA,
    CanonicalCapabilityCatalog,
    CapabilityCatalogError,
)
from mission.contract_values import MissionPlanError
from mission.grounding_context import (
    PHYSICAL_ENTITY_REFERENCE_SCHEMA,
    GroundingContextSnapshot,
    GroundingFreshness,
    StateGroundingEvidence,
    grounding_selection_policy_ref,
)
from mission.intent import GroundedIntent
from mission.models import JSONObject, JSONValue, MissionPlan
from mission.planning_world_evidence import (
    AuthoritativePlanningWorldEvidence,
    PlanningWorldGap,
    PlanningWorldRelation,
)
from mission.provider_mission_plan import (
    HOST_OBJECTIVE_PROFILE,
    build_mission_plan_provider_schema,
    normalize_mission_plan_provider_output,
)
from mission.rejected_draft import RejectedPlanError
from mission.responses import (
    ResponsesMissionPlanner,
    ResponsesMissionRepairer,
    ResponsesMissionReviewer,
)
from mission.review import MissionPlanReview
from mission.semantic_evidence import AuthoritativeSemanticEvidence, SemanticExpression
from test_planners import (
    FakeTransport,
    _assert_strict_provider_objects,
    _current_catalog,
    _grounding,
    _local_settings,
    _provider_plan,
    _response,
    _review_output,
    _semantic_grounding,
)


def _coordination_plan(*, cooperative: bool = True) -> JSONObject:
    """Declare observation/inference with an optional, explicit active-observer dependency."""
    objective = (
        "Infer a result while the safety observer remains active."
        if cooperative
        else "Observe safety conditions and produce an inference result."
    )
    tasks: list[JSONValue] = []
    for task_id, namespace, operation, parameters in (
        ("watch", "safety", "observe", {"mode": "continuous"}),
        ("infer", "compute", "infer", {"model": "inspection"}),
    ):
        contract: JSONObject = {"namespace": namespace, "name": operation, "version": "v1"}
        tasks.append(
            {
                "id": task_id,
                "description": objective,
                "context_id": "inspection",
                "depends_on": [],
                "roles": [
                    {
                        "id": task_id,
                        "context_role": task_id,
                        "requirements": {
                            "capabilities": [{"contract": contract, "constraints": []}],
                            "resources": [],
                        },
                        "execution_intent": {
                            "operation": contract,
                            "objective": objective,
                            "parameters": cast(JSONObject, parameters),
                        },
                        "resource_scope": "task",
                    }
                ],
                "timing": {
                    "earliest_start_offset_ms": 0,
                    "latest_start_offset_ms": None,
                    "completion_deadline_offset_ms": None,
                },
                "satisfaction": {
                    "expected_effect": objective,
                    "basis": "execution-report",
                    "verifier": None,
                },
            }
        )
    context: JSONObject = {
        "id": "inspection",
        "roles": [{"id": role, "actor": role} for role in ("watch", "infer")],
        "relations": [],
        "executor_constraints": [],
        "coupling_mode": "independent",
    }
    if cooperative:
        context.update(
            coupling_mode="concurrent-cooperation",
            shared_view={
                "bindings": [{"context_role_id": "watch", "field": "execution"}],
                "include_freshness": True,
            },
            relations=[
                {
                    "id": "observer-active",
                    "kind": "requires-active",
                    "source": {"task_id": "watch", "role_id": "watch"},
                    "target": {"task_id": "infer", "role_id": "infer"},
                }
            ],
        )
    return {
        "schema_version": "roboguide.mission-plan/v0.8",
        "mission": {
            "id": "mission-inspection",
            "objective": objective,
            "actors": [{"id": role} for role in ("watch", "infer")],
        },
        "contexts": [context],
        "tasks": tasks,
    }


def _context(raw: JSONObject) -> JSONObject:
    """Return the sole synthetic Context for precise contract mutations."""
    return cast(list[JSONObject], raw["contexts"])[0]


def _intent(raw: JSONObject) -> GroundedIntent:
    """Preserve the synthetic Mission objective at the provider boundary."""
    return GroundedIntent(cast(str, cast(JSONObject, raw["mission"])["objective"]), (), ())


def _physical_entity_evidence(entity_id: str, sequence: int) -> StateGroundingEvidence:
    """Create one fresh deployment identity admitted into an immutable snapshot."""
    return StateGroundingEvidence(
        evidence_id=f"state-{entity_id}",
        object_type="physical-entity",
        object_id=entity_id,
        semantic="observed",
        source="test-deployment-world",
        channel_id="entity-reference",
        payload_schema=PHYSICAL_ENTITY_REFERENCE_SCHEMA,
        value={"entity_id": entity_id},
        source_observed_at_ms=None,
        received_at_ms=10,
        valid_for_ms=20,
        freshness=GroundingFreshness.FRESH,
        confidence_millionths=None,
        source_epoch=None,
        sequence=sequence,
    )


def _entity_grounded_semantics(
    goal_arguments: tuple[str, str] = ("entity-observer", "entity-inference"),
) -> GroundingContextSnapshot:
    """Bind two explicit physical identities into one authoritative objective."""
    entities = ("entity-observer", "entity-inference")
    evidence = AuthoritativeSemanticEvidence.create(
        run_id="run-entities",
        episode_id="episode-entities",
        revision="goal-entities",
        dataset_revision="dataset-entities",
        dataset_sha256="b" * 64,
        goal=SemanticExpression.logical(
            "and",
            tuple(
                SemanticExpression.predicate("assigned", (argument,)) for argument in goal_arguments
            ),
        ),
        world_context={"scene_id": "scene-entities", "agent_ids": [0, 1]},
    )
    return GroundingContextSnapshot.create(
        request_id="request-test",
        dialogue_digest="sha256:" + "0" * 64,
        captured_at_ms=10,
        selection_policy_ref=grounding_selection_policy_ref(
            frozenset({PHYSICAL_ENTITY_REFERENCE_SCHEMA})
        ),
        state_evidence=tuple(
            _physical_entity_evidence(entity, index)
            for index, entity in enumerate(entities, start=1)
        ),
        semantic_evidence=evidence,
    )


def _guidance(instructions: str) -> str:
    """Extract shared semantics before each role-specific instruction section."""
    return (
        instructions.split("## Coordination mode and Group shared view\n", 1)[1]
        .split("\n## ", 1)[0]
        .strip()
    )


@pytest.mark.parametrize(
    "version", [None, CAPABILITY_CATALOG_V04_SCHEMA, CAPABILITY_CATALOG_V05_SCHEMA]
)
def test_all_deliberation_paths_receive_the_same_coordination_contract(version: str | None) -> None:
    """All four adapter paths deliver identical semantics without claiming model adherence."""
    raw = _coordination_plan()
    transport = FakeTransport(
        [
            _response(_provider_plan(raw)),
            _response(_provider_plan(raw)),
            _response({"approved": True, "issues": []}),
            _response(_provider_plan(raw)),
        ]
    )
    settings = _local_settings()
    planner = ResponsesMissionPlanner(settings, {"OPENAI_API_KEY": "test-only-key"}, transport)
    repairer = ResponsesMissionRepairer(settings, {"OPENAI_API_KEY": "test-only-key"}, transport)
    intent, catalog, grounding = _intent(raw), _current_catalog(), _grounding()
    if version:
        declarations = catalog.to_json()
        declarations.update(
            schema_version=version,
            state_exports=[
                {
                    "field": "pose",
                    "state_export_id": "observer-pose",
                    "payload_schema": "pose/v1",
                    "description": "Observer pose",
                }
            ],
        )
        if version == CAPABILITY_CATALOG_V05_SCHEMA:
            declarations["peer_channels"] = [
                {
                    "profile_id": "observer-peer",
                    "message_schema": "observer/v1",
                    "description": "Observer status",
                }
            ]
        catalog = CanonicalCapabilityCatalog.from_json(declarations)
    plan = planner.plan("mission-inspection", intent, catalog, grounding)
    previous = _provider_plan(raw)
    _context(previous).pop("shared_view")
    errors: list[JSONObject] = [{"stage": "plan_validation", "message": "missing shared view"}]
    assert (
        planner.regenerate("mission-inspection", intent, catalog, grounding, previous, errors)
        == plan
    )
    reviewer = ResponsesMissionReviewer(settings, {"OPENAI_API_KEY": "test-only-key"}, transport)
    assert reviewer.review(intent, plan, catalog, grounding).approved
    assert (
        repairer.repair(
            "mission-inspection",
            intent,
            plan,
            MissionPlanReview.from_json(_review_output()),
            catalog,
            grounding,
        )
        == plan
    )
    for request in transport.requests:
        assert json.loads(cast(str, request[2]["input"]))["capability_catalog"] == catalog.to_json()
    expected = build_mission_plan_provider_schema(
        json.loads(settings.schema_path.read_bytes()),
        mission_id="mission-inspection",
        capability_catalog=catalog,
    )
    for index in (0, 1, 3):  # Planner, regeneration and Repairer write plans.
        text = cast(JSONObject, transport.requests[index][2]["text"])
        assert cast(JSONObject, text["format"])["schema"] == expected
    instructions = [cast(str, request[2]["instructions"]) for request in transport.requests]
    assert instructions[0] == instructions[1]
    assert len({_guidance(text) for text in instructions}) == 1
    rules = " ".join(_guidance(instructions[0]).split())
    for requirement in (
        "It does not mean serial execution",
        "Tasks without DAG dependencies may run in parallel",
        "Control coordinates resource competition",
        "`sequential-handoff` expresses a real before/after handoff",
        "a legal `shared_view`, and at least one semantically justified execution `relation`",
        "a valid `peer_channel`, and at least two ContextRoles",
        "A Task-level `independent` override does not remove a Context's required",
        "`execution` bindings expose Runtime logical execution state",
        "They do not provide pose or velocity observations",
        "(only in `roboguide.mission-plan/v0.12`) `observation` are State-backed",
        "`capability_catalog.state_exports` (v0.4)",
        "It cannot substitute for required pose or velocity sharing",
        "explicitly supplied by a trusted state contract in the planning input",
        "Never guess deployment identifiers, use placeholder strings, "
        "or treat null as a valid pose/velocity export declaration",
        "A capability name, robot label, or operation/resource profile "
        "does not supply a State contract",
        "do not invent an export, delete the state requirement, or downgrade "
        "to `independent` or execution-only",
        "Do not query live Node Inventory or choose concrete Nodes, ResourceIds, "
        "or physical robots",
        "Never fabricate relations, exports, or peer contracts",
        "Never remove a genuine dependency or required state observation",
        "a joint terminal-state conjunction alone does not require executions "
        "to stay active together",
        "Parallelism, a previous draft, and a validation error are not such a basis",
        "check whether the source completing while the target is still running "
        "would violate that requirement",
        "not continued physical occupancy or persistence of a completed Task's effect",
        "if the supplied operation contracts support that requirement",
        "all of its effects to coexist at the terminal state",
        "perform an effect-interference check",
        "later operation can invalidate an earlier required effect",
        "grounded requirement or admitted evidence that establishes persistence",
        "Additional logical participation capacity is not itself an effect-preservation mechanism",
        "does not by itself prove that eventual PhysicalEntity bindings must be distinct",
        "Different logical Actors can express the participation needed",
        "not a guarantee that the deployment or Local How will achieve them",
        "Control determines feasible bindings",
        "an environment's official outcome remains a separate authority",
        "`authoritative_planning_world_evidence.goal_witnesses`",
        "observed reset snapshot",
        "do not infer overlap from names, floor relations, or available robots",
        "A relation between two destinations, including `different_floor`, does not establish",
        "admitted start-to-destination evidence",
        "Unknown start state stays unknown",
    ):
        assert requirement in rules
    for instructions_for_role in instructions:
        normalized = " ".join(instructions_for_role.split())
        assert "goal and admitted physical-entity evidence jointly ground" in normalized
    assert "Do not mechanically add a view or relation" in instructions[1]
    assert "Validation may report only the first defect" in instructions[1]
    review_rules = " ".join(instructions[2].split())
    assert "Review semantic necessity separately from structural validity" in review_rules
    assert "use `RejectDraft`: this is a deployment contract gap" in review_rules
    assert "Report all observed blockers together" in review_rules
    assert "do not reject it merely because the frozen input cannot prove" in review_rules
    assert "A repair instruction must be actionable with the supplied evidence" in review_rules
    assert "invalid mechanism is not an unaffected constraint" in instructions[3]
    assert "treat each Review issue as a claim to check" in instructions[3]
    inputs = [json.loads(cast(str, request[2]["input"])) for request in transport.requests]
    for model_input in inputs:
        assert model_input["grounded_intent"] == intent.to_json()
        assert model_input["grounding_context"] == grounding.to_json()
    assert inputs[1]["prevalidation_recovery_feedback"] == {
        "previous_rejected_provider_output": previous,
        "validation_errors": errors,
    }


@pytest.mark.parametrize("writer", ["planner", "repairer"])
def test_writer_executable_coordination_and_delegation_rules(writer: str) -> None:
    """Check both original UTF-8 assets for the same executable choices and recovery rules."""
    prompt = Path(f"mission/prompts/v0/{writer}.md").read_bytes().decode("utf-8")
    repairs = prompt.split("## Executable coordination and field repairs", 1)[1].split("## ", 1)[0]
    assert "only in `roboguide.mission-plan/v0.12`, `observation`" in " ".join(repairs.split())
    for rule in (
        "requires a Group shared view",
        "non-null Context `shared_view` with boolean",
        "`include_freshness`, nonempty unique `bindings`",
        "`state_key must be nonblank text`",
        "`frame_id must be nonblank text`",
        "Never emit `group-member-state`",
        "`reversed_requires_active_relation`",
        "execution in `source` and the dependent execution in `target`",
        "Prefer explicit typed domain operations",
        "Use `task.delegate@v1` only for an action those operations cannot cover",
        "explicitly grounds a matching deployed `task-profile`",
    ):
        assert rule in prompt


@pytest.mark.parametrize("version", ["v0.8", "v0.9", "v0.10", "v0.11", "v0.12"])
def test_provider_requires_cooperative_view_and_executable_relations(version: str) -> None:
    """Exercise the actual strict Context projection without narrowing the canonical contract."""
    schema = json.loads(Path(f"contracts/mission/{version}/mission-plan.schema.json").read_bytes())
    original = deepcopy(schema)
    projected = build_mission_plan_provider_schema(schema, mission_id="mission-inspection")
    assert schema == original
    validator = Draft202012Validator(projected)
    contexts = validator.evolve(schema=cast(JSONObject, projected["properties"])["contexts"])
    context = _context(_coordination_plan())
    context["peer_channel"] = None
    if version in {"v0.10", "v0.11", "v0.12"}:
        for role in cast(list[JSONObject], context["roles"]):
            role["resource_envelope"] = None
    view = cast(JSONObject, context["shared_view"])
    view["spatial_reference"] = None
    binding = cast(list[JSONObject], view["bindings"])[0]
    binding.update(state_export_id=None, payload_schema=None)
    relation = cast(list[JSONObject], context["relations"])[0]
    relation.update(state_key=None, frame_id=None, reference=None, requirement=None, policy_id=None)
    contexts.validate([context])
    reference: JSONObject = {"map_id": "map", "revision_id": "r1", "frame_id": "frame"}
    relation["reference"] = reference
    assert not contexts.is_valid([context])
    relation["reference"] = None
    for key in ("state_export_id", "payload_schema"):
        binding[key] = "unexpected"
        assert not contexts.is_valid([context])
        binding[key] = None
    binding.update(field="observation", state_export_id="zones", payload_schema="zone/v1")
    assert contexts.is_valid([context]) == (version == "v0.12")
    for field in ("pose", "velocity"):
        binding.update(field=field, state_export_id="observer", payload_schema="state/v1")
        contexts.validate([context])
        for key in ("state_export_id", "payload_schema"):
            original_value = binding[key]
            for invalid in (None, "", "   "):
                binding[key] = invalid
                assert not contexts.is_valid([context])
            binding[key] = original_value
    assert not contexts.is_valid([dict(context, shared_view=None)])
    assert not contexts.is_valid([dict(context, relations=[])])
    assert not contexts.is_valid([dict(context, shared_view=dict(view, bindings=[]))])
    peer: JSONObject = {"profile_id": "observer-peer", "message_schema": "observer/v1"}
    assert not contexts.is_valid([dict(context, peer_channel=peer)])
    tight = dict(context, coupling_mode="tightly-coupled-cooperation")
    assert not contexts.is_valid([tight])
    tight["peer_channel"] = peer
    contexts.validate([tight])
    assert not contexts.is_valid([dict(tight, shared_view=None)])
    assert not contexts.is_valid([dict(tight, relations=[])])
    assert not contexts.is_valid([dict(tight, peer_channel={"profile_id": "observer-peer"})])
    del tight["peer_channel"]
    assert not contexts.is_valid([tight])
    handoff = dict(context, coupling_mode="sequential-handoff", relations=[])
    contexts.validate([handoff])
    contexts.validate([dict(handoff, shared_view=None)])
    assert not contexts.is_valid([dict(handoff, peer_channel=peer)])
    assert not contexts.is_valid([dict(handoff, shared_view=None, peer_channel=peer)])
    for mode in ("independent", None):
        plain = dict(context, coupling_mode=mode, shared_view=None, relations=[])
        contexts.validate([plain])
        assert not contexts.is_valid([dict(plain, shared_view=view)])
        assert not contexts.is_valid([dict(plain, peer_channel=peer)])
    relation.update(kind="group-member-state", state_key="execution")
    assert not contexts.is_valid([context])
    relation.update(
        kind="shared-spatial-reference",
        state_key=None,
        reference=reference,
    )
    contexts.validate([context])
    invalid_references: list[JSONValue] = [None, "map", {"map_id": "map"}]
    for invalid_reference in invalid_references:
        relation["reference"] = invalid_reference
        assert not contexts.is_valid([context])

    definitions = cast(JSONObject, projected["$defs"])
    satisfaction = validator.evolve(schema=definitions["satisfaction"])
    policy = {
        "contract": {"namespace": "safety", "name": "observe", "version": "v1"},
        "predicate": "observed",
        "max_evidence_age_ms": 100,
    }
    report = {"expected_effect": "observed", "basis": "execution-report", "verifier": None}
    satisfaction.validate(report)
    assert not satisfaction.is_valid(dict(report, verifier=policy))
    evidence = dict(report, basis="verifier-evidence")
    assert not satisfaction.is_valid(evidence)
    assert not satisfaction.is_valid(dict(evidence, verifier={}))
    satisfaction.validate(dict(evidence, verifier=policy))


@pytest.mark.parametrize("writer", ["planner", "repairer"])
@pytest.mark.parametrize(
    ("defect", "message", "hint"),
    [
        ("view", "requires a Group shared view", "include_freshness"),
        ("state", "state_key must be nonblank text", "reserved relation kinds"),
        ("frame", "frame_id must be nonblank text", "reserved relation kinds"),
        ("spatial", "reference.frame_id must be nonblank text", "grounded map_id"),
        ("reference", "reference must be an object", "revision_id"),
        ("verifier", "verifier must be present exactly", "verifier-evidence"),
        ("binding", "state_export_id must be nonblank text", "capability_catalog.state_exports"),
        ("unsupported", "group-member-state, which is valid contract syntax", "requires-active"),
    ],
)
def test_v010_coordination_recovery_preserves_original_rejections(
    writer: str, defect: str, message: str, hint: str
) -> None:
    """Both writers receive field guidance alongside unchanged rejected bytes and errors."""
    valid = _provider_plan(_coordination_plan())
    valid["schema_version"] = "roboguide.mission-plan/v0.10"
    invalid = deepcopy(valid)
    context = _context(invalid)
    relation = cast(list[JSONObject], context["relations"])[0]
    if defect == "view":
        context["shared_view"] = None
    elif defect == "reference":
        relation.update(kind="shared-spatial-reference", reference=None)
    elif defect == "verifier":
        task = cast(list[JSONObject], invalid["tasks"])[0]
        cast(JSONObject, task["satisfaction"])["basis"] = "verifier-evidence"
    elif defect == "binding":
        view = cast(JSONObject, context["shared_view"])
        cast(list[JSONObject], view["bindings"])[0].update(
            field="pose", state_export_id=None, payload_schema=None
        )
    elif defect == "frame":
        relation.update(kind="relative-distance", frame_id=" ")
    elif defect == "spatial":
        relation.update(
            kind="shared-spatial-reference",
            reference={"map_id": "map", "revision_id": "r1", "frame_id": " "},
        )
    else:
        relation.update(kind="group-member-state", state_key=" " if defect == "state" else "x")
    settings = replace(
        _local_settings(), schema_path=Path("contracts/mission/v0.10/mission-plan.schema.json")
    )
    transport = FakeTransport([_response(invalid), _response(valid)])
    env = {"OPENAI_API_KEY": "test-only"}
    plan_json = _coordination_plan()
    plan_json["schema_version"] = valid["schema_version"]
    plan = MissionPlan.from_json(plan_json)
    review = MissionPlanReview.from_json(_review_output())
    identity = ("mission-inspection", _intent(plan_json))
    inputs = (_current_catalog(), _grounding())
    planner = ResponsesMissionPlanner(settings, env, transport)
    repairer = ResponsesMissionRepairer(settings, env, transport)
    with pytest.raises(RejectedPlanError) as caught:
        if writer == "planner":
            planner.plan(*identity, *inputs)
        else:
            repairer.repair(*identity, plan, review, *inputs)
    error = caught.value
    assert message in str(error)
    assert error.provider_output == invalid
    errors = list(error.validation_errors)
    if writer == "planner":
        result = planner.regenerate(*identity, *inputs, invalid, errors)
        key = "prevalidation_recovery_feedback"
    else:
        result = repairer.regenerate(*identity, plan, review, *inputs, invalid, errors)
        key = "repair_prevalidation_recovery_feedback"
    assert result == plan
    retry = json.loads(cast(str, transport.requests[1][2]["input"]))
    feedback = retry.pop(key)
    assert feedback["previous_rejected_provider_output"] == invalid
    assert feedback["validation_errors"] == list(error.validation_errors)
    assert hint in feedback["repair_hints"][0]
    assert retry == json.loads(cast(str, transport.requests[0][2]["input"]))


def test_authoritative_goal_rejects_ungrounded_executor_distinctness() -> None:
    """A hard executor constraint cannot strengthen an authoritative joint objective."""
    raw = _coordination_plan(cooperative=False)
    _context(raw)["executor_constraints"] = [
        {
            "kind": "distinct-physical-entities",
            "context_roles": ["watch", "infer"],
        }
    ]
    transport = FakeTransport([_response(_provider_plan(raw))])
    planner = ResponsesMissionPlanner(
        _local_settings(), {"OPENAI_API_KEY": "test-only-key"}, transport
    )
    with pytest.raises(RejectedPlanError, match="lacks authoritative physical-entity grounding"):
        planner.plan(
            "mission-inspection",
            _intent(raw),
            _current_catalog(),
            _semantic_grounding(),
        )


def test_destination_floor_relation_does_not_ground_executor_distinctness() -> None:
    """Separated destinations and unknown starts never identify physical executors."""
    base = _semantic_grounding()
    semantic = base.semantic_evidence
    assert semantic is not None
    planning_world = AuthoritativePlanningWorldEvidence.create(
        run_id=semantic.run_id,
        episode_id=semantic.episode_id,
        scene_id="scene-51",
        dataset_revision=semantic.dataset_revision,
        dataset_sha256=semantic.dataset_sha256,
        source_revision="scene-source-1",
        relations=(PlanningWorldRelation("target-a", "different_floor", "target-b"),),
        gaps=(PlanningWorldGap("agent_start_state_pending_reset", "start states remain unknown"),),
    )
    grounding = GroundingContextSnapshot.create(
        request_id=base.request_id,
        dialogue_digest=base.dialogue_digest,
        captured_at_ms=base.captured_at_ms,
        semantic_evidence=semantic,
        planning_world_evidence=planning_world,
    )
    valid = _coordination_plan(cooperative=False)
    planner = ResponsesMissionPlanner(
        _local_settings(),
        {"OPENAI_API_KEY": "test-only-key"},
        FakeTransport([_response(_provider_plan(valid))]),
    )
    assert planner.plan("mission-inspection", _intent(valid), _current_catalog(), grounding)

    invented = deepcopy(valid)
    _context(invented)["executor_constraints"] = [
        {"kind": "distinct-physical-entities", "context_roles": ["watch", "infer"]}
    ]
    planner = ResponsesMissionPlanner(
        _local_settings(),
        {"OPENAI_API_KEY": "test-only-key"},
        FakeTransport([_response(_provider_plan(invented))]),
    )
    with pytest.raises(RejectedPlanError, match="lacks authoritative physical-entity grounding"):
        planner.plan("mission-inspection", _intent(invented), _current_catalog(), grounding)


def test_recovery_removes_only_unsupported_authoritative_constraint() -> None:
    """Regeneration can retain Tasks and outcomes while removing unsupported strengthening."""
    rejected = _coordination_plan(cooperative=False)
    _context(rejected)["executor_constraints"] = [
        {
            "kind": "distinct-physical-entities",
            "context_roles": ["watch", "infer"],
        }
    ]
    accepted = _coordination_plan(cooperative=False)
    transport = FakeTransport(
        [_response(_provider_plan(rejected)), _response(_provider_plan(accepted))]
    )
    planner = ResponsesMissionPlanner(
        _local_settings(), {"OPENAI_API_KEY": "test-only-key"}, transport
    )
    intent, catalog, grounding = _intent(rejected), _current_catalog(), _semantic_grounding()
    with pytest.raises(RejectedPlanError) as caught:
        planner.plan("mission-inspection", intent, catalog, grounding)
    recovered = planner.regenerate(
        "mission-inspection",
        intent,
        catalog,
        grounding,
        caught.value.provider_output,
        [{"stage": caught.value.stage, "message": str(caught.value)}],
    )
    assert recovered.contexts[0].executor_constraints == ()
    assert [task.task_id for task in recovered.tasks] == ["watch", "infer"]
    accepted_tasks = cast(list[JSONObject], accepted["tasks"])
    assert [task.satisfaction.expected_effect for task in recovered.tasks] == [
        cast(str, cast(JSONObject, task["satisfaction"])["expected_effect"])
        for task in accepted_tasks
    ]


def test_repairer_feedback_rechecks_ungrounded_authoritative_constraint() -> None:
    """Repair validation returns raw evidence and retries without changing frozen inputs."""
    original = _coordination_plan(cooperative=False)
    invalid = deepcopy(original)
    _context(invalid)["executor_constraints"] = [
        {"kind": "distinct-physical-entities", "context_roles": ["watch", "infer"]}
    ]
    transport = FakeTransport(
        [_response(_provider_plan(invalid)), _response(_provider_plan(original))]
    )
    repairer = ResponsesMissionRepairer(
        _local_settings(), {"OPENAI_API_KEY": "test-only-key"}, transport
    )
    plan = MissionPlan.from_json(original)
    review = MissionPlanReview.from_json(
        {
            "approved": False,
            "issues": [
                {
                    "code": "physical.executor_requirement",
                    "path": "/contexts/0/executor_constraints",
                    "message": "Add physical distinctness for the two roles.",
                    "required_action": "RepairPlan",
                }
            ],
        }
    )
    intent, catalog, grounding = _intent(original), _current_catalog(), _semantic_grounding()
    with pytest.raises(
        RejectedPlanError, match="lacks authoritative physical-entity grounding"
    ) as caught:
        repairer.repair("mission-inspection", intent, plan, review, catalog, grounding)
    assert caught.value.provider_output == _provider_plan(invalid)
    assert caught.value.normalized_output == invalid
    corrected = repairer.regenerate(
        "mission-inspection",
        intent,
        plan,
        review,
        catalog,
        grounding,
        caught.value.provider_output,
        [{"stage": caught.value.stage, "message": str(caught.value)}],
    )
    assert corrected.to_json() == original
    initial_input = json.loads(cast(str, transport.requests[0][2]["input"]))
    retried_input = json.loads(cast(str, transport.requests[1][2]["input"]))
    feedback = retried_input.pop("repair_prevalidation_recovery_feedback")
    assert retried_input == initial_input
    assert feedback == {
        "previous_rejected_provider_output": caught.value.provider_output,
        "validation_errors": [{"stage": caught.value.stage, "message": str(caught.value)}],
    }


def test_authoritative_distinctness_accepts_exact_grounded_entities() -> None:
    """Exact goal-bound identities preserve valid physical executor requirements."""
    raw = _coordination_plan(cooperative=False)
    actors = cast(list[JSONObject], cast(JSONObject, raw["mission"])["actors"])
    actors[0]["physical_entity"] = "entity-observer"
    actors[1]["physical_entity"] = "entity-inference"
    _context(raw)["executor_constraints"] = [
        {
            "kind": "distinct-physical-entities",
            "context_roles": ["watch", "infer"],
        }
    ]
    transport = FakeTransport([_response(_provider_plan(raw))])
    planner = ResponsesMissionPlanner(
        _local_settings(), {"OPENAI_API_KEY": "test-only-key"}, transport
    )
    plan = planner.plan(
        "mission-inspection",
        _intent(raw),
        _current_catalog(),
        _entity_grounded_semantics(),
    )
    assert plan.contexts[0].executor_constraints


def test_authoritative_distinctness_rejects_entities_absent_from_goal() -> None:
    """Deployment-known identities alone cannot strengthen an authoritative objective."""
    raw = _coordination_plan(cooperative=False)
    actors = cast(list[JSONObject], cast(JSONObject, raw["mission"])["actors"])
    actors[0]["physical_entity"] = "entity-observer"
    actors[1]["physical_entity"] = "entity-inference"
    _context(raw)["executor_constraints"] = [
        {
            "kind": "distinct-physical-entities",
            "context_roles": ["watch", "infer"],
        }
    ]
    transport = FakeTransport([_response(_provider_plan(raw))])
    planner = ResponsesMissionPlanner(
        _local_settings(), {"OPENAI_API_KEY": "test-only-key"}, transport
    )
    with pytest.raises(RejectedPlanError, match="lacks authoritative physical-entity grounding"):
        planner.plan(
            "mission-inspection",
            _intent(raw),
            _current_catalog(),
            _entity_grounded_semantics(("target-a", "target-b")),
        )


def test_authoritative_distinctness_rejects_duplicate_physical_identity() -> None:
    """Distinct ContextRoles cannot satisfy hard distinctness through one entity."""
    raw = _coordination_plan(cooperative=False)
    actors = cast(list[JSONObject], cast(JSONObject, raw["mission"])["actors"])
    actors[0]["physical_entity"] = "entity-observer"
    actors[1]["physical_entity"] = "entity-observer"
    _context(raw)["executor_constraints"] = [
        {
            "kind": "distinct-physical-entities",
            "context_roles": ["watch", "infer"],
        }
    ]
    transport = FakeTransport([_response(_provider_plan(raw))])
    planner = ResponsesMissionPlanner(
        _local_settings(), {"OPENAI_API_KEY": "test-only-key"}, transport
    )
    with pytest.raises(RejectedPlanError, match="pairwise distinct authoritative entities"):
        planner.plan(
            "mission-inspection",
            _intent(raw),
            _current_catalog(),
            _entity_grounded_semantics(),
        )


def test_non_authoritative_mission_retains_general_distinctness_contract() -> None:
    """The new authority fence does not narrow ordinary reviewed v0.8 Missions."""
    raw = _coordination_plan(cooperative=False)
    _context(raw)["executor_constraints"] = [
        {
            "kind": "distinct-physical-entities",
            "context_roles": ["watch", "infer"],
        }
    ]
    transport = FakeTransport([_response(_provider_plan(raw))])
    planner = ResponsesMissionPlanner(
        _local_settings(), {"OPENAI_API_KEY": "test-only-key"}, transport
    )
    plan = planner.plan("mission-inspection", _intent(raw), _current_catalog(), _grounding())
    assert plan.contexts[0].executor_constraints


@pytest.mark.parametrize("sequential", [False, True])
def test_independent_does_not_add_dag_dependencies(sequential: bool) -> None:
    """Independent plans preserve parallel readiness or explicitly requested sequencing."""
    raw = _coordination_plan(cooperative=False)
    tasks = cast(list[JSONObject], raw["tasks"])
    if sequential:
        tasks[1]["depends_on"] = ["watch"]
    plan = MissionPlan.from_json(raw)
    plan.validate_implementation_support()
    _current_catalog().validate_plan(plan)
    assert plan.to_json() == raw
    assert plan.contexts[0].shared_view is None
    assert tasks[1]["depends_on"] == (["watch"] if sequential else [])


def test_real_active_dependency_allows_execution_only_view() -> None:
    """Runtime execution state suffices for a real active-observer relation, without pose."""
    raw = _coordination_plan()
    plan = MissionPlan.from_json(raw)
    plan.validate_implementation_support()
    _current_catalog().validate_plan(plan)
    view = plan.contexts[0].shared_view
    assert view is not None
    assert view.to_json() == {
        "bindings": [{"context_role_id": "watch", "field": "execution"}],
        "include_freshness": True,
    }
    assert plan.to_json() == raw


@pytest.mark.parametrize(
    "missing", [("shared_view",), ("relations",), ("shared_view", "relations")]
)
def test_cooperation_requires_both_mechanisms(missing: tuple[str, ...]) -> None:
    """Missing view, relation, or both remains invalid even with independent Task overrides."""
    raw = _coordination_plan()
    for key in missing:
        if key == "relations":
            _context(raw)[key] = []
        else:
            _context(raw).pop(key)
    for task in cast(list[JSONObject], raw["tasks"]):
        task["coupling_mode"] = "independent"
    with pytest.raises(
        MissionPlanError, match="requires a Group shared view|requires an execution"
    ):
        MissionPlan.from_json(raw)


@pytest.mark.parametrize("field", ["pose", "velocity"])
@pytest.mark.parametrize("key", ["state_export_id", "payload_schema"])
@pytest.mark.parametrize("value", [None, "", " "])
def test_spatial_binding_rejects_missing_contract(field: str, key: str, value: JSONValue) -> None:
    """Both spatial fields still require both exact nonblank State contract identifiers."""
    raw = _coordination_plan()
    binding: JSONObject = {
        "context_role_id": "watch",
        "field": field,
        "state_export_id": "test-observer-state",
        "payload_schema": "test.observer-state/v1",
    }
    binding[key] = value
    cast(JSONObject, _context(raw)["shared_view"])["bindings"] = [binding]
    with pytest.raises(MissionPlanError, match=key + " must be nonblank text"):
        MissionPlan.from_json(raw)
    binding.pop(key)
    with pytest.raises(MissionPlanError, match=key + " must be nonblank text"):
        MissionPlan.from_json(raw)


def test_missing_state_contract_is_not_rewritten_during_regeneration() -> None:
    """A frozen pose requirement and invalid raw binding survive rejection without hidden repair."""
    raw = _coordination_plan()
    cast(JSONObject, _context(raw)["shared_view"])["bindings"] = [
        {"context_role_id": "watch", "field": "pose"}
    ]
    original = deepcopy(raw)
    intent = GroundedIntent(_intent(raw).objective, ("Share the observer's actual pose.",), ())
    transport = FakeTransport([_response(_provider_plan(raw)) for _ in range(2)])
    planner = ResponsesMissionPlanner(
        _local_settings(), {"OPENAI_API_KEY": "test-only-key"}, transport
    )
    catalog, grounding = _current_catalog(), _grounding()
    with pytest.raises(RejectedPlanError) as first:
        planner.plan("mission-inspection", intent, catalog, grounding)
    with pytest.raises(RejectedPlanError) as second:
        planner.regenerate(
            "mission-inspection",
            intent,
            catalog,
            grounding,
            first.value.provider_output,
            [{"message": str(first.value)}],
        )
    for rejection in (first.value, second.value):
        assert rejection.normalized_output == original
        assert "state_export_id must be nonblank text" in str(rejection)
    for request in transport.requests:
        model_input = json.loads(cast(str, request[2]["input"]))
        assert model_input["grounded_intent"] == intent.to_json()
        assert model_input["grounding_context"] == grounding.to_json()
    assert raw == original


def test_sequential_handoff_does_not_require_concurrent_mechanisms() -> None:
    """A real handoff retains its DAG prerequisite without inventing an active relation."""
    raw = _coordination_plan(cooperative=False)
    _context(raw)["coupling_mode"] = "sequential-handoff"
    cast(list[JSONObject], raw["tasks"])[1]["depends_on"] = ["watch"]
    plan = MissionPlan.from_json(raw)
    plan.validate_implementation_support()
    assert plan.to_json() == raw
    assert plan.contexts[0].shared_view is None and not plan.contexts[0].relations


def test_tightly_coupled_cooperation_still_needs_peer_channel() -> None:
    """Valid view and relation never waive the tight mode's additional peer contract."""
    raw = _coordination_plan()
    _context(raw)["coupling_mode"] = "tightly-coupled-cooperation"
    with pytest.raises(MissionPlanError, match="requires a direct peer channel"):
        MissionPlan.from_json(raw)
    _context(raw)["peer_channel"] = {
        "profile_id": "test-observer-peer",
        "message_schema": "test.observer-peer/v1",
    }
    plan = MissionPlan.from_json(raw)
    plan.validate_implementation_support()
    assert plan.to_json() == raw


@pytest.mark.parametrize("field", ["pose", "velocity"])
def test_declared_state_contract_remains_part_of_the_plan(field: str) -> None:
    """Well-formed state bindings are preserved; this is shape, not deployment availability."""
    raw = _coordination_plan()
    binding: JSONObject = {
        "context_role_id": "watch",
        "field": field,
        "state_export_id": "test-observer-state",
        "payload_schema": "test.observer-state/v1",
    }
    cast(JSONObject, _context(raw)["shared_view"])["bindings"] = [binding]
    plan = MissionPlan.from_json(raw)
    plan.validate_implementation_support()
    assert plan.to_json() == raw


@pytest.mark.parametrize("key", ["state_export_id", "payload_schema"])
def test_execution_view_cannot_claim_a_state_export(key: str) -> None:
    """Execution status cannot be relabeled as a State sensor by attaching an export."""
    raw = _coordination_plan()
    view = cast(JSONObject, _context(raw)["shared_view"])
    cast(list[JSONObject], view["bindings"])[0][key] = "test-observer-state"
    with pytest.raises(MissionPlanError, match="execution field cannot select a State export"):
        MissionPlan.from_json(raw)


def test_dag_ordering_cannot_be_replaced_with_an_active_relation() -> None:
    """A retained active-source relation between sequential Tasks is still contradictory."""
    raw = _coordination_plan()
    cast(list[JSONObject], raw["tasks"])[1]["depends_on"] = ["watch"]
    with pytest.raises(MissionPlanError, match="DAG"):
        MissionPlan.from_json(raw)


def _observation_plan() -> tuple[JSONObject, JSONObject]:
    """Select a single opaque observation without any deployment identifiers."""
    raw = _coordination_plan()
    raw["schema_version"] = "roboguide.mission-plan/v0.12"
    binding: JSONObject = {
        "context_role_id": "watch",
        "field": "observation",
        "state_export_id": "zone-status",
        "payload_schema": "zone/v1",
    }
    cast(JSONObject, _context(raw)["shared_view"])["bindings"] = [binding]
    return raw, binding


@pytest.mark.parametrize("version", ["v0.8", "v0.9", "v0.10", "v0.11"])
def test_legacy_contract_refuses_observation(version: str) -> None:
    """Refuse the new field in both frozen schemas and Python parsing."""
    raw, _ = _observation_plan()
    raw["schema_version"] = "roboguide.mission-plan/" + version
    schema = json.loads(Path(f"contracts/mission/{version}/mission-plan.schema.json").read_bytes())
    assert not Draft202012Validator(schema).is_valid(raw)
    with pytest.raises(MissionPlanError, match="observation requires MissionPlan v0.12"):
        MissionPlan.from_json(raw)


def test_observation_requires_exact_state_export() -> None:
    """Validate canonical conditional keys and the complete v0.4 declaration triple."""
    raw, binding = _observation_plan()
    schema = json.loads(Path("contracts/mission/v0.12/mission-plan.schema.json").read_bytes())
    validator = Draft202012Validator(schema)
    validator.validate(raw)
    plan = MissionPlan.from_json(raw)
    plan.validate_implementation_support()
    assert MissionPlan.from_json(plan.to_json()) == plan
    export: JSONObject = dict(binding, description="Reported zone status")
    del export["context_role_id"]
    catalog = dict(
        _current_catalog().to_json(),
        schema_version=CAPABILITY_CATALOG_V04_SCHEMA,
        state_exports=[export],
    )
    CanonicalCapabilityCatalog.from_json(catalog).validate_plan(plan)
    for key in ("field", "state_export_id", "payload_schema"):
        changed = dict(export)
        changed[key] = "pose" if key == "field" else "other"
        with pytest.raises(CapabilityCatalogError, match="must match capability_catalog"):
            CanonicalCapabilityCatalog.from_json(
                dict(catalog, state_exports=[changed])
            ).validate_plan(plan)
    for key in ("state_export_id", "payload_schema"):
        original = binding.pop(key)
        assert not validator.is_valid(raw)
        with pytest.raises(MissionPlanError, match=key):
            MissionPlan.from_json(raw)
        for invalid in (None, "", "   "):
            binding[key] = invalid
            assert not validator.is_valid(raw)
            with pytest.raises(MissionPlanError, match=key):
                MissionPlan.from_json(raw)
        binding[key] = original
    binding["field"] = "execution"
    assert not validator.is_valid(raw)
    with pytest.raises(MissionPlanError, match="execution field"):
        MissionPlan.from_json(raw)


@pytest.mark.parametrize("tight", [False, True])
@pytest.mark.parametrize(
    ("version", "compact"),
    [("v0.10", False), ("v0.10", True), ("v0.11", False), ("v0.12", False), ("v0.12", True)],
)
def test_cooperative_provider_round_trip(version: str, compact: bool, tight: bool) -> None:
    """Preserve peer channels and versioned State selectors through full DTO normalization."""
    raw, binding = _observation_plan()
    raw["schema_version"] = f"roboguide.mission-plan/{version}"
    if version != "v0.12":
        binding.update(field="pose", state_export_id="observer", payload_schema="pose/v1")
    cast(JSONObject, _context(raw)["shared_view"])["spatial_reference"] = None
    if tight:
        _context(raw).update(
            coupling_mode="tightly-coupled-cooperation",
            peer_channel={"profile_id": "observer-peer", "message_schema": "observer/v1"},
        )
    schema = json.loads(Path(f"contracts/mission/{version}/mission-plan.schema.json").read_bytes())
    projected = build_mission_plan_provider_schema(
        schema,
        mission_id="mission-inspection",
        profile=HOST_OBJECTIVE_PROFILE,
        compact_planner_output=compact,
        capability_catalog=_current_catalog(),
    )
    dto, objective = _coordination_dto(raw, compact)
    Draft202012Validator(projected).validate(dto)
    normalized = normalize_mission_plan_provider_output(
        dto,
        schema,
        profile=HOST_OBJECTIVE_PROFILE,
        objective=objective,
        compact_planner_output=compact,
    )
    assert normalized == raw
    assert MissionPlan.from_json(normalized) == MissionPlan.from_json(raw)


def _coordination_dto(raw: JSONObject, compact: bool) -> tuple[JSONObject, str]:
    """Encode a capacity-aware host-objective plan with strict provider null sentinels."""
    dto = _provider_plan(dict(raw, schema_version="roboguide.mission-plan/v0.8"))
    dto.update(schema_version=raw["schema_version"], provider_profile=HOST_OBJECTIVE_PROFILE)
    mission = cast(JSONObject, dto["mission"])
    objective = cast(str, mission.pop("objective"))
    for actor in cast(list[JSONObject], mission["actors"]):
        actor["physical_entity"] = None
    context = _context(dto)
    context.setdefault("peer_channel", None)
    for role in cast(list[JSONObject], context["roles"]):
        role["resource_envelope"] = None
    for relation in cast(list[JSONObject], context["relations"]):
        relation.update(
            state_key=None, frame_id=None, reference=None, requirement=None, policy_id=None
        )
    for task in cast(list[JSONObject], dto["tasks"]):
        task["coupling_mode"] = None
        if compact:
            task["timing"] = None
            del cast(JSONObject, task["satisfaction"])["verifier"]
        else:
            for role in cast(list[JSONObject], task["roles"]):
                cast(JSONObject, role["requirements"])["memories"] = None
    context.setdefault("shared_view", None)
    return dto, objective


@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("freshness", [None, False, True])
def test_handoff_provider_round_trip(compact: bool, freshness: bool | None) -> None:
    """Keep an optional catalog-bound predecessor view through both v0.12 writer formats."""
    raw = _coordination_plan(cooperative=False)
    raw["schema_version"] = "roboguide.mission-plan/v0.12"
    watch, infer = cast(list[JSONObject], raw["tasks"])
    cast(list[JSONObject], watch["roles"])[0]["resource_scope"] = "context"
    infer["depends_on"] = ["watch"]
    context = _context(raw)
    context["coupling_mode"] = "sequential-handoff"
    exports = [
        {"field": field, "state_export_id": f"watch-{field}", "payload_schema": f"{field}/v1"}
        for field in ("pose", "velocity", "observation")
    ]
    if freshness is not None:
        context["shared_view"] = {
            "bindings": [dict(export, context_role_id="watch") for export in exports],
            "include_freshness": freshness,
            "spatial_reference": None,
        }
    catalog = CanonicalCapabilityCatalog.from_json(
        dict(
            _current_catalog().to_json(),
            schema_version=CAPABILITY_CATALOG_V04_SCHEMA,
            state_exports=[dict(export, description="Watch state") for export in exports],
        )
    )
    schema = json.loads(Path("contracts/mission/v0.12/mission-plan.schema.json").read_bytes())
    projected = build_mission_plan_provider_schema(
        schema,
        mission_id="mission-inspection",
        profile=HOST_OBJECTIVE_PROFILE,
        compact_planner_output=compact,
        capability_catalog=catalog,
    )
    _assert_strict_provider_objects(projected)
    Draft202012Validator.check_schema(projected)
    validator = Draft202012Validator(projected)
    dto, objective = _coordination_dto(raw, compact)
    validator.validate(dto)
    normalized = normalize_mission_plan_provider_output(
        dto,
        schema,
        profile=HOST_OBJECTIVE_PROFILE,
        objective=objective,
        compact_planner_output=compact,
    )
    assert normalized == raw
    Draft202012Validator(schema).validate(normalized)
    plan = MissionPlan.from_json(normalized)
    plan.validate_implementation_support()
    catalog.validate_plan(plan)

    view = _context(dto)["shared_view"]
    if view is None:
        del _context(dto)["shared_view"]
        assert not validator.is_valid(dto)
        return
    assert isinstance(view, dict)
    binding = cast(list[JSONObject], view["bindings"])[0]
    for key in ("field", "state_export_id", "payload_schema"):
        binding[key] = exports[1][key]
        assert not validator.is_valid(dto)
        binding[key] = exports[0][key]
    view["include_freshness"] = None
    assert not validator.is_valid(dto)
    del view["include_freshness"]
    assert not validator.is_valid(dto)
