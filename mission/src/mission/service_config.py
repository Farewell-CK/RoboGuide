"""Validated deployment configuration for the Mission Request service."""

from __future__ import annotations

import re
import ssl
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from mission.approval import ApprovalPolicy, ApprovalRule, ApprovalScalar
from mission.embodied_evidence import FAILURE_EPISODE_V2_SCHEMA, PASSAGE_STATE_SCHEMA
from mission.failure_index import FailureDeadline
from mission.failure_refresh import FailureRefreshPolicy
from mission.passage_planning import PassageScope, PassageTask

_DEFAULT_ARTIFACT_ENDPOINT = "http://127.0.0.1:8090"
_DEFAULT_GROUNDING_TIMEOUT_SECONDS = 5.0
_DEFAULT_GROUNDING_ACQUISITION_ATTEMPTS = 2
_DEFAULT_MAX_GROUNDING_STATE_EVIDENCE = 64
_DEFAULT_MAX_GROUNDING_MEMORY_EVIDENCE = 32
_DEFAULT_MAX_GROUNDING_GAPS = 32


class MissionServiceConfigError(ValueError):
    """Report an invalid Mission Service deployment setting."""


@dataclass(frozen=True, slots=True)
class MissionServiceSettings:
    """Contain fixed listener, storage, Controller, and risk-policy settings."""

    listen_host: str
    listen_port: int
    state_db: Path
    controller_endpoint: str
    controller_timeout_seconds: float
    artifact_endpoint: str
    grounding_timeout_seconds: float
    grounding_acquisition_attempts: int
    max_grounding_state_evidence: int
    max_grounding_memory_evidence: int
    max_grounding_gaps: int
    grounding_world_payload_schemas: frozenset[str]
    grounding_semantic_evidence_path: Path | None
    grounding_planning_world_evidence_path: Path | None
    grounding_planning_world_evidence_required: bool
    execution_profile_path: Path | None
    planning_profile_path: Path | None
    execution_planning_evidence_path: Path | None
    execution_planning_evidence_required: bool
    max_request_bytes: int
    approval_policy: ApprovalPolicy
    grounding_failure_index_enabled: bool = False
    grounding_failure_refresh: FailureRefreshPolicy | None = None
    grounding_passage_scope: PassageScope | None = None
    grounding_failure_deadlines: tuple[FailureDeadline, ...] = ()
    grounding_admitted_memory_providers: frozenset[str] | None = None
    grounding_expected_world_digest: str | None = None
    grounding_memory_content_schemas: frozenset[str] = frozenset()
    entity_planning_enabled: bool = False
    controller_preflight_enabled: bool = False
    max_deployment_recovery_attempts: int = 0
    deployment_recovery_timeout_ms: int = 900_000
    mtls_server_cert: Path | None = None
    mtls_server_key: Path | None = None
    mtls_client_ca: Path | None = None
    mtls_role_map: Path | None = None
    controller_client_cert: Path | None = None
    controller_client_key: Path | None = None
    controller_client_ca: Path | None = None
    artifact_client_cert: Path | None = None
    artifact_client_key: Path | None = None
    artifact_client_ca: Path | None = None
    connection_limit: int = 128
    connection_timeout_seconds: float = 35.0
    posture_verifier_enabled: bool = False
    posture_verifier_source_id: str = ""
    posture_verifier_source_revision: int = 1
    posture_verifier_tenant_id: str = ""
    verifier_client_cert: Path | None = None
    verifier_client_key: Path | None = None
    verifier_client_ca: Path | None = None
    grounding_scene_topology_path: Path | None = None
    grounding_memory_query_limit: int | None = None
    verify_grounding_freshness_on_approval: bool = False
    allow_prevalidated_plan_submission: bool = False

    @property
    def approval_required_contracts(self) -> frozenset[str]:
        """Return unconditional operation rules through the legacy diagnostics view."""
        return frozenset(
            rule.operation
            for rule in self.approval_policy.rules
            if not rule.parameter_equals
            and not rule.objective_contains
            and not rule.grounded_constraint_contains
        )


