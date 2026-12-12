"""Tests for Mission Service deployment and risk-policy configuration."""

from __future__ import annotations

from pathlib import Path

import pytest
from mission.service_config import MissionServiceConfigError, load_service_settings


def test_repository_service_configuration_is_local_and_nonsecret() -> None:
    """The committed service config uses local endpoints and canonical risk contracts."""
    path = Path("config/mission-service.toml")
    settings = load_service_settings(path, repository_root=Path.cwd())
    assert settings.listen_port == 8070
    assert settings.controller_endpoint == "http://127.0.0.1:8080"
    assert settings.controller_preflight_enabled is False
    assert settings.max_deployment_recovery_attempts == 0
    assert settings.artifact_endpoint == "http://127.0.0.1:8090"
    assert settings.grounding_acquisition_attempts == 2
    assert settings.max_grounding_state_evidence == 64
    assert settings.max_grounding_memory_evidence == 32
    assert settings.max_grounding_gaps == 32
    assert settings.grounding_world_payload_schemas == frozenset()
    assert "spatial.map.import@v0" in settings.approval_required_contracts
    assert [rule.rule_id for rule in settings.approval_policy.rules] == [
        "mobility-move",
        "spatial-map-build",
        "spatial-map-import",
    ]
    assert "password" not in path.read_text(encoding="utf-8").lower()
    assert settings.posture_verifier_enabled is False
    assert settings.verifier_client_cert is None


def test_posture_verifier_cannot_inherit_plain_loopback_operator(tmp_path: Path) -> None:
    """Even local observation workers require an explicitly restricted certificate identity."""
    path = tmp_path / "service.toml"
    text = Path("config/mission-service.toml").read_text(encoding="utf-8")
    path.write_text(text.replace("[service]", "[service]\nposture_verifier_enabled = true"))
    with pytest.raises(MissionServiceConfigError, match="independent mTLS"):
        load_service_settings(path, repository_root=tmp_path)


def test_posture_verifier_rejects_operator_certificate_under_another_filename(
    tmp_path: Path,
) -> None:
    """Changing the PEM filename cannot turn the operator into a separate verifier principal."""
    pem = "-----BEGIN CERTIFICATE-----\nAQID\n-----END CERTIFICATE-----\n"
    for name in ("operator.crt", "verifier.crt", "ca.crt"):
        (tmp_path / name).write_text(pem)
    (tmp_path / "key.pem").write_text("fixture-only")
    text = Path("config/mission-service.toml").read_text(encoding="utf-8")
    text = text.replace(
        'controller_endpoint = "http://127.0.0.1:8080"',
        'controller_endpoint = "https://127.0.0.1:8080"',
    )
    text = text.replace(
        "[service]",
        """[service]
posture_verifier_enabled = true
posture_verifier_source_id = "posture-test"
posture_verifier_tenant_id = "local"
controller_client_cert = "operator.crt"
controller_client_key = "key.pem"
controller_client_ca = "ca.crt"
verifier_client_cert = "verifier.crt"
verifier_client_key = "key.pem"
verifier_client_ca = "ca.crt"
""",
    )
    path = tmp_path / "service.toml"
    path.write_text(text)
    with pytest.raises(MissionServiceConfigError, match="independent restricted certificate"):
        load_service_settings(path, repository_root=tmp_path)


def test_shared_world_service_configuration_selects_deployment_execution_profile() -> None:
    """The shared-world Mission Service loads its fixed profile through deployment config."""
    settings = load_service_settings(
        Path("scenarios/e1-shared-world-episode-51/mission-service-b1.toml"),
        repository_root=Path.cwd(),
    )
    assert (
        settings.execution_profile_path
        == (Path.cwd() / "scenarios/e1-shared-world-episode-51/execution-profile.json").resolve()
    )
    assert (
        settings.planning_profile_path
        == (Path.cwd() / "scenarios/e1-shared-world-episode-51/planning-profile.json").resolve()
    )
    assert (
        settings.grounding_planning_world_evidence_path
        == (Path.cwd() / "PLANNING_WORLD_EVIDENCE_PLACEHOLDER").resolve()
    )
    assert settings.grounding_planning_world_evidence_required is True


def test_execution_planning_evidence_requirement_is_explicit() -> None:
    """Live templates can require reset evidence without changing legacy service defaults."""
    perception = load_service_settings(
        Path("scenarios/e1-shared-world-perception/mission-service-b1.toml"),
        repository_root=Path.cwd(),
    )
    legacy = load_service_settings(Path("config/mission-service.toml"), repository_root=Path.cwd())
    assert perception.execution_planning_evidence_path is not None
    assert perception.execution_planning_evidence_required is False
    assert legacy.execution_planning_evidence_path is None
    assert legacy.execution_planning_evidence_required is False


