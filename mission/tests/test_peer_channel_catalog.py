"""Closed peer channel declarations and startup-frozen Mission validation."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from mission.capability_catalog import (
    CAPABILITY_CATALOG_V05_SCHEMA,
    CanonicalCapabilityCatalog,
    CapabilityCatalogError,
)
from mission.models import JSONObject, MissionPlan
from mission.provider_mission_plan import (
    build_mission_plan_provider_schema,
    normalize_mission_plan_provider_output,
)
from mission.service_config import load_service_settings
from test_coordination_guidance import _context, _coordination_plan
from test_planners import (
    _assert_strict_provider_objects,
    _current_schema,
    _local_settings,
    _provider_plan,
)
from test_state_export_catalog import POSE, _binding
from test_state_export_catalog import _catalog as _state_catalog

from mission import api

OBSERVER: JSONObject = {
    "profile_id": "observer-peer",
    "message_schema": "observer/v1",
    "description": "Observer status",
}
GUIDANCE: JSONObject = {
    "profile_id": "guidance-peer",
    "message_schema": "guidance/v2",
    "description": "Guidance updates",
}


def _catalog(*channels: JSONObject) -> JSONObject:
    """Keep the State contract while opting into explicit peer declarations."""
    return {
        **_state_catalog(POSE),
        "schema_version": CAPABILITY_CATALOG_V05_SCHEMA,
        "peer_channels": [*channels],
    }


def _tight_plan() -> JSONObject:
    """Select the observer profile in a cooperative two-role Context."""
    raw = _coordination_plan()
    _context(raw).update(
        coupling_mode="tightly-coupled-cooperation",
        peer_channel={"profile_id": "observer-peer", "message_schema": "observer/v1"},
    )
    return raw


@pytest.mark.parametrize("version", ["v0.1", "v0.2", "v0.3", "v0.4"])
def test_legacy_catalogs_exclude_peer_declarations(version: str) -> None:
    """Keep older wire formats closed and peer descriptors unconstrained."""
    raw = (
        _state_catalog()
        if version == "v0.4"
        else CanonicalCapabilityCatalog.load(
            Path(f"contracts/capability/{version}/catalog.json")
        ).to_json()
    )
    catalog = CanonicalCapabilityCatalog.from_json(raw)
    assert catalog.peer_channels == () and "peer_channels" not in catalog.to_json()
    assert catalog.to_json() == raw
    catalog.validate_plan(MissionPlan.from_json(_tight_plan()))
    with pytest.raises(CapabilityCatalogError, match="peer_channels"):
        CanonicalCapabilityCatalog.from_json(dict(raw, peer_channels=[]))


def test_peer_channel_order_and_identity() -> None:
    """Sort by profile and refuse duplicate profiles even across schema versions."""
    catalog = CanonicalCapabilityCatalog.from_json(_catalog(OBSERVER, GUIDANCE))
    assert catalog.to_json() == _catalog(GUIDANCE, OBSERVER)
    assert CanonicalCapabilityCatalog.from_json(catalog.to_json()) == catalog
    for duplicate in (OBSERVER, dict(OBSERVER, message_schema="observer/v2")):
        with pytest.raises(CapabilityCatalogError, match="duplicate profile_id"):
            CanonicalCapabilityCatalog.from_json(_catalog(OBSERVER, duplicate))


def test_peer_channels_require_closed_objects_and_arrays() -> None:
    """Require all five top-level fields and reject deployment or transport details."""
    for key in _catalog():
        missing = _catalog()
        del missing[key]
        with pytest.raises(CapabilityCatalogError, match=key):
            CanonicalCapabilityCatalog.from_json(missing)
    for raw in (
        dict(_catalog(), peer_channels=None),
        dict(_catalog(), peer_channels=OBSERVER),
        dict(_catalog(), peer_channels=[None]),
        dict(_catalog(), node_id="private"),
        _catalog(dict(OBSERVER, transport="private")),
        _catalog(dict(OBSERVER, profile_id="invalid/profile")),
    ):
        with pytest.raises(CapabilityCatalogError):
            CanonicalCapabilityCatalog.from_json(raw)


@pytest.mark.parametrize("key", list(OBSERVER))
def test_peer_fields_are_required_nonblank_strings(key: str) -> None:
    """Reject missing, blank and non-text fields without normalizing spelling."""
    item = OBSERVER.copy()
    del item[key]
    for invalid in (item, {**item, key: "  "}, {**item, key: 1}):
        with pytest.raises(CapabilityCatalogError, match=key):
            CanonicalCapabilityCatalog.from_json(_catalog(invalid))
    padded = _catalog({**item, key: f" {OBSERVER[key]} "})
    if key == "profile_id":
        with pytest.raises(CapabilityCatalogError, match=key):
            CanonicalCapabilityCatalog.from_json(padded)
    else:
        assert CanonicalCapabilityCatalog.from_json(padded).to_json() == padded


def test_peer_membership_and_state_exports_are_both_required() -> None:
    """Check exact pairs even outside tight mode and retain the State export gate."""
    empty = CanonicalCapabilityCatalog.from_json(_catalog())
    assert empty.to_json() == _catalog()
    empty.validate_plan(MissionPlan.from_json(_coordination_plan()))
    raw = _tight_plan()
    with pytest.raises(CapabilityCatalogError, match=r"peer_channels.*\[\]"):
        empty.validate_plan(MissionPlan.from_json(raw))
    catalog = CanonicalCapabilityCatalog.from_json(_catalog(OBSERVER, GUIDANCE))
    _binding(raw).update(field="pose", state_export_id="observer", payload_schema="pose/v1")
    catalog.validate_plan(MissionPlan.from_json(raw))
    _binding(raw)["payload_schema"] = "pose/v2"
    with pytest.raises(CapabilityCatalogError, match="state_exports"):
        catalog.validate_plan(MissionPlan.from_json(raw))
    _binding(raw)["payload_schema"] = "pose/v1"
    for profile, schema in (
        ("unknown", "observer/v1"),
        ("observer-peer", "guidance/v2"),
        ("observer-peer", "observer/v1 "),
    ):
        _context(raw)["peer_channel"] = {"profile_id": profile, "message_schema": schema}
        with pytest.raises(CapabilityCatalogError, match=r"contexts\[0\].peer_channel") as error:
            catalog.validate_plan(MissionPlan.from_json(raw))
        assert "('guidance-peer', 'guidance/v2')" in str(error.value)
        assert "('observer-peer', 'observer/v1')" in str(error.value)
    _context(raw)["coupling_mode"] = "concurrent-cooperation"
    with pytest.raises(CapabilityCatalogError, match="peer_channels"):
        catalog.validate_plan(MissionPlan.from_json(raw))


def test_service_freezes_configured_peer_channels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Load a real configured Catalog once and keep it independent of later file edits."""
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(_catalog(OBSERVER)))
    settings = replace(_local_settings(), capability_catalog_path=path)
    service = replace(
        load_service_settings(Path("config/mission-service.toml"), repository_root=Path.cwd()),
        state_db=tmp_path / "requests.sqlite3",
    )
    monkeypatch.setattr(api, "load_settings", lambda *args, **kwargs: settings)
    monkeypatch.setattr(api, "load_service_settings", lambda *args, **kwargs: service)
    monkeypatch.setattr(api, "current_environment", lambda: {"OPENAI_API_KEY": "test-only-key"})
    engine, _ = api.build_engine(
        Path("config/mission.toml"), Path("config/mission-service.toml"), Path.cwd()
    )
    path.write_text(json.dumps(_catalog()))
    assert engine._capability_catalog.to_json() == _catalog(OBSERVER)
    engine._capability_catalog.validate_plan(MissionPlan.from_json(_tight_plan()))