def load_service_settings(
    path: Path, *, repository_root: Path | None = None
) -> MissionServiceSettings:
    """Load deployment settings and reject unsafe endpoints or ambiguous contracts."""
    with path.open("rb") as source:
        raw = tomllib.load(source)
    service = _table(raw.get("service"), "service")
    host = _text(service, "listen_host")
    port = _positive_integer(service, "listen_port")
    if port > 65_535:
        raise MissionServiceConfigError("service.listen_port exceeds 65535")
    endpoint = _text(service, "controller_endpoint").rstrip("/")
    _validate_origin(endpoint, "controller_endpoint")
    artifact_endpoint = _optional_text(
        service, "artifact_endpoint", _DEFAULT_ARTIFACT_ENDPOINT
    ).rstrip("/")
    _validate_origin(artifact_endpoint, "artifact_endpoint")
    root = repository_root if repository_root is not None else path.parent.parent
    controller_tls = _client_profile(service, "controller", endpoint, root)
    entity_planning = _optional_bool(service, "entity_planning_enabled", False)
    if entity_planning and not all(controller_tls):
        raise MissionServiceConfigError("entity planning requires Controller mTLS")
    artifact_tls = _client_profile(service, "artifact", artifact_endpoint, root)
    verifier_enabled = _optional_bool(service, "posture_verifier_enabled", False)
    verifier_tls = (
        _client_profile(service, "verifier", endpoint, root)
        if verifier_enabled
        else (None, None, None)
    )
    verifier_source = _optional_text(service, "posture_verifier_source_id", "")
    verifier_tenant = _optional_text(service, "posture_verifier_tenant_id", "")
    verifier_revision = _optional_positive_integer(service, "posture_verifier_source_revision", 1)
    if verifier_enabled:
        if (
            not verifier_source
            or not verifier_tenant
            or verifier_tenant == "*"
            or urlparse(endpoint).scheme != "https"
            or not all(verifier_tls)
        ):
            raise MissionServiceConfigError(
                "posture verifier requires HTTPS, independent mTLS and an explicit source/tenant"
            )
        assert verifier_tls[0] is not None
        if controller_tls[0] is not None and _certificate_bytes(
            verifier_tls[0]
        ) == _certificate_bytes(controller_tls[0]):
            raise MissionServiceConfigError(
                "posture verifier must use an independent restricted certificate"
            )
    mtls_paths = tuple(
        _optional_path(service, key, root=root)
        for key in (
            "mtls_server_cert",
            "mtls_server_key",
            "mtls_client_ca",
            "mtls_role_map",
        )
    )
    if any(item is not None for item in mtls_paths) and not all(
        item is not None for item in mtls_paths
    ):
        raise MissionServiceConfigError(
            "service mTLS requires mtls_server_cert, mtls_server_key, "
            "mtls_client_ca and mtls_role_map"
        )
    if not _is_loopback_host(host) and not all(item is not None for item in mtls_paths):
        raise MissionServiceConfigError(
            "non-loopback Mission Service requires the complete mTLS profile"
        )
    if all(item is not None for item in mtls_paths) and any(
        not item.is_file() for item in mtls_paths if item is not None
    ):
        raise MissionServiceConfigError("Mission Service mTLS profile contains a missing file")
    approval_policy = _approval_policy(service)
    planning_world_path = _optional_path(service, "grounding_planning_world_evidence_path", root)
    planning_world_required = service.get("grounding_planning_world_evidence_required", False)
    if not isinstance(planning_world_required, bool):
        raise MissionServiceConfigError(
            "service.grounding_planning_world_evidence_required must be a Boolean"
        )
    if planning_world_required and planning_world_path is None:
        raise MissionServiceConfigError("required planning world evidence needs a configured path")
    execution_planning_path = _optional_path(service, "execution_planning_evidence_path", root)
    execution_planning_required = _optional_bool(
        service, "execution_planning_evidence_required", False
    )
    if execution_planning_required and execution_planning_path is None:
        raise MissionServiceConfigError(
            "required execution planning evidence needs a configured path"
        )
    preflight = service.get("controller_preflight_enabled", False)
    if not isinstance(preflight, bool):
        raise MissionServiceConfigError("service.controller_preflight_enabled must be a Boolean")
    recovery_attempts = service.get("max_deployment_recovery_attempts", 0)
    recovery_timeout = service.get("deployment_recovery_timeout_ms", 900_000)
    if type(recovery_attempts) is not int or not 0 <= recovery_attempts <= 3:
        raise MissionServiceConfigError(
            "service.max_deployment_recovery_attempts must be between 0 and 3"
        )
    if type(recovery_timeout) is not int or not 0 < recovery_timeout <= 900_000:
        raise MissionServiceConfigError(
            "service.deployment_recovery_timeout_ms must be between 1 and 900000"
        )
    if recovery_attempts and not preflight:
        raise MissionServiceConfigError("deployment recovery requires Controller preflight")
    connection_limit = _optional_positive_integer(service, "connection_limit", 128)
    if connection_limit > 1024:
        raise MissionServiceConfigError("service.connection_limit must be between 1 and 1024")
    connection_timeout = _optional_positive_number(service, "connection_timeout_seconds", 35.0)
    if connection_timeout > 900:
        raise MissionServiceConfigError("service.connection_timeout_seconds must be at most 900")
    world_digest = (
        _optional_text(service, "grounding_expected_world_digest", "")
        if "grounding_expected_world_digest" in service
        else None
    )
    if world_digest is not None and not re.fullmatch(r"sha256:[0-9a-f]{64}", world_digest):
        raise MissionServiceConfigError("invalid grounding_expected_world_digest")
    index_enabled = _optional_bool(service, "grounding_failure_index_enabled", False)
    scope = _passage_scope(service)
    refresh = _refresh_policy(service)
    if (scope or refresh) and (
        not index_enabled or not _optional_text_set(service, "grounding_admitted_memory_providers")
    ):
        raise MissionServiceConfigError(
            "passage scope and refresh require indexing and explicit providers"
        )
    if scope and (
        not world_digest
        or "grounding_scene_topology_path" not in service
        or PASSAGE_STATE_SCHEMA
        not in _optional_text_set(service, "grounding_world_payload_schemas")
    ):
        raise MissionServiceConfigError(
            "passage scope requires topology, World passage admission and a world digest"
        )
    if refresh and "grounding_memory_query_limit" in service:
        raise MissionServiceConfigError("failure refresh requires an unlimited catalog query")
    deadlines = _failure_deadlines(service.get("grounding_failure_deadlines", []))
    if (deadlines or index_enabled) and FAILURE_EPISODE_V2_SCHEMA not in _optional_text_set(
        service, "grounding_memory_content_schemas"
    ):
        raise MissionServiceConfigError("failure indexing requires failure-episode/v0.2")
    return MissionServiceSettings(
        grounding_failure_index_enabled=index_enabled,
        grounding_failure_refresh=refresh,
        grounding_passage_scope=scope,
        grounding_failure_deadlines=deadlines,
        grounding_expected_world_digest=world_digest,
        grounding_admitted_memory_providers=_optional_text_set(
            service, "grounding_admitted_memory_providers"
        )
        if "grounding_admitted_memory_providers" in service
        else None,
        listen_host=host,
        listen_port=port,
        state_db=(root / _text(service, "state_db")).resolve(),
        controller_endpoint=endpoint,
        controller_timeout_seconds=_positive_number(service, "controller_timeout_seconds"),
        artifact_endpoint=artifact_endpoint,
        grounding_timeout_seconds=_optional_positive_number(
            service, "grounding_timeout_seconds", _DEFAULT_GROUNDING_TIMEOUT_SECONDS
        ),
        grounding_acquisition_attempts=_optional_positive_integer(
            service,
            "grounding_acquisition_attempts",
            _DEFAULT_GROUNDING_ACQUISITION_ATTEMPTS,
        ),
        max_grounding_state_evidence=_optional_positive_integer(
            service, "max_grounding_state_evidence", _DEFAULT_MAX_GROUNDING_STATE_EVIDENCE
        ),
        max_grounding_memory_evidence=_optional_positive_integer(
            service, "max_grounding_memory_evidence", _DEFAULT_MAX_GROUNDING_MEMORY_EVIDENCE
        ),
        max_grounding_gaps=_optional_positive_integer(
            service, "max_grounding_gaps", _DEFAULT_MAX_GROUNDING_GAPS
        ),
        grounding_world_payload_schemas=_optional_text_set(
            service, "grounding_world_payload_schemas"
        ),
        grounding_memory_content_schemas=_optional_text_set(
            service, "grounding_memory_content_schemas"
        ),
        grounding_semantic_evidence_path=_optional_path(
            service, "grounding_semantic_evidence_path", root
        ),
        grounding_planning_world_evidence_path=planning_world_path,
        grounding_planning_world_evidence_required=planning_world_required,
        execution_profile_path=_optional_path(service, "execution_profile_path", root),
        planning_profile_path=_optional_path(service, "planning_profile_path", root),
        execution_planning_evidence_path=execution_planning_path,
        execution_planning_evidence_required=execution_planning_required,
        max_request_bytes=_positive_integer(service, "max_request_bytes"),
        approval_policy=approval_policy,
        connection_limit=connection_limit,
        connection_timeout_seconds=connection_timeout,
        entity_planning_enabled=entity_planning,
        controller_preflight_enabled=preflight,
        max_deployment_recovery_attempts=recovery_attempts,
        deployment_recovery_timeout_ms=recovery_timeout,
        mtls_server_cert=mtls_paths[0],
        mtls_server_key=mtls_paths[1],
        mtls_client_ca=mtls_paths[2],
        mtls_role_map=mtls_paths[3],
        controller_client_cert=controller_tls[0],
        controller_client_key=controller_tls[1],
        controller_client_ca=controller_tls[2],
        artifact_client_cert=artifact_tls[0],
        artifact_client_key=artifact_tls[1],
        artifact_client_ca=artifact_tls[2],
        posture_verifier_enabled=verifier_enabled,
        posture_verifier_source_id=verifier_source,
        posture_verifier_source_revision=verifier_revision,
        posture_verifier_tenant_id=verifier_tenant,
        verifier_client_cert=verifier_tls[0],
        verifier_client_key=verifier_tls[1],
        verifier_client_ca=verifier_tls[2],
        grounding_scene_topology_path=_optional_path(
            service, "grounding_scene_topology_path", root
        ),
        grounding_memory_query_limit=(
            _positive_integer(service, "grounding_memory_query_limit")
            if "grounding_memory_query_limit" in service
            else None
        ),
        verify_grounding_freshness_on_approval=_optional_bool(
            service, "verify_grounding_freshness_on_approval", False
        ),
        allow_prevalidated_plan_submission=_optional_bool(
            service, "allow_prevalidated_plan_submission", False
        ),
    )


