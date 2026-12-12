"""Opt-in State contracts and bounded recovery through the real provider adapter."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from mission.capability_catalog import (
    CAPABILITY_CATALOG_V04_SCHEMA,
    CanonicalCapabilityCatalog,
    CapabilityCatalogError,
)
from mission.models import JSONObject, MissionPlan
from mission.request_store import MissionRequestStore
from mission.responses import ResponsesMissionPlanner
from test_coordination_guidance import _context, _coordination_plan
from test_planners import (
    FakeTransport,
    _current_catalog,
    _local_settings,
    _provider_plan,
    _response,
)
from test_rejected_draft_recovery import _engine

POSE: JSONObject = {
    "field": "pose",
    "state_export_id": "observer",
    "payload_schema": "pose/v1",
    "description": "Observer pose",
}
VELOCITY: JSONObject = dict(
    POSE, field="velocity", payload_schema="velocity/v1", description="Observer velocity"
)


def _catalog(*exports: JSONObject) -> JSONObject:
    """Upgrade only the vocabulary, preserving the original capability contracts."""
    return {
        **_current_catalog().to_json(),
        "schema_version": CAPABILITY_CATALOG_V04_SCHEMA,
        "state_exports": [*exports],
    }


def _binding(plan: JSONObject) -> JSONObject:
    """Select the observer's first shared field."""
    view = cast(JSONObject, _context(plan)["shared_view"])
    return cast(list[JSONObject], view["bindings"])[0]


@pytest.mark.parametrize("version", ["v0.1", "v0.2", "v0.3"])
def test_older_catalogs_remain_closed(version: str) -> None:
    """Retain existing serialization and forbid accidental State contract backports."""
    catalog = CanonicalCapabilityCatalog.load(Path(f"contracts/capability/{version}/catalog.json"))
    raw = catalog.to_json()
    assert catalog.state_exports == () and "state_exports" not in raw
    assert CanonicalCapabilityCatalog.from_json(raw) == catalog
    with pytest.raises(CapabilityCatalogError, match="state_exports"):
        CanonicalCapabilityCatalog.from_json(dict(raw, state_exports=[]))


def test_state_export_order_and_identity() -> None:
    """One identifier can serve different fields but cannot select two schemas per field."""
    earlier = dict(POSE, state_export_id="aux")
    catalog = CanonicalCapabilityCatalog.from_json(_catalog(VELOCITY, POSE, earlier))
    assert catalog.to_json() == _catalog(earlier, POSE, VELOCITY)
    assert CanonicalCapabilityCatalog.from_json(catalog.to_json()) == catalog
    for duplicate in (POSE, dict(POSE, payload_schema="pose/v2")):
        with pytest.raises(CapabilityCatalogError, match="duplicate"):
            CanonicalCapabilityCatalog.from_json(_catalog(POSE, duplicate))


def test_state_exports_must_be_a_closed_array() -> None:
    """Require an explicit array and reject deployment fields at both levels."""
    missing = _catalog()
    del missing["state_exports"]
    for raw in (
        missing,
        dict(_catalog(), state_exports=None),
        dict(_catalog(), state_exports=POSE),
        dict(_catalog(), node_id="private"),
        _catalog(dict(POSE, resource_id="private")),
        _catalog(dict(POSE, field="execution")),
    ):
        with pytest.raises(CapabilityCatalogError):
            CanonicalCapabilityCatalog.from_json(raw)


@pytest.mark.parametrize("key", list(POSE))
def test_export_fields_are_required_nonblank_strings(key: str) -> None:
    """Reject absent, blank and non-text contract data."""
    item = POSE.copy()
    del item[key]
    for invalid in (item, {**item, key: "  "}, {**item, key: 1}):
        with pytest.raises(CapabilityCatalogError, match=key):
            CanonicalCapabilityCatalog.from_json(_catalog(invalid))