def test_required_execution_planning_evidence_needs_a_fixed_path(tmp_path: Path) -> None:
    """A required declaration cannot be enabled without a source path."""
    path = tmp_path / "service.toml"
    path.write_text(
        """
[service]
listen_host = "127.0.0.1"
listen_port = 8070
state_db = "requests.sqlite3"
controller_endpoint = "http://127.0.0.1:8080"
controller_timeout_seconds = 30
max_request_bytes = 1024
execution_planning_evidence_required = true
approval_required_contracts = []
""",
        encoding="utf-8",
    )
    with pytest.raises(MissionServiceConfigError, match="needs a configured path"):
        load_service_settings(path, repository_root=tmp_path)


def test_non_loopback_listener_requires_complete_mtls_profile(tmp_path: Path) -> None:
    """A remotely bound Mission Service cannot silently run as an unauthenticated listener."""
    path = tmp_path / "service.toml"
    path.write_text(
        """
[service]
listen_host = "192.0.2.10"
listen_port = 8070
state_db = "requests.sqlite3"
controller_endpoint = "http://127.0.0.1:8080"
controller_timeout_seconds = 30
max_request_bytes = 1024
approval_required_contracts = []
""",
        encoding="utf-8",
    )
    with pytest.raises(MissionServiceConfigError, match="non-loopback"):
        load_service_settings(path, repository_root=tmp_path)


def test_partial_mtls_profile_is_rejected(tmp_path: Path) -> None:
    """A partial Mission Service mTLS declaration cannot create an ambiguous security mode."""
    path = tmp_path / "service.toml"
    path.write_text(
        """
[service]
listen_host = "127.0.0.1"
listen_port = 8070
state_db = "requests.sqlite3"
controller_endpoint = "http://127.0.0.1:8080"
controller_timeout_seconds = 30
max_request_bytes = 1024
mtls_server_cert = "server.pem"
approval_required_contracts = []
""",
        encoding="utf-8",
    )
    with pytest.raises(MissionServiceConfigError, match="mTLS requires"):
        load_service_settings(path, repository_root=tmp_path)


@pytest.mark.parametrize("raw", ["true", "false", '"true"', "1"])
def test_controller_preflight_is_explicit_and_strictly_boolean(tmp_path: Path, raw: str) -> None:
    """Optional readiness cannot be silently enabled by truthy configuration values."""
    text = Path("config/mission-service.toml").read_text(encoding="utf-8")
    path = tmp_path / "service.toml"
    path.write_text(
        text.replace(
            "controller_preflight_enabled = false", f"controller_preflight_enabled = {raw}"
        )
    )
    if raw in {"true", "false"}:
        assert load_service_settings(
            path, repository_root=tmp_path
        ).controller_preflight_enabled is (raw == "true")
    else:
        with pytest.raises(MissionServiceConfigError, match="Boolean"):
            load_service_settings(path, repository_root=tmp_path)


@pytest.mark.parametrize("count", ["0", "2", "4", "-1", "true", '"2"'])
def test_deployment_agent_budget_is_explicit_bounded_and_requires_preflight(
    tmp_path: Path, count: str
) -> None:
    """Configuration cannot introduce unbounded model retries or silently skip Control feedback."""
    text = Path("config/mission-service.toml").read_text()
    path = tmp_path / "service.toml"
    path.write_text(
        text.replace(
            "controller_preflight_enabled = false", "controller_preflight_enabled = true"
        ).replace(
            "max_deployment_recovery_attempts = 0", f"max_deployment_recovery_attempts = {count}"
        )
    )
    if count in {"0", "2"}:
        assert load_service_settings(
            path, repository_root=tmp_path
        ).max_deployment_recovery_attempts == int(count)
    else:
        with pytest.raises(MissionServiceConfigError, match="between 0 and 3"):
            load_service_settings(path, repository_root=tmp_path)
    path.write_text(
        text.replace("max_deployment_recovery_attempts = 0", "max_deployment_recovery_attempts = 1")
    )
    with pytest.raises(MissionServiceConfigError, match="requires Controller preflight"):
        load_service_settings(path, repository_root=tmp_path)


@pytest.mark.parametrize("raw", ["true", '"yes"'])
def test_required_planning_world_configuration_needs_exact_boolean_and_path(
    tmp_path: Path, raw: str
) -> None:
    """Required evidence cannot be enabled ambiguously or without its fixed source."""
    path = tmp_path / "mission-service.toml"
    text = Path("config/mission-service.toml").read_text(encoding="utf-8")
    path.write_text(
        text.replace("[service]", f"[service]\ngrounding_planning_world_evidence_required = {raw}"),
        encoding="utf-8",
    )
    with pytest.raises(MissionServiceConfigError, match="required planning world|Boolean"):
        load_service_settings(path, repository_root=tmp_path)


