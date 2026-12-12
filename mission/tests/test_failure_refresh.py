"""Verify the opt-in, service-owned index lifecycle and tenant boundary."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import cast

import pytest
from mission.api import MissionRequestHttpServer
from mission.approval import ApprovalPolicy
from mission.failure_refresh import FailureIndexWorker, FailureRefreshPolicy
from mission.grounding_reader import GroundingReadError
from mission.models import JSONObject
from mission.request_engine import MissionRequestEngine
from mission.request_record import MissionRequestLifecycle
from mission.request_store import MissionRequestStore
from mission.security_context import HTTP_TENANT, authenticated_tenant
from mission.service_config import MissionServiceConfigError, load_service_settings
from test_embodied_memory_loop import (
    _AdaptiveStubPlanner,
    _NoopSubmitter,
    _StaticTransport,
    _StubInterpreter,
)
from test_memory_closeout import ACTIVE, CATALOG, SCENE, SCOPE
from test_passage_planning import reader_for


def wait_for(predicate: Callable[[], bool]) -> None:
    """Poll observable worker state with a bounded deadline."""
    deadline = time.monotonic() + 8
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("worker condition not reached")
        time.sleep(0.01)


def test_index_warms_once_per_tenant_and_refreshes_only_new_manifests() -> None:
    """The worker never borrows a caller tenant or exposes its index to a different one."""
    fixtures: list[_StaticTransport] = []
    reader = reader_for([ACTIVE] * 4, [], scope=SCOPE, scene=SCENE, fixture=fixtures)
    catalog = cast(list[JSONObject], fixtures[0].json_map["http://art/v1/memories"]["memories"])
    last = catalog.pop()
    worker = FailureIndexWorker(
        reader, FailureRefreshPolicy("trial-a", interval_seconds=1, batch_size=2)
    )
    assert authenticated_tenant() is None
    worker.start()
    try:
        wait_for(lambda: worker.status() == "ready")
        assert worker.metrics() == dict(batches=2, body_requests=3, pending=0, errors=0)
        assert not worker.permits()
        token = HTTP_TENANT.set(("trial-b", False))
        try:
            assert not worker.permits()
            reader.capture("req", (), 10)
            assert reader.last_metrics.index_hits == 0
        finally:
            HTTP_TENANT.reset(token)
        catalog.append(last)
        wait_for(lambda: worker.metrics()["body_requests"] == 4)
        token = HTTP_TENANT.set(("trial-a", False))
        try:
            assert worker.permits()
            reader.capture("req", (), 10)
            assert reader.last_metrics.index_hits == 4 and reader.last_metrics.body_requests == 1
        finally:
            HTTP_TENANT.reset(token)
    finally:
        worker.close()
    assert worker.status() == "stopped" and authenticated_tenant() is None


def test_http_owner_waits_for_recovery_and_releases_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unverified content makes the deployment unavailable and cannot start planning."""
    fixtures: list[_StaticTransport] = []
    reader = reader_for([ACTIVE], [], scope=SCOPE, scene=SCENE, fixture=fixtures)
    t = fixtures[0]
    original = t.get_bytes
    broken = threading.Event()
    broken.set()

    def transport(url: str, timeout_seconds: float) -> bytes:
        """Exercise a bad body and require successful authorization on the next pass."""
        if broken.is_set():
            return b"tampered"
        return original(url, timeout_seconds)

    monkeypatch.setattr(t, "get_bytes", transport)
    ctrl = _NoopSubmitter()
    engine = MissionRequestEngine(
        MissionRequestStore(tmp_path / "request.sqlite"),
        _StubInterpreter(),
        _AdaptiveStubPlanner(),
        ctrl,
        CATALOG,
        ApprovalPolicy(rules=()),
        grounding_reader=reader,
        passage_scope=SCOPE,
        failure_refresh=FailureRefreshPolicy("local", 1),
    )
    worker = engine.failure_worker
    assert worker and not engine.readiness()["ready"]
    with MissionRequestHttpServer(("127.0.0.1", 0), engine, 65536):
        wait_for(lambda: worker.status() == "unavailable")
        assert engine.readiness()["ready"] is False
        token = HTTP_TENANT.set(("local", False))
        try:
            held = engine.create("Supply delivery")
        finally:
            HTTP_TENANT.reset(token)
        assert held.lifecycle is MissionRequestLifecycle.BLOCKED and not ctrl.submitted
        assert held.issues == ("passage_index_unavailable",)
        broken.clear()
        wait_for(lambda: worker.status() == "ready")
        assert engine.readiness()["ready"] is True
    assert worker.status() == "stopped"
    with closing(engine.acquire_http_service_lock()):
        assert not worker.permits()