def _certificate_bytes(path: Path) -> bytes:
    """Compare actual first PEM certificate identity rather than configurable filenames."""
    text = path.read_text(encoding="ascii")
    end = text.find("-----END CERTIFICATE-----")
    if end < 0:
        raise MissionServiceConfigError("verifier client certificate is not PEM")
    try:
        return ssl.PEM_cert_to_DER_cert(text[: end + len("-----END CERTIFICATE-----")])
    except ValueError as error:
        raise MissionServiceConfigError("verifier client certificate is invalid") from error


def _client_profile(
    service: Mapping[str, object], prefix: str, endpoint: str, root: Path
) -> tuple[Path | None, Path | None, Path | None]:
    """Require an exact complete TLS identity for each HTTPS or remotely hosted authority."""
    cert, key, ca = (
        _optional_path(service, f"{prefix}_client_{field}", root) for field in ("cert", "key", "ca")
    )
    parsed = urlparse(endpoint)
    remote = not _is_loopback_host(parsed.hostname or "")
    configured = any(path is not None for path in (cert, key, ca))
    if remote and parsed.scheme != "https":
        raise MissionServiceConfigError(f"remote {prefix} endpoint requires HTTPS and mTLS")
    if configured or parsed.scheme == "https":
        if parsed.scheme != "https" or not all(
            path is not None and path.is_file() for path in (cert, key, ca)
        ):
            raise MissionServiceConfigError(
                f"{prefix} HTTPS requires client cert, key and CA files"
            )
    return cert, key, ca