@pytest.mark.parametrize("count", [None, 0, 1, 2], ids=["legacy", "empty", "single", "multiple"])
def test_provider_preserves_exact_peer_pairs(count: int | None) -> None:
    """Validate strict Context alternatives and normalize accepted plans back to canonical JSON."""
    raw = _state_catalog(POSE) if count is None else _catalog(*(OBSERVER, GUIDANCE)[:count])
    catalog = CanonicalCapabilityCatalog.from_json(raw)
    canonical = _current_schema()
    projected = build_mission_plan_provider_schema(
        canonical, mission_id="mission-inspection", capability_catalog=catalog
    )
    assert canonical == _current_schema()
    _assert_strict_provider_objects(projected)
    Draft202012Validator.check_schema(projected)
    validator = Draft202012Validator(projected)
    contexts = cast(JSONObject, cast(JSONObject, projected["properties"])["contexts"])
    branches = cast(list[JSONObject], cast(JSONObject, contexts["items"])["anyOf"])
    assert len(branches) == (3 if count == 0 else 4)
    if count is None:
        assert cast(JSONObject, branches[-1]["properties"])["peer_channel"] == {
            "$ref": "#/$defs/peer_channel"
        }

    dto = _provider_plan(_tight_plan())
    for actor in cast(list[JSONObject], cast(JSONObject, dto["mission"])["actors"]):
        actor["physical_entity"] = None
    for task in cast(list[JSONObject], dto["tasks"]):
        task["coupling_mode"] = None
    context = _context(dto)
    cast(JSONObject, context["shared_view"])["spatial_reference"] = None
    cast(list[JSONObject], context["relations"])[0].update(
        state_key=None, frame_id=None, reference=None, requirement=None, policy_id=None
    )
    _binding(dto).update(field="pose", state_export_id="observer", payload_schema="pose/v1")
    for profile, schema, allowed in (
        ("observer-peer", "observer/v1", count in (1, 2)),
        ("guidance-peer", "guidance/v2", count == 2),
        ("observer-peer", "guidance/v2", False),
        ("unknown", "observer/v1", False),
    ):
        context["peer_channel"] = {"profile_id": profile, "message_schema": schema}
        if count is not None and not allowed:
            assert not validator.is_valid(dto)
            continue
        validator.validate(dto)
        normalized = normalize_mission_plan_provider_output(dto, canonical)
        Draft202012Validator(canonical).validate(normalized)
        catalog.validate_plan(MissionPlan.from_json(normalized))
    incomplete: JSONObject = {"profile_id": "observer-peer"}
    for invalid in (None, OBSERVER, incomplete):
        context["peer_channel"] = invalid
        assert not validator.is_valid(dto)
    context.update(coupling_mode="concurrent-cooperation", peer_channel=None)
    validator.validate(dto)
    _binding(dto)["payload_schema"] = "undeclared"
    assert not validator.is_valid(dto)
