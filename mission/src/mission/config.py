"""Validated Mission planner configuration with environment-only credentials."""

from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from mission.contract_values import (
    MISSION_PLAN_CAPACITY_VERSION,
    MISSION_PLAN_OBSERVATION_VIEW_VERSION,
)
from mission.provider_mission_plan import (
    ECHO_OBJECTIVE_PROFILE,
    HOST_OBJECTIVE_PROFILE,
    PROVIDER_PLAN_PROFILES,
)
from mission.review import ReviewPolicy
from mission.satisfaction_policy import MissionSatisfactionPolicy, MissionSatisfactionPolicyError


class MissionConfigError(ValueError):
    """Report an invalid or unsafe Mission planner configuration."""


@dataclass(frozen=True, slots=True)
class ProviderSettings:
    """Describe one Responses-compatible provider without storing its credential."""

    name: str
    base_url: str
    responses_path: str
    wire_api: str
    requires_openai_auth: bool
    api_key_env: str

    def endpoint(self, environment: Mapping[str, str]) -> str:
        """Build a safe Responses endpoint and reject remote plaintext HTTP by default."""
        parsed = urlparse(self.base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise MissionConfigError(f"invalid provider base_url: {self.base_url}")
        is_local = parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        allow_insecure = environment.get("ROBOGUIDE_ALLOW_INSECURE_LLM_HTTP") == "1"
        if parsed.scheme == "http" and not is_local and not allow_insecure:
            raise MissionConfigError(
                "remote plaintext LLM endpoint is disabled; use HTTPS, a localhost tunnel, "
                "or explicitly set ROBOGUIDE_ALLOW_INSECURE_LLM_HTTP=1"
            )
        return f"{self.base_url.rstrip('/')}/{self.responses_path.lstrip('/')}"

    def api_key(self, environment: Mapping[str, str]) -> str | None:
        """Read the provider credential from its configured environment variable."""
        value = environment.get(self.api_key_env)
        if self.requires_openai_auth and not value:
            raise MissionConfigError(f"required credential is missing: {self.api_key_env}")
        return value


@dataclass(frozen=True, slots=True)
class LlmSettings:
    """Configure model selection and bounded Responses request behavior."""

    model_provider: str
    model: str
    review_model: str
    reasoning_effort: str
    disable_response_storage: bool
    network_access: str
    timeout_seconds: float
    interpreter_model: str | None = None
    interpreter_reasoning_effort: str | None = None
    interpreter_service_tier: str | None = None
    interpreter_static_prefix_cache: bool = False
    planner_model: str | None = None
    planner_reasoning_effort: str | None = None
    planner_static_prefix_cache: bool = False
    review_reasoning_effort: str | None = None
    review_service_tier: str | None = None
    review_static_prefix_cache: bool = False
    repair_model: str | None = None
    repair_reasoning_effort: str | None = None
    repair_service_tier: str | None = None
    repair_static_prefix_cache: bool = False
    planner_service_tier: str | None = None
    compact_grounding_for_llm: bool = False
    enable_memory_briefing: bool = False
    static_provider_schema: bool = False
    planner_compact_output: bool = False
    max_http_retries: int = 2


@dataclass(frozen=True, slots=True)
class PromptSettings:
    """Select versioned interpreter, planner, and reviewer prompt assets independently of code."""

    version: str
    interpreter_path: Path
    planner_path: Path
    reviewer_path: Path
    repairer_path: Path
    host_objective_path: Path | None = None


@dataclass(frozen=True, slots=True)
class MissionSettings:
    """Contain validated Mission planner, contract, model, and provider settings."""

    planner: str
    contract_version: str
    schema_path: Path
    capability_catalog_path: Path
    review_enabled: bool
    max_repair_attempts: int
    prevalidation_recovery_attempts: int
    prompts: PromptSettings
    llm: LlmSettings
    provider: ProviderSettings
    satisfaction_policy: MissionSatisfactionPolicy | None = None
    provider_plan_profile: str = ECHO_OBJECTIVE_PROFILE
    review_policy: ReviewPolicy = ReviewPolicy.BLOCKING

    def __post_init__(self) -> None:
        """Refuse unknown output profiles before any Provider call or plan assembly."""
        if self.provider_plan_profile not in PROVIDER_PLAN_PROFILES:
            raise MissionConfigError("unsupported mission.provider_plan_profile")
        if not isinstance(self.review_policy, ReviewPolicy):
            raise MissionConfigError("unsupported mission.review_policy")
        if not self.review_enabled and self.review_policy is ReviewPolicy.ADVISORY:
            raise MissionConfigError(
                "mission.review_policy = 'advisory' requires mission.review_enabled = true"
            )
        if self.llm.planner_compact_output and (
            self.contract_version
            not in {MISSION_PLAN_CAPACITY_VERSION, MISSION_PLAN_OBSERVATION_VIEW_VERSION}
            or self.provider_plan_profile != HOST_OBJECTIVE_PROFILE
        ):
            raise MissionConfigError(
                "mission.llm.planner_compact_output requires MissionPlan v0.10 or v0.12 and "
                "host-objective-v1"
            )


def _table(value: object, path: str) -> dict[str, object]:
    """Return a TOML table or reject the value with a configuration path."""
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise MissionConfigError(f"{path} must be a table")
    return value


def _string(table: Mapping[str, object], key: str, path: str) -> str:
    """Read required nonblank text from one TOML table."""
    value = table.get(key)
    if not isinstance(value, str) or not value.strip():
        raise MissionConfigError(f"{path}.{key} must be nonblank text")
    return value


def _optional_string(table: Mapping[str, object], key: str, path: str) -> str | None:
    """Read an optional nonblank text setting while rejecting empty whitespace overrides."""
    return _string(table, key, path) if key in table else None


def _boolean(table: Mapping[str, object], key: str, path: str) -> bool:
    """Read a required Boolean without accepting integer coercion."""
    value = table.get(key)
    if not isinstance(value, bool):
        raise MissionConfigError(f"{path}.{key} must be a boolean")
    return value


def _optional_boolean(
    table: Mapping[str, object], key: str, path: str, *, default: bool = False
) -> bool:
    """Read an optional strict Boolean without integer coercion."""
    return _boolean(table, key, path) if key in table else default


def _positive_number(table: Mapping[str, object], key: str, path: str) -> float:
    """Read a positive numeric request bound from one TOML table."""
    value = table.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        raise MissionConfigError(f"{path}.{key} must be positive")
    return float(value)


def _bounded_nonnegative_integer(
    table: Mapping[str, object], key: str, path: str, maximum: int
) -> int:
    """Read one bounded nonnegative policy count without Boolean coercion."""
    value = table.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= maximum:
        raise MissionConfigError(f"{path}.{key} must be an integer from 0 through {maximum}")
    return value


def load_settings(
    path: Path,
    *,
    repository_root: Path | None = None,
) -> MissionSettings:
    """Load Mission settings while resolving contract assets against the repository root."""
    with path.open("rb") as config_file:
        raw = tomllib.load(config_file)
    mission = _table(raw.get("mission"), "mission")
    prompts = _table(mission.get("prompts"), "mission.prompts")
    llm = _table(mission.get("llm"), "mission.llm")
    provider_name = _string(llm, "model_provider", "mission.llm")
    providers = _table(raw.get("model_providers"), "model_providers")
    provider = _table(providers.get(provider_name), f"model_providers.{provider_name}")
    root = repository_root if repository_root is not None else path.parent.parent
    wire_api = _string(provider, "wire_api", f"model_providers.{provider_name}")
    if wire_api != "responses":
        raise MissionConfigError(f"unsupported provider wire_api: {wire_api}")
    try:
        satisfaction_policy = MissionSatisfactionPolicy.from_config(
            mission.get("satisfaction_policy")
        )
    except MissionSatisfactionPolicyError as error:
        raise MissionConfigError(str(error)) from error
    review_policy_raw = (
        _string(mission, "review_policy", "mission")
        if "review_policy" in mission
        else ReviewPolicy.BLOCKING.value
    )
    try:
        review_policy = ReviewPolicy(review_policy_raw)
    except ValueError as error:
        raise MissionConfigError(
            f"unsupported mission.review_policy: {review_policy_raw}"
        ) from error
    return MissionSettings(
        provider_plan_profile=_string(
            {"provider_plan_profile": mission.get("provider_plan_profile", ECHO_OBJECTIVE_PROFILE)},
            "provider_plan_profile",
            "mission",
        ),
        satisfaction_policy=satisfaction_policy,
        review_policy=review_policy,
        planner=_string(mission, "planner", "mission"),
        contract_version=_string(mission, "contract_version", "mission"),
        schema_path=root / _string(mission, "schema_path", "mission"),
        capability_catalog_path=root / _string(mission, "capability_catalog_path", "mission"),
        review_enabled=_boolean(mission, "review_enabled", "mission"),
        max_repair_attempts=_bounded_nonnegative_integer(
            mission, "max_repair_attempts", "mission", 10
        ),
        prevalidation_recovery_attempts=_bounded_nonnegative_integer(
            mission, "prevalidation_recovery_attempts", "mission", 2
        ),
        prompts=PromptSettings(
            version=_string(prompts, "version", "mission.prompts"),
            interpreter_path=root / _string(prompts, "interpreter_path", "mission.prompts"),
            planner_path=root / _string(prompts, "planner_path", "mission.prompts"),
            reviewer_path=root / _string(prompts, "reviewer_path", "mission.prompts"),
            repairer_path=root / _string(prompts, "repairer_path", "mission.prompts"),
            host_objective_path=root
            / _string(
                {
                    "host_objective_path": prompts.get(
                        "host_objective_path", "mission/prompts/v0/host-objective.md"
                    )
                },
                "host_objective_path",
                "mission.prompts",
            ),
        ),
        llm=LlmSettings(
            model_provider=provider_name,
            model=_string(llm, "model", "mission.llm"),
            review_model=_string(llm, "review_model", "mission.llm"),
            reasoning_effort=_string(llm, "model_reasoning_effort", "mission.llm"),
            disable_response_storage=_boolean(llm, "disable_response_storage", "mission.llm"),
            network_access=_string(llm, "network_access", "mission.llm"),
            timeout_seconds=_positive_number(llm, "timeout_seconds", "mission.llm"),
            max_http_retries=(
                _bounded_nonnegative_integer(llm, "max_http_retries", "mission.llm", 2)
                if "max_http_retries" in llm
                else 2
            ),
            interpreter_model=_optional_string(llm, "interpreter_model", "mission.llm"),
            interpreter_reasoning_effort=_optional_string(
                llm, "interpreter_reasoning_effort", "mission.llm"
            ),
            interpreter_service_tier=_optional_string(
                llm, "interpreter_service_tier", "mission.llm"
            ),
            interpreter_static_prefix_cache=_optional_boolean(
                llm, "interpreter_static_prefix_cache", "mission.llm"
            ),
            planner_model=_optional_string(llm, "planner_model", "mission.llm"),
            planner_reasoning_effort=_optional_string(
                llm, "planner_reasoning_effort", "mission.llm"
            ),
            planner_static_prefix_cache=_optional_boolean(
                llm, "planner_static_prefix_cache", "mission.llm"
            ),
            review_reasoning_effort=_optional_string(llm, "review_reasoning_effort", "mission.llm"),
            review_service_tier=_optional_string(llm, "review_service_tier", "mission.llm"),
            review_static_prefix_cache=_optional_boolean(
                llm, "review_static_prefix_cache", "mission.llm"
            ),
            repair_model=_optional_string(llm, "repair_model", "mission.llm"),
            repair_reasoning_effort=_optional_string(llm, "repair_reasoning_effort", "mission.llm"),
            repair_service_tier=_optional_string(llm, "repair_service_tier", "mission.llm"),
            repair_static_prefix_cache=_optional_boolean(
                llm, "repair_static_prefix_cache", "mission.llm"
            ),
            planner_service_tier=_optional_string(llm, "planner_service_tier", "mission.llm"),
            compact_grounding_for_llm=_optional_boolean(
                llm, "compact_grounding_for_llm", "mission.llm"
            ),
            enable_memory_briefing=_optional_boolean(llm, "enable_memory_briefing", "mission.llm"),
            static_provider_schema=_optional_boolean(llm, "static_provider_schema", "mission.llm"),
            planner_compact_output=_optional_boolean(llm, "planner_compact_output", "mission.llm"),
        ),
        provider=ProviderSettings(
            name=_string(provider, "name", f"model_providers.{provider_name}"),
            base_url=_string(provider, "base_url", f"model_providers.{provider_name}"),
            responses_path=_string(provider, "responses_path", f"model_providers.{provider_name}"),
            wire_api=wire_api,
            requires_openai_auth=_boolean(
                provider, "requires_openai_auth", f"model_providers.{provider_name}"
            ),
            api_key_env=_string(provider, "api_key_env", f"model_providers.{provider_name}"),
        ),
    )


def load_default_settings() -> MissionSettings:
    """Load the repository's default Mission configuration from the current workspace."""
    return load_settings(Path("config/mission.toml"), repository_root=Path.cwd())


def current_environment() -> Mapping[str, str]:
    """Expose the process environment behind a read-only mapping boundary."""
    return os.environ