def test_service_configuration_rejects_ambiguous_risk_contract(tmp_path: Path) -> None:
    """Risk policy cannot use a dotted name that disagrees with Node Config parsing."""
    path = tmp_path / "mission-service.toml"
    path.write_text(
        """
[service]
listen_host = "127.0.0.1"
listen_port = 8070
state_db = "requests.sqlite3"
controller_endpoint = "http://127.0.0.1:8080"
controller_timeout_seconds = 30
max_request_bytes = 1024
approval_required_contracts = ["spatial@map.build@v0"]
""",
        encoding="utf-8",
    )
    with pytest.raises(MissionServiceConfigError, match="canonical contracts"):
        load_service_settings(path, repository_root=tmp_path)


def test_service_configuration_loads_context_aware_approval_rule(tmp_path: Path) -> None:
    """Deployment policy preserves typed parameter and semantic context predicates."""
    path = tmp_path / "mission-service.toml"
    path.write_text(
        """
[service]
listen_host = "127.0.0.1"
listen_port = 8070
state_db = "requests.sqlite3"
controller_endpoint = "http://127.0.0.1:8080"
controller_timeout_seconds = 30
max_request_bytes = 1024

[[service.approval_rules]]
id = "hazardous-relocation"
operation = "object.relocate@v1"
parameter_equals = { object = "hazardous-device" }
objective_contains = ["restricted area"]
grounded_constraint_contains = ["supervisor approval"]
""",
        encoding="utf-8",
    )

    settings = load_service_settings(path, repository_root=tmp_path)
    rule = settings.approval_policy.rules[0]
    assert rule.parameter_equals == (("object", "hazardous-device"),)
    assert rule.objective_contains == ("restricted area",)
    assert rule.grounded_constraint_contains == ("supervisor approval",)


def test_service_configuration_rejects_duplicate_grounding_schema_admission(
    tmp_path: Path,
) -> None:
    """Global Mission grounding admission must be explicit and unambiguous."""
    path = tmp_path / "mission-service.toml"
    path.write_text(
        """
[service]
listen_host = "127.0.0.1"
listen_port = 8070
state_db = "requests.sqlite3"
controller_endpoint = "http://127.0.0.1:8080"
controller_timeout_seconds = 30
grounding_world_payload_schemas = ["place/v1", "place/v1"]
max_request_bytes = 1024
approval_required_contracts = []
""",
        encoding="utf-8",
    )

    with pytest.raises(MissionServiceConfigError, match="duplicates"):
        load_service_settings(path, repository_root=tmp_path)


def test_service_configuration_rejects_zero_grounding_attempts(tmp_path: Path) -> None:
    """Grounding acquisition must retain at least one strictly bounded read attempt."""
    path = tmp_path / "mission-service.toml"
    path.write_text(
        """
[service]
listen_host = "127.0.0.1"
listen_port = 8070
state_db = "requests.sqlite3"
controller_endpoint = "http://127.0.0.1:8080"
controller_timeout_seconds = 30
grounding_acquisition_attempts = 0
max_request_bytes = 1024
approval_required_contracts = []
""",
        encoding="utf-8",
    )

    with pytest.raises(MissionServiceConfigError, match="positive integer"):
        load_service_settings(path, repository_root=tmp_path)


def test_index_and_deadlines_are_explicit_service_options(tmp_path: Path) -> None:
    """Enforce scoped schema admission and reject unbound or duplicate review clocks."""
    config = Path("config/mission-service.toml").read_text()
    path = tmp_path / "service.toml"
    digest = "sha256:" + "c" * 64
    rule = f'{{digest="{digest}", review_at_ms=15, expires_at_ms=25}}'
    settings = (
        "grounding_failure_index_enabled = true\n" + f"grounding_failure_deadlines = [{rule}]"
    )
    config = config.replace("[service]", "[service]\n" + settings)
    path.write_text(config)
    with pytest.raises(MissionServiceConfigError, match="v0.2"):
        load_service_settings(path, repository_root=Path.cwd())
    config = config.replace(
        "grounding_memory_content_schemas = []",
        'grounding_memory_content_schemas = ["roboguide.memory.failure-episode/v0.2"]',
    )
    path.write_text(config)
    parsed = load_service_settings(path, repository_root=Path.cwd())
    assert parsed.grounding_failure_index_enabled
    assert parsed.grounding_failure_deadlines[0].phase(15) == "needs_review"
    for bad in [rule + "," + rule, rule.replace("=25", "=5"), rule.replace(digest, "other")]:
        path.write_text(config.replace(rule, bad))
        with pytest.raises(MissionServiceConfigError, match="deadline"):
            load_service_settings(path, repository_root=Path.cwd())