def _validate_origin(value: str, key: str) -> None:
    """Reject credentials, paths, redirects-by-configuration, and ambiguous HTTP origins."""
    parsed = urlparse(value)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
    ):
        raise MissionServiceConfigError(f"service.{key} must be a fixed HTTP(S) origin")


def _is_loopback_host(value: str) -> bool:
    """Return whether a listener host is an explicitly local deployment endpoint."""
    if value.lower() == "localhost":
        return True
    try:
        import ipaddress

        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False


def _table(value: object, path: str) -> dict[str, object]:
    """Return a string-keyed TOML table or reject the deployment file."""
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise MissionServiceConfigError(f"{path} must be a table")
    return value


def _text(table: Mapping[str, object], key: str) -> str:
    """Read one required nonblank deployment text value."""
    value = table.get(key)
    if not isinstance(value, str) or not value.strip():
        raise MissionServiceConfigError(f"service.{key} must be nonblank text")
    return value


def _optional_text(table: Mapping[str, object], key: str, default: str) -> str:
    """Read an additive text setting while preserving compatible local defaults."""
    if key not in table:
        return default
    return _text(table, key)


def _optional_bool(table: Mapping[str, object], key: str, default: bool) -> bool:
    """Read an additive Boolean setting without truthy coercion."""
    if key not in table:
        return default
    value = table[key]
    if not isinstance(value, bool):
        raise MissionServiceConfigError(f"service.{key} must be a Boolean")
    return value


