"""Tests for external Mission configuration and credential safety."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from mission.config import MissionConfigError, load_settings


def test_repository_configuration_selects_luna_without_a_secret() -> None:
    """The committed configuration selects Luna but never embeds an API key."""
    path = Path("config/mission.toml")
    settings = load_settings(path, repository_root=Path.cwd())
    assert settings.llm.model == "gpt-5.6-luna"
    assert settings.llm.review_model == "gpt-5.6-luna"
    assert settings.prompts.version == "v0"
    assert settings.prompts.interpreter_path.is_file()
    assert settings.prompts.planner_path.is_file()
    assert settings.prompts.reviewer_path.is_file()
    assert settings.prompts.repairer_path.is_file()
    assert settings.max_repair_attempts == 2
    assert settings.contract_version == "roboguide.mission-plan/v0.8"
    assert settings.schema_path == Path.cwd() / "contracts/mission/v0.8/mission-plan.schema.json"
    assert settings.capability_catalog_path == (
        Path.cwd() / "contracts/capability/v0.3/catalog.json"
    )
    assert settings.provider.api_key_env == "OPENAI_API_KEY"
    assert settings.llm.planner_reasoning_effort is None
    assert "sk-" not in path.read_text(encoding="utf-8")


def test_planner_reasoning_effort_is_an_explicit_llm_setting(tmp_path: Path) -> None:
    """Load the Planner override independently from the shared model setting."""
    source = Path("config/mission.toml").read_text(encoding="utf-8")
    config = tmp_path / "mission.toml"
    config.write_text(
        source.replace("[mission.llm]", '[mission.llm]\nplanner_reasoning_effort = "medium"')
    )
    settings = load_settings(config, repository_root=Path.cwd())
    assert settings.llm.planner_reasoning_effort == "medium"
    assert settings.llm.reasoning_effort == "xhigh"
    config.write_text(
        source.replace("[mission.llm]", '[mission.llm]\nplanner_reasoning_effort = " "')
    )
    with pytest.raises(MissionConfigError, match="planner_reasoning_effort"):
        load_settings(config, repository_root=Path.cwd())


def test_review_static_prefix_cache_requires_explicit_boolean(tmp_path: Path) -> None:
    """Keep the Responses wire change opt-in and validate the configuration at load time."""
    path = Path("config/mission.toml")
    assert not load_settings(path, repository_root=Path.cwd()).llm.review_static_prefix_cache
    source = path.read_text(encoding="utf-8")
    config = tmp_path / "mission.toml"
    config.write_text(
        source.replace("[mission.llm]", "[mission.llm]\nreview_static_prefix_cache = true"),
        encoding="utf-8",
    )
    assert load_settings(config, repository_root=Path.cwd()).llm.review_static_prefix_cache
    config.write_text(
        source.replace("[mission.llm]", '[mission.llm]\nreview_static_prefix_cache = "true"'),
        encoding="utf-8",
    )
    with pytest.raises(MissionConfigError, match="review_static_prefix_cache"):
        load_settings(config, repository_root=Path.cwd())


def test_planner_service_tier_is_an_opt_in_provider_setting(tmp_path: Path) -> None:
    """Load a Planner service tier with the original shared reasoning effort."""
    path = Path("config/mission.toml")
    assert load_settings(path, repository_root=Path.cwd()).llm.planner_service_tier is None
    config = tmp_path / "mission.toml"
    source = path.read_text(encoding="utf-8")
    config.write_text(
        source.replace("[mission.llm]", '[mission.llm]\nplanner_service_tier = "ultrafast"'),
        encoding="utf-8",
    )
    settings = load_settings(config, repository_root=Path.cwd())
    assert settings.llm.planner_service_tier == "ultrafast"
    assert settings.llm.reasoning_effort == "xhigh"


def test_remote_plaintext_provider_is_rejected_by_default() -> None:
    """Credentials cannot cross a remote plaintext HTTP endpoint accidentally."""
    settings = load_settings(Path("config/mission.toml"), repository_root=Path.cwd())
    with pytest.raises(MissionConfigError, match="remote plaintext"):
        settings.provider.endpoint({})


def test_local_tunnel_endpoint_is_allowed() -> None:
    """A localhost HTTP endpoint is valid for an SSH tunnel or local gateway."""
    settings = load_settings(Path("config/mission.toml"), repository_root=Path.cwd())
    provider = replace(settings.provider, base_url="http://127.0.0.1:8080")
    assert provider.endpoint({}) == "http://127.0.0.1:8080/responses"


def test_required_api_key_is_read_only_from_environment() -> None:
    """Authenticated providers reject startup when their configured environment key is absent."""
    settings = load_settings(Path("config/mission.toml"), repository_root=Path.cwd())
    with pytest.raises(MissionConfigError, match="OPENAI_API_KEY"):
        settings.provider.api_key({})


def test_prompts_reject_meta_tasks_and_keep_planning_authority_bounded() -> None:
    """Versioned prompts must demand executable tasks without stealing Control authority."""
    settings = load_settings(Path("config/mission.toml"), repository_root=Path.cwd())
    planner_prompt = settings.prompts.planner_path.read_text(encoding="utf-8")
    reviewer_prompt = settings.prompts.reviewer_path.read_text(encoding="utf-8")
    repairer_prompt = settings.prompts.repairer_path.read_text(encoding="utf-8")
    interpreter_prompt = settings.prompts.interpreter_path.read_text(encoding="utf-8")
    assert "Do not emit meta-tasks" in planner_prompt
    assert "Do not create Tasks" in interpreter_prompt
    assert "must not select concrete nodes" in planner_prompt
    assert "Reject meta-tasks" in reviewer_prompt
    assert "do not invent user facts" in repairer_prompt
    assert "never invent an estimated duration" in planner_prompt
    assert "Local EAIOS workflow steps are not over-decomposed" in reviewer_prompt
    assert "Operation is what to execute" in planner_prompt
    assert "do not consult or infer live Node inventory" in planner_prompt
    assert "deployment_planning_profile" in planner_prompt
    assert "deployment_planning_profile" in reviewer_prompt
    assert "deployment_planning_profile" in repairer_prompt
    assert "authoritative_planning_world_evidence" in planner_prompt
    assert "authoritative_planning_world_evidence" in reviewer_prompt
    assert "authoritative_planning_world_evidence" in repairer_prompt
    assert "planning_world_evidence" in interpreter_prompt
    assert "class id is not an Actor" in planner_prompt
    assert "cannot select an Actor" in reviewer_prompt
    assert "versioned relations" in planner_prompt
    assert "versioned relations" in reviewer_prompt
    assert "versioned relations" in repairer_prompt
    assert "execution_planning_evidence" in planner_prompt
    assert "execution_planning_evidence" in reviewer_prompt
    assert "execution_planning_evidence" in repairer_prompt


def test_prompts_share_mission_semantic_consistency_rules() -> None:
    """Interpreter, Planner, Reviewer, and Repairer retain the four corrected boundaries."""
    settings = load_settings(Path("config/mission.toml"), repository_root=Path.cwd())
    planner_prompt = settings.prompts.planner_path.read_text(encoding="utf-8")
    interpreter_prompt = settings.prompts.interpreter_path.read_text(encoding="utf-8")
    reviewer_prompt = settings.prompts.reviewer_path.read_text(encoding="utf-8")
    repairer_prompt = settings.prompts.repairer_path.read_text(encoding="utf-8")

    assert "earliest_start_offset_ms = 0" in planner_prompt
    assert "earliest_start_offset_ms = 0" in reviewer_prompt
    assert "earliest_start_offset_ms = 0" in repairer_prompt
    assert "physical expected effect alone does not require" in planner_prompt
    assert "physical expected effect alone is not a reason" in reviewer_prompt
    assert "physical expected effect alone does not require" in repairer_prompt
    assert "Freshness is evidence, not an automatic truth" in interpreter_prompt
    assert "do not\n  select one claim merely because it is `Fresh`" in interpreter_prompt
    assert "Never say that later planning" in interpreter_prompt
    assert "selected-by-later-planning" in planner_prompt
    assert "selected-by-later-planning" in reviewer_prompt
    assert "selected-by-later-planning" in repairer_prompt


def test_prompts_separate_availability_from_required_participation() -> None:
    """All MI stages distinguish candidates from confirmed participation constraints."""
    settings = load_settings(Path("config/mission.toml"), repository_root=Path.cwd())
    prompts = {
        name: path.read_text(encoding="utf-8")
        for name, path in {
            "interpreter": settings.prompts.interpreter_path,
            "planner": settings.prompts.planner_path,
            "reviewer": settings.prompts.reviewer_path,
            "repairer": settings.prompts.repairer_path,
        }.items()
    }

    assert "availability does not require every participant" in prompts["interpreter"]
    assert (
        "it neither creates an all-participants\n  obligation nor waives one"
        in prompts["interpreter"]
    )
    assert "not from the number of available embodiments" in prompts["planner"]
    assert "Do not omit required\n  participation" in prompts["planner"]
    assert "do not require one logical Actor for every available participant" in prompts["reviewer"]
    assert "preserves every confirmed identity" in prompts["reviewer"]
    assert "Pairwise distinct eventual bindings do not name or select" in prompts["reviewer"]
    assert "do not add placeholder Actors" in prompts["repairer"]
    assert "allocation discretion cannot waive them" in prompts["repairer"]
    assert "do not require setting Actor `physical_entity`" in prompts["repairer"]
    assert all("Episode51" not in prompt for prompt in prompts.values())


def test_prompts_preserve_joint_effects_without_inventing_physical_identity() -> None:
    """All MI stages fence destructive Actor reuse separately from hard distinctness."""
    settings = load_settings(Path("config/mission.toml"), repository_root=Path.cwd())
    prompts = {
        name: path.read_text(encoding="utf-8")
        for name, path in {
            "interpreter": settings.prompts.interpreter_path,
            "planner": settings.prompts.planner_path,
            "reviewer": settings.prompts.reviewer_path,
            "repairer": settings.prompts.repairer_path,
        }.items()
    }
    normalized = {name: " ".join(prompt.split()) for name, prompt in prompts.items()}

    assert "every conjunct hold at the same final state" in normalized["interpreter"]
    assert "later operation may invalidate an earlier effect" in normalized["interpreter"]
    assert "without claiming same-participant feasibility" in normalized["interpreter"]
    for role in ("planner", "reviewer", "repairer"):
        prompt = normalized[role]
        assert "all of its effects to coexist at the terminal state" in prompt
        assert "perform an effect-interference check" in prompt
        assert "later operation can invalidate an earlier required effect" in prompt
        assert "Additional logical participation capacity is not itself" in prompt
        assert "a verifier checks the outcome, it does not repair a known contradiction" in prompt
        assert "does not by itself prove" in prompt
        assert "`distinct-physical-entities` constraint" in prompt
    assert "exact Actor/ContextRole/Task references" in normalized["reviewer"]
    assert "do not misreport an ordinary terminal effect concern" in normalized["reviewer"]
    assert "identifies effect-interfering reuse of one Actor" in normalized["repairer"]
    assert "Additional Actor names alone do not repair an effect conflict" in normalized["repairer"]
    benchmark_terms = ("Episode3", "Episode51", "any_targets", "Spot", "Fetch")
    assert all(term not in prompt for prompt in prompts.values() for term in benchmark_terms)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("interpreter_model", '"gpt-5.4-mini"'),
        ("interpreter_reasoning_effort", '"low"'),
        ("interpreter_service_tier", '"ultrafast"'),
        ("planner_model", '"gpt-6.1-sol"'),
        ("review_reasoning_effort", '"low"'),
        ("review_service_tier", '"ultrafast"'),
        ("repair_model", '"gpt-6.1-sol"'),
        ("repair_reasoning_effort", '"medium"'),
        ("repair_service_tier", '"ultrafast"'),
    ],
)
def test_per_stage_llm_string_overrides_and_blank_rejection(
    tmp_path: Path, key: str, value: str
) -> None:
    """Each optional per-stage model, effort, and service-tier knob validates cleanly."""
    source = Path("config/mission.toml").read_text(encoding="utf-8")
    config = tmp_path / "mission.toml"
    config.write_text(source.replace("[mission.llm]", f"[mission.llm]\n{key} = {value}"))
    settings = load_settings(config, repository_root=Path.cwd())
    assert getattr(settings.llm, key) == value.strip('"')
    config.write_text(source.replace("[mission.llm]", f'[mission.llm]\n{key} = "   "'))
    with pytest.raises(MissionConfigError, match=key):
        load_settings(config, repository_root=Path.cwd())


@pytest.mark.parametrize(
    "key",
    [
        "interpreter_static_prefix_cache",
        "planner_static_prefix_cache",
        "repair_static_prefix_cache",
        "compact_grounding_for_llm",
        "static_provider_schema",
    ],
)
def test_latency_boolean_flags_require_strict_booleans(tmp_path: Path, key: str) -> None:
    """Keep static caching and compact grounding opt-in and strictly boolean typed."""
    source = Path("config/mission.toml").read_text(encoding="utf-8")
    defaults = load_settings(Path("config/mission.toml"), repository_root=Path.cwd())
    assert getattr(defaults.llm, key) is False
    config = tmp_path / "mission.toml"
    config.write_text(source.replace("[mission.llm]", f"[mission.llm]\n{key} = true"))
    assert getattr(load_settings(config, repository_root=Path.cwd()).llm, key) is True
    config.write_text(source.replace("[mission.llm]", f'[mission.llm]\n{key} = "true"'))
    with pytest.raises(MissionConfigError, match=key):
        load_settings(config, repository_root=Path.cwd())


@pytest.mark.parametrize(
    "raw, expected", [("0", 0), ("1", 1), ("2", 2), ("-1", None), ("3", None), ("true", None)]
)
def test_provider_retry_budget_is_bounded(tmp_path: Path, raw: str, expected: int | None) -> None:
    """Accept only zero to two extra HTTP calls; older configurations default to two."""
    source = Path("config/mission.toml")
    assert load_settings(source, repository_root=Path.cwd()).llm.max_http_retries == 2
    configured = tmp_path / "mission.toml"
    configured.write_text(
        source.read_text(encoding="utf8").replace(
            "[mission.llm]", f"[mission.llm]\nmax_http_retries = {raw}"
        ),
        encoding="utf8",
    )
    if expected is None:
        with pytest.raises(MissionConfigError, match="max_http_retries"):
            load_settings(configured, repository_root=Path.cwd())
    else:
        assert (
            load_settings(configured, repository_root=Path.cwd()).llm.max_http_retries == expected
        )