@pytest.mark.parametrize("export", [POSE, VELOCITY])
def test_state_contract_requires_exact_triple(export: JSONObject) -> None:
    """No v0.4 export is implicit, while execution remains provider-independent."""
    raw = _coordination_plan()
    empty = CanonicalCapabilityCatalog.from_json(_catalog())
    assert empty.to_json() == _catalog()
    empty.validate_plan(MissionPlan.from_json(raw))
    binding = _binding(raw)
    binding.update({key: export[key] for key in ("field", "state_export_id", "payload_schema")})
    plan = MissionPlan.from_json(raw)
    _current_catalog().validate_plan(plan)
    with pytest.raises(CapabilityCatalogError, match=r"state_exports.*\[\]"):
        empty.validate_plan(plan)
    catalog = CanonicalCapabilityCatalog.from_json(_catalog(export))
    catalog.validate_plan(plan)
    for key in ("field", "state_export_id", "payload_schema"):
        binding[key] = "velocity" if export[key] == "pose" else "pose"
        with pytest.raises(CapabilityCatalogError, match="state_exports.*observer") as caught:
            catalog.validate_plan(MissionPlan.from_json(raw))
        assert str(export["payload_schema"]) in str(caught.value)
        binding[key] = export[key]


@pytest.mark.parametrize(
    ("defect", "message", "hint"),
    [
        ("verifier", "verifier must be present exactly", "verifier-evidence"),
        ("reference", "reference must be an object", "revision_id"),
        ("binding", "state_export_id must be nonblank text", "state_exports"),
        ("catalog", "must match capability_catalog.state_exports", "state_exports"),
    ],
)
def test_prevalidation_retries_are_separate_from_review(
    tmp_path: Path, defect: str, message: str, hint: str
) -> None:
    """Two rejected drafts followed by correction leave Review repair_attempts at zero."""
    valid = _provider_plan(_coordination_plan())
    valid["schema_version"] = "roboguide.mission-plan/v0.10"
    objective = "deliver the payload through the approved route"
    cast(JSONObject, valid["mission"]).update(
        id="mission-00000000000000000000000000000002", objective=objective
    )
    _binding(valid).update(field="pose", state_export_id="observer", payload_schema="pose/v1")
    relation = cast(list[JSONObject], _context(valid)["relations"])[0]
    relation["reference"] = None
    invalid = deepcopy(valid)
    if defect == "verifier":
        task = cast(list[JSONObject], invalid["tasks"])[0]
        cast(JSONObject, task["satisfaction"])["basis"] = "verifier-evidence"
    elif defect == "reference":
        cast(list[JSONObject], _context(invalid)["relations"])[0]["kind"] = (
            "shared-spatial-reference"
        )
    elif defect == "binding":
        _binding(invalid).update(state_export_id=None, payload_schema=None)
    else:
        _binding(invalid)["payload_schema"] = "pose/v2"
    settings = replace(
        _local_settings(), schema_path=Path("contracts/mission/v0.10/mission-plan.schema.json")
    )
    transport = FakeTransport([_response(invalid), _response(invalid), _response(valid)])
    planner = ResponsesMissionPlanner(settings, {"OPENAI_API_KEY": "test-only"}, transport)
    catalog = CanonicalCapabilityCatalog.from_json(_catalog(POSE))
    engine = _engine(tmp_path, planner, budget=2, catalog=catalog)
    record = engine.create(objective, submission_mode="draft_only")
    assert record.plan is not None and record.repair_attempts == 0
    catalog.validate_plan(record.plan)
    assert len(record.rejected_drafts) == 2 and len(transport.requests) == 3
    restored = MissionRequestStore(tmp_path / "requests.sqlite3").get(record.request_id)
    assert restored is not None and restored.rejected_drafts == record.rejected_drafts
    for draft, request in zip(record.rejected_drafts, transport.requests[1:], strict=True):
        assert draft.stage == "plan_validation" and draft.provider_output == invalid
        assert message in str(draft.validation_errors[0]["message"])
        payload = json.loads(cast(str, request[2]["input"]))
        assert payload["capability_catalog"] == catalog.to_json()
        feedback = payload["prevalidation_recovery_feedback"]
        assert feedback["validation_errors"] == list(draft.validation_errors)
        assert hint in feedback["repair_hints"][0]