def _optional_path(table: Mapping[str, object], key: str, root: Path) -> Path | None:
    """Resolve one fixed local evidence path without accepting request-controlled input."""
    if key not in table:
        return None
    return (root / _text(table, key)).resolve()


def _positive_integer(table: Mapping[str, object], key: str) -> int:
    """Read one strictly positive integer without Boolean coercion."""
    value = table.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise MissionServiceConfigError(f"service.{key} must be a positive integer")
    return value


def _optional_positive_integer(table: Mapping[str, object], key: str, default: int) -> int:
    """Read an additive positive integer setting or its bounded default."""
    if key not in table:
        return default
    return _positive_integer(table, key)


def _positive_number(table: Mapping[str, object], key: str) -> float:
    """Read one strictly positive request timeout."""
    value = table.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        raise MissionServiceConfigError(f"service.{key} must be positive")
    return float(value)


def _optional_positive_number(table: Mapping[str, object], key: str, default: float) -> float:
    """Read an additive positive numeric setting or its bounded default."""
    if key not in table:
        return default
    return _positive_number(table, key)


def _optional_text_set(table: Mapping[str, object], key: str) -> frozenset[str]:
    """Read an optional duplicate-free set of explicitly admitted schema identities."""
    if key not in table:
        return frozenset()
    value = table.get(key)
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raise MissionServiceConfigError(f"service.{key} must contain nonblank text")
    if len(value) != len(set(value)):
        raise MissionServiceConfigError(f"service.{key} must not contain duplicates")
    return frozenset(value)


def _valid_contract(value: str) -> bool:
    """Return whether a configured risk selector uses canonical last-dot identity."""
    qualified, separator, version = value.rpartition("@")
    namespace, dot, name = qualified.rpartition(".")
    return bool(
        separator
        and dot
        and version
        and "@" not in qualified
        and "@" not in version
        and name
        and "." not in name
        and namespace
        and all(
            segment and not any(character.isspace() for character in segment)
            for segment in namespace.split(".")
        )
        and not any(character.isspace() for character in name + version)
    )


def _approval_policy(service: Mapping[str, object]) -> ApprovalPolicy:
    """Parse current structured rules or normalize the legacy contract list."""
    rules_value = service.get("approval_rules")
    contracts_value = service.get("approval_required_contracts")
    if rules_value is not None and contracts_value is not None:
        raise MissionServiceConfigError(
            "service cannot define both approval_rules and approval_required_contracts"
        )
    if rules_value is None:
        if not isinstance(contracts_value, list) or not all(
            isinstance(contract, str) and _valid_contract(contract) for contract in contracts_value
        ):
            raise MissionServiceConfigError(
                "service.approval_required_contracts must contain canonical contracts"
            )
        return ApprovalPolicy.from_contracts(frozenset(contracts_value))
    if not isinstance(rules_value, list):
        raise MissionServiceConfigError("service.approval_rules must be an array of tables")
    rules = tuple(
        _approval_rule(value, f"service.approval_rules[{index}]")
        for index, value in enumerate(rules_value)
    )
    try:
        return ApprovalPolicy(rules)
    except ValueError as error:
        raise MissionServiceConfigError(str(error)) from error