def test_scoped_index_never_claims_complete_on_a_partial_catalog() -> None:
    """A limited page cannot turn into a positive readiness signal."""
    reader = reader_for([ACTIVE], [], scope=SCOPE, scene=SCENE, query_limit=1)
    with pytest.raises(GroundingReadError, match="incomplete"):
        reader.refresh_failure_index()


def test_service_binds_scope_and_rejects_unsafe_implicit_choices(tmp_path: Path) -> None:
    """The default service stays disabled and an explicit dedicated config is closed."""
    config = (
        Path("config/mission-service.toml")
        .read_text()
        .replace(
            "grounding_world_payload_schemas = []",
            'grounding_world_payload_schemas = ["roboguide.world.passage-state/v0.1"]',
        )
        .replace(
            "grounding_memory_content_schemas = []",
            'grounding_memory_content_schemas = ["roboguide.memory.failure-episode/v0.2"]',
        )
    )
    profile = dict(tenant="local", interval_seconds=5, batch_size=16)
    scope = dict(
        operation_contract="object.relocate@v1",
        robot_kind="wheeled",
        origin="stores",
        destination="ward",
        cargo_loaded=True,
    )

    def table(values: dict[str, object]) -> str:
        """Serialize the short inline settings without environment secrets."""
        return "{" + ", ".join(f"{k} = {json.dumps(v)}" for k, v in values.items()) + "}"

    extra = [
        "grounding_failure_refresh = " + table(profile),
        "grounding_passage_scope = " + table(scope),
        "grounding_failure_index_enabled = true",
        'grounding_admitted_memory_providers = ["embodied-store"]',
        'grounding_scene_topology_path = "scenarios/hospital-supply-loop-v0.1/scene-topology.json"',
        'grounding_expected_world_digest = "sha256:' + "1" * 64 + '"',
    ]
    document = config.replace("[service]", "[service]\n" + "\n".join(extra))
    path = tmp_path / "service.toml"
    path.write_text(document)
    settings = load_service_settings(path, repository_root=Path.cwd())
    assert settings.grounding_passage_scope == SCOPE
    assert settings.grounding_failure_refresh == FailureRefreshPolicy("local", 5, 16)
    for bad in (
        document.replace('tenant = "local"', 'tenant = "*"'),
        document.replace('tenant = "local"', 'tenant = "foreign"'),
        document.replace("batch_size = 16", "batch_size = 65"),
        document.replace("cargo_loaded = true", "cargo_loaded = 1"),
        document.replace('["embodied-store"]', "[]"),
        document.replace(extra[2], ""),
        document.replace(extra[4], ""),
        document.replace(extra[5], ""),
        document.replace("[service]", "[service]\ngrounding_memory_query_limit = 10"),
    ):
        path.write_text(bad)
        with pytest.raises(MissionServiceConfigError):
            load_service_settings(path, repository_root=Path.cwd())
    path.write_text(document.replace(", cargo_loaded = true", ""))
    unknown = load_service_settings(path, repository_root=Path.cwd()).grounding_passage_scope
    assert unknown and unknown.task.cargo_loaded is None