def _approval_rule(value: object, path: str) -> ApprovalRule:
    """Parse one closed context-aware approval rule from deployment configuration."""
    rule = _table(value, path)
    expected = {
        "id",
        "operation",
        "parameter_equals",
        "objective_contains",
        "grounded_constraint_contains",
    }
    if set(rule) != expected:
        raise MissionServiceConfigError(f"{path} fields must be {sorted(expected)}")
    operation = rule.get("operation")
    if not isinstance(operation, str) or not _valid_contract(operation):
        raise MissionServiceConfigError(f"{path}.operation must be canonical")
    parameters = _table(rule.get("parameter_equals"), f"{path}.parameter_equals")
    parameter_values: list[tuple[str, ApprovalScalar]] = []
    for name, parameter in parameters.items():
        if (
            not name.strip()
            or isinstance(parameter, (list, dict))
            or parameter is None
            or not isinstance(parameter, str | int | float | bool)
        ):
            raise MissionServiceConfigError(f"{path}.parameter_equals must contain scalars")
        parameter_values.append((name, parameter))
    try:
        return ApprovalRule(
            rule_id=_rule_text(rule, "id", path),
            operation=operation,
            parameter_equals=tuple(sorted(parameter_values)),
            objective_contains=_rule_text_array(rule, "objective_contains", path),
            grounded_constraint_contains=_rule_text_array(
                rule, "grounded_constraint_contains", path
            ),
        )
    except ValueError as error:
        raise MissionServiceConfigError(str(error)) from error


def _rule_text(rule: Mapping[str, object], key: str, path: str) -> str:
    """Read one nonblank approval-rule string with an exact diagnostic path."""
    value = rule.get(key)
    if not isinstance(value, str) or not value.strip():
        raise MissionServiceConfigError(f"{path}.{key} must be nonblank text")
    return value


def _rule_text_array(rule: Mapping[str, object], key: str, path: str) -> tuple[str, ...]:
    """Read one approval-rule text array while rejecting empty predicates."""
    value = rule.get(key)
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raise MissionServiceConfigError(f"{path}.{key} must contain nonblank text")
    return tuple(value)


def _failure_deadlines(value: object) -> tuple[FailureDeadline, ...]:
    """Load explicit MI-clock deadlines for immutable failure digests."""
    if not isinstance(value, list):
        raise MissionServiceConfigError("grounding_failure_deadlines must be an array")
    rules: dict[str, FailureDeadline] = {}
    for row in value:
        if not isinstance(row, dict) or set(row) != {"digest", "review_at_ms", "expires_at_ms"}:
            raise MissionServiceConfigError("invalid failure deadline fields")
        try:
            rule = FailureDeadline(row["digest"], row["review_at_ms"], row["expires_at_ms"])
        except (TypeError, ValueError) as error:
            raise MissionServiceConfigError("invalid failure deadline") from error
        if rule.digest in rules:
            raise MissionServiceConfigError("duplicate failure deadline")
        rules[rule.digest] = rule
    return tuple(rules.values())


def _passage_scope(service: Mapping[str, object]) -> PassageScope | None:
    """Bind a dedicated single-crossing deployment without deriving facts from prompts."""
    if "grounding_passage_scope" not in service:
        return None
    raw = service["grounding_passage_scope"]
    required = {"operation_contract", "robot_kind", "origin", "destination"}
    if not isinstance(raw, dict) or not required <= set(raw) <= required | {"cargo_loaded"}:
        raise MissionServiceConfigError("invalid grounding_passage_scope fields")
    op = _text(raw, "operation_contract")
    robot = _text(raw, "robot_kind")
    origin = _text(raw, "origin")
    destination = _text(raw, "destination")
    load = raw.get("cargo_loaded")
    if (
        not _valid_contract(op)
        or robot not in {"quadruped", "wheeled", "drone", "manipulator", "other"}
        or load is not None
        and type(load) is not bool
        or origin == destination
    ):
        raise MissionServiceConfigError("invalid grounding_passage_scope")
    return PassageScope(PassageTask(op, robot, load), origin, destination)


def _refresh_policy(service: Mapping[str, object]) -> FailureRefreshPolicy | None:
    """Read an explicit service tenant, independent of HTTP caller headers."""
    if "grounding_failure_refresh" not in service:
        return None
    raw = service["grounding_failure_refresh"]
    if not isinstance(raw, dict) or set(raw) - {"tenant", "interval_seconds", "batch_size"}:
        raise MissionServiceConfigError("invalid grounding_failure_refresh fields")
    try:
        policy = FailureRefreshPolicy(
            _text(raw, "tenant"),
            _optional_positive_integer(raw, "interval_seconds", 30),
            _optional_positive_integer(raw, "batch_size", 32),
        )
    except ValueError as error:
        raise MissionServiceConfigError("invalid grounding_failure_refresh policy") from error
    if policy.tenant != "local" and "mtls_server_cert" not in service:
        raise MissionServiceConfigError("loopback failure refresh requires the local tenant")
    return policy
