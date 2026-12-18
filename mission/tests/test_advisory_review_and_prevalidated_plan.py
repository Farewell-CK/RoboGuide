"""Tests for advisory semantic review escalation and prevalidated MissionPlan admission."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import cast

import pytest
from mission.api import MissionRequestHttpServer
from mission.approval import ApprovalPolicy, ApprovalRule
from mission.capability_catalog import CanonicalCapabilityCatalog
from mission.config import MissionConfigError, load_settings
from mission.controller import SubmissionReceipt
from mission.grounding_context import GroundingContextSnapshot
from mission.intent import GroundedIntent
from mission.models import JSONObject, MissionPlan
from mission.provider_errors import MissionProviderError
from mission.recovery import RecoveryAction
from mission.rejected_draft import RejectedPlanError
from mission.request_engine import MissionRequestEngine
from mission.request_record import (
    DialogueTurn,
    IntentAssessment,
    MissionRequestError,
    MissionRequestLifecycle,
)
from mission.request_store import MissionRequestStore
from mission.review import (
    PREVALIDATED_PLAN_APPROVAL_REASON,
    REVIEW_ESCALATION_DRAFT_REJECTED,
    REVIEW_ESCALATION_REPAIR_BUDGET_EXHAUSTED,
    REVIEW_ESCALATION_REPAIR_FAILED,
    REVIEW_ESCALATION_REVIEWER_UNAVAILABLE,
    MissionPlanReview,
    ReviewIssueAction,
    ReviewPolicy,
)
from mission.service_config import MissionServiceConfigError, load_service_settings
from test_request_review import (
    CATALOG,
    FIXTURE,
    AcceptingController,
    FakeInterpreter,
    FakePlanner,
    FakeRepairer,
    FakeReviewer,
    SequenceClock,
    SequenceIds,
    _review,
)


class ExplodingInterpreter:
    """Fail immediately if a prevalidated MissionPlan path ever invokes the LLM Interpreter."""

    def interpret(
        self,
        dialogue: tuple[DialogueTurn, ...],
        grounding_context: GroundingContextSnapshot,
    ) -> IntentAssessment:
        """Raise an assertion error if called."""
        del dialogue, grounding_context
        raise AssertionError("prevalidated plan submission must not call Interpreter")


class ExplodingPlanner:
    """Fail immediately if a prevalidated MissionPlan path ever invokes the LLM Planner."""

    def plan(
        self,
        mission_id: str,
        grounded_intent: GroundedIntent,
        capability_catalog: CanonicalCapabilityCatalog,
        grounding_context: GroundingContextSnapshot,
    ) -> MissionPlan:
        """Raise an assertion error if called."""
        del mission_id, grounded_intent, capability_catalog, grounding_context
        raise AssertionError("prevalidated plan submission must not call Planner")


class ExplodingReviewer:
    """Simulate an external-LLM Reviewer outage or forbidden call."""

    def __init__(self, error: Exception) -> None:
        """Store the deterministic fault to raise on review."""
        self.error = error
        self.calls = 0

    def review(
        self,
        grounded_intent: GroundedIntent,
        plan: MissionPlan,
        capability_catalog: CanonicalCapabilityCatalog,
        grounding_context: GroundingContextSnapshot,
    ) -> MissionPlanReview:
        """Record the attempt and raise the configured error."""
        del grounded_intent, plan, capability_catalog, grounding_context
        self.calls += 1
        raise self.error


class FailingRepairer:
    """Simulate a Repairer returning an invalid draft or suffering a provider outage."""

    def __init__(self, error: Exception) -> None:
        """Store the fault raised during repair."""
        self.error = error
        self.calls = 0

    def repair(
        self,
        mission_id: str,
        grounded_intent: GroundedIntent,
        rejected_plan: MissionPlan,
        review: MissionPlanReview,
        capability_catalog: CanonicalCapabilityCatalog,
        grounding_context: GroundingContextSnapshot,
    ) -> MissionPlan:
        """Record the repair attempt and raise the configured fault."""
        del (
            mission_id,
            grounded_intent,
            rejected_plan,
            review,
            capability_catalog,
            grounding_context,
        )
        self.calls += 1
        raise self.error


def _fixture_plan() -> JSONObject:
    """Load one canonical fixture plan document."""
    return cast(JSONObject, json.loads(FIXTURE.read_text(encoding="utf-8")))


def _build_engine(
    tmp_path: Path,
    *,
    reviewer: FakeReviewer | ExplodingReviewer | None = None,
    repairer: FakeRepairer | FailingRepairer | None = None,
    max_repair_attempts: int = 0,
    review_policy: ReviewPolicy = ReviewPolicy.BLOCKING,
    allow_prevalidated_plan_submission: bool = False,
    approval_policy: ApprovalPolicy | frozenset[str] = frozenset(),
    interpreter: FakeInterpreter | ExplodingInterpreter | None = None,
    planner: FakePlanner | ExplodingPlanner | None = None,
    controller: AcceptingController | None = None,
) -> tuple[MissionRequestEngine, AcceptingController]:
    """Construct a deterministic MissionRequestEngine backed by a temporary SQLite store."""
    submitter = controller or AcceptingController()
    engine = MissionRequestEngine(
        MissionRequestStore(tmp_path / "requests.sqlite3"),
        interpreter or FakeInterpreter(4),
        planner or FakePlanner(),
        submitter,
        CanonicalCapabilityCatalog.load(CATALOG),
        approval_policy,
        SequenceIds(),
        SequenceClock(),
        reviewer=reviewer,
        repairer=repairer,
        max_repair_attempts=max_repair_attempts,
        review_policy=review_policy,
        allow_prevalidated_plan_submission=allow_prevalidated_plan_submission,
    )
    return engine, submitter


def _http_json(
    url: str,
    method: str,
    payload: JSONObject | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, JSONObject]:
    """Send one loopback HTTP JSON request and decode the response body without retries."""
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            **({"Content-Type": "application/json"} if data is not None else {}),
            **(headers or {}),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, cast(JSONObject, json.loads(response.read().decode("utf-8")))
    except urllib.error.HTTPError as error:
        return error.code, cast(JSONObject, json.loads(error.read().decode("utf-8")))


def test_review_policy_configuration_defaults_and_fail_closed_validation(tmp_path: Path) -> None:
    """Mission review_policy defaults to blocking and refuses invalid or disabled advisory."""
    base = Path("config/mission.toml").read_text(encoding="utf-8")
    default_settings = load_settings(Path("config/mission.toml"), repository_root=Path.cwd())
    assert default_settings.review_policy is ReviewPolicy.BLOCKING

    advisory_cfg = tmp_path / "advisory.toml"
    advisory_cfg.write_text(
        base.replace("review_enabled = true", 'review_enabled = true\nreview_policy = "advisory"'),
        encoding="utf-8",
    )
    assert (
        load_settings(advisory_cfg, repository_root=Path.cwd()).review_policy
        is ReviewPolicy.ADVISORY
    )

    disabled_advisory = tmp_path / "disabled-advisory.toml"
    disabled_advisory.write_text(
        base.replace("review_enabled = true", 'review_enabled = false\nreview_policy = "advisory"'),
        encoding="utf-8",
    )
    with pytest.raises(MissionConfigError, match="review_enabled = true"):
        load_settings(disabled_advisory, repository_root=Path.cwd())

    invalid_policy = tmp_path / "invalid-policy.toml"
    invalid_policy.write_text(
        base.replace("review_enabled = true", 'review_enabled = true\nreview_policy = "warn"'),
        encoding="utf-8",
    )
    with pytest.raises(MissionConfigError, match="unsupported mission.review_policy"):
        load_settings(invalid_policy, repository_root=Path.cwd())


def test_service_config_prevalidated_plan_opt_in_is_fail_closed(tmp_path: Path) -> None:
    """Prevalidated plan submission defaults to false and rejects non-Boolean values."""
    default_service = load_service_settings(
        Path("config/mission-service.toml"), repository_root=Path.cwd()
    )
    assert default_service.allow_prevalidated_plan_submission is False

    base = Path("config/mission-service.toml").read_text(encoding="utf-8")
    enabled_cfg = tmp_path / "enabled.toml"
    enabled_cfg.write_text(
        base.replace("[service]", "[service]\nallow_prevalidated_plan_submission = true"),
        encoding="utf-8",
    )
    assert (
        load_service_settings(
            enabled_cfg, repository_root=Path.cwd()
        ).allow_prevalidated_plan_submission
        is True
    )

    invalid_cfg = tmp_path / "invalid.toml"
    invalid_cfg.write_text(
        base.replace("[service]", '[service]\nallow_prevalidated_plan_submission = "yes"'),
        encoding="utf-8",
    )
    with pytest.raises(MissionServiceConfigError, match="Boolean"):
        load_service_settings(invalid_cfg, repository_root=Path.cwd())


def test_advisory_reject_draft_escalates_to_approval_and_allows_explicit_approve(
    tmp_path: Path,
) -> None:
    """Reproduces field failure d5689039: RejectDraft escalates to human approval, not Failed."""
    reviewer = FakeReviewer([_review(ReviewIssueAction.REJECT_DRAFT)])
    repairer = FakeRepairer()
    engine, controller = _build_engine(
        tmp_path,
        reviewer=reviewer,
        repairer=repairer,
        max_repair_attempts=2,
        review_policy=ReviewPolicy.ADVISORY,
    )

    waiting = engine.create("dock at handover zone and return after arm transfer")

    assert waiting.lifecycle is MissionRequestLifecycle.AWAITING_APPROVAL
    assert waiting.approval_required is True
    assert waiting.approval_reasons == (REVIEW_ESCALATION_DRAFT_REJECTED,)
    assert waiting.issues == ("mission review rejected automatic repair",)
    assert len(waiting.review_history) == 1
    assert waiting.review_history[0].review.approved is False
    assert repairer.calls == []
    assert controller.submissions == []

    assert waiting.draft_digest is not None
    accepted = engine.approve(waiting.request_id, waiting.draft_revision, waiting.draft_digest)
    assert accepted.lifecycle is MissionRequestLifecycle.ACCEPTED
    assert accepted.issues == ()
    assert len(controller.submissions) == 1
    assert controller.submissions[0].mission.mission_id == waiting.mission_id


def test_advisory_repair_budget_exhausted_preserves_history_and_escalates(
    tmp_path: Path,
) -> None:
    """Reproduces field failures 05a8f9be/073c6758: exhausted repairs escalate to approval."""
    reviewer = FakeReviewer(
        [
            _review(ReviewIssueAction.REPAIR_PLAN),
            _review(ReviewIssueAction.REPAIR_PLAN),
            _review(ReviewIssueAction.REPAIR_PLAN),
        ]
    )
    repairer = FakeRepairer()
    policy = ApprovalPolicy((ApprovalRule("mobility-check", "mobility.move@v1"),))
    engine, controller = _build_engine(
        tmp_path,
        reviewer=reviewer,
        repairer=repairer,
        max_repair_attempts=2,
        review_policy=ReviewPolicy.ADVISORY,
        approval_policy=policy,
    )

    waiting = engine.create("deliver package across four sequential tasks")

    assert waiting.lifecycle is MissionRequestLifecycle.AWAITING_APPROVAL
    assert waiting.draft_revision == 3
    assert waiting.repair_attempts == 2
    assert len(waiting.review_history) == 3
    assert len(repairer.calls) == 2
    assert waiting.approval_required is True
    assert waiting.approval_reasons == (
        "mobility-check",
        REVIEW_ESCALATION_REPAIR_BUDGET_EXHAUSTED,
    )
    assert controller.submissions == []

    assert waiting.draft_digest is not None
    accepted = engine.approve(waiting.request_id, waiting.draft_revision, waiting.draft_digest)
    assert accepted.lifecycle is MissionRequestLifecycle.ACCEPTED
    assert len(controller.submissions) == 1


def test_advisory_reviewer_outage_escalates_valid_draft_with_failure_evidence(
    tmp_path: Path,
) -> None:
    """An external LLM reviewer timeout/outage does not strand a deterministically valid draft."""
    reviewer = ExplodingReviewer(
        MissionProviderError("upstream reviewer timed out", status_code=504)
    )
    engine, controller = _build_engine(
        tmp_path,
        reviewer=reviewer,
        review_policy=ReviewPolicy.ADVISORY,
    )

    waiting = engine.create("run verified corridor patrol")

    assert waiting.lifecycle is MissionRequestLifecycle.AWAITING_APPROVAL
    assert waiting.approval_required is True
    assert waiting.approval_reasons == (REVIEW_ESCALATION_REVIEWER_UNAVAILABLE,)
    assert waiting.review_history == ()
    assert waiting.failure_evidence is not None
    assert waiting.failure_evidence["stage"] == "reviewer"
    assert controller.submissions == []

    assert waiting.draft_digest is not None
    accepted = engine.approve(waiting.request_id, waiting.draft_revision, waiting.draft_digest)
    assert accepted.lifecycle is MissionRequestLifecycle.ACCEPTED
    assert accepted.failure_evidence is None
    assert len(controller.submissions) == 1


def test_advisory_repair_unavailable_and_repair_failure_keep_valid_draft_for_approval(
    tmp_path: Path,
) -> None:
    """Both unconfigured repair and failed repair preserve the valid draft for human approval."""
    no_repair_engine, no_repair_ctrl = _build_engine(
        tmp_path / "no-repair",
        reviewer=FakeReviewer([_review(ReviewIssueAction.REPAIR_PLAN)]),
        repairer=None,
        max_repair_attempts=0,
        review_policy=ReviewPolicy.ADVISORY,
    )
    waiting_no_repair = no_repair_engine.create("patrol with no repairer")
    assert waiting_no_repair.lifecycle is MissionRequestLifecycle.AWAITING_APPROVAL
    assert waiting_no_repair.approval_reasons == (REVIEW_ESCALATION_REPAIR_BUDGET_EXHAUSTED,)
    assert no_repair_ctrl.submissions == []

    bad_repair_error = RejectedPlanError(
        "repaired output violated schema",
        stage="plan_validation",
        provider_output={"bad": True},
        normalized_output=None,
        generated_at_ms=10,
        validation_errors=({"path": "/tasks", "message": "invalid"},),
    )
    repair_fail_engine, repair_fail_ctrl = _build_engine(
        tmp_path / "repair-fail",
        reviewer=FakeReviewer([_review(ReviewIssueAction.REPAIR_PLAN)]),
        repairer=FailingRepairer(bad_repair_error),
        max_repair_attempts=1,
        review_policy=ReviewPolicy.ADVISORY,
    )
    waiting_repair_fail = repair_fail_engine.create("patrol with failing repairer")
    assert waiting_repair_fail.lifecycle is MissionRequestLifecycle.AWAITING_APPROVAL
    assert waiting_repair_fail.draft_revision == 1
    assert waiting_repair_fail.approval_reasons == (REVIEW_ESCALATION_REPAIR_FAILED,)
    assert len(waiting_repair_fail.rejected_drafts) == 1
    assert waiting_repair_fail.rejected_drafts[0].deliberation_stage == "repairer"
    assert repair_fail_ctrl.submissions == []
    assert waiting_repair_fail.draft_digest is not None
    accepted = repair_fail_engine.approve(
        waiting_repair_fail.request_id,
        waiting_repair_fail.draft_revision,
        waiting_repair_fail.draft_digest,
    )
    assert accepted.lifecycle is MissionRequestLifecycle.ACCEPTED
    assert len(repair_fail_ctrl.submissions) == 1


def test_advisory_preserves_clarification_and_draft_only_approval_fence(tmp_path: Path) -> None:
    """Advisory policy never skips RequestClarification or draft_only execute-then-approve."""
    clarify_engine, clarify_ctrl = _build_engine(
        tmp_path / "clarify",
        reviewer=FakeReviewer([_review(ReviewIssueAction.REQUEST_CLARIFICATION)]),
        review_policy=ReviewPolicy.ADVISORY,
    )
    clarifying = clarify_engine.create("deliver to unspecified room")
    assert clarifying.lifecycle is MissionRequestLifecycle.NEEDS_CLARIFICATION
    assert clarify_ctrl.submissions == []

    draft_engine, draft_ctrl = _build_engine(
        tmp_path / "draft-only",
        reviewer=FakeReviewer([_review(ReviewIssueAction.REJECT_DRAFT)]),
        review_policy=ReviewPolicy.ADVISORY,
    )
    held = draft_engine.create("plan only before approval", submission_mode="draft_only")
    assert held.lifecycle is MissionRequestLifecycle.AWAITING_EXECUTION
    assert held.approval_required is True
    assert held.approval_reasons == (REVIEW_ESCALATION_DRAFT_REJECTED,)
    assert draft_ctrl.submissions == []

    assert held.draft_digest is not None
    awaiting = draft_engine.execute(held.request_id, held.draft_revision, held.draft_digest)
    assert awaiting.lifecycle is MissionRequestLifecycle.AWAITING_APPROVAL
    assert awaiting.approval_required is True
    assert awaiting.approval_reasons == (REVIEW_ESCALATION_DRAFT_REJECTED,)
    assert draft_ctrl.submissions == []

    accepted = draft_engine.approve(awaiting.request_id, awaiting.draft_revision, held.draft_digest)
    assert accepted.lifecycle is MissionRequestLifecycle.ACCEPTED
    assert len(draft_ctrl.submissions) == 1


def test_review_policy_change_is_fenced_by_deliberation_provenance(tmp_path: Path) -> None:
    """Switching review_policy between restarts prevents approving an old-policy draft."""
    advisory_engine, _ = _build_engine(
        tmp_path,
        reviewer=FakeReviewer([_review(ReviewIssueAction.REJECT_DRAFT)]),
        review_policy=ReviewPolicy.ADVISORY,
    )
    waiting = advisory_engine.create("escalated draft")
    assert waiting.lifecycle is MissionRequestLifecycle.AWAITING_APPROVAL
    assert waiting.draft_digest is not None

    blocking_engine, blocking_ctrl = _build_engine(
        tmp_path,
        reviewer=FakeReviewer([_review()]),
        review_policy=ReviewPolicy.BLOCKING,
    )
    with pytest.raises(MissionRequestError, match="deliberation configuration changed"):
        blocking_engine.approve(waiting.request_id, waiting.draft_revision, waiting.draft_digest)
    assert blocking_ctrl.submissions == []


def test_prevalidated_plan_submission_runs_zero_llms_and_enforces_gates(tmp_path: Path) -> None:
    """Prevalidated plan admission skips external LLMs while preserving grounding and approval."""
    disabled_engine, _ = _build_engine(tmp_path / "disabled")
    with pytest.raises(MissionRequestError, match="disabled"):
        disabled_engine.create_from_plan("run verified plan", _fixture_plan(), "draft_only")

    reviewer = ExplodingReviewer(AssertionError("Reviewer must not run for prevalidated plans"))
    engine, controller = _build_engine(
        tmp_path / "enabled-with-reviewer",
        interpreter=ExplodingInterpreter(),
        planner=ExplodingPlanner(),
        reviewer=reviewer,
        allow_prevalidated_plan_submission=True,
    )
    template = _fixture_plan()
    original_mission_id = cast(JSONObject, template["mission"])["id"]

    held = engine.create_from_plan(
        "execute field-verified four-step handover",
        template,
        submission_mode="draft_only",
        constraints=("keep low speed",),
    )

    assert held.lifecycle is MissionRequestLifecycle.AWAITING_EXECUTION
    assert held.plan is not None
    assert held.plan.mission.mission_id == held.mission_id
    assert held.mission_id != original_mission_id
    assert held.grounding_context is not None
    assert held.review_history == ()
    assert reviewer.calls == 0
    assert held.approval_required is True
    assert held.approval_reasons == (PREVALIDATED_PLAN_APPROVAL_REASON,)
    assert controller.submissions == []

    assert held.draft_digest is not None
    awaiting = engine.execute(held.request_id, held.draft_revision, held.draft_digest)
    assert awaiting.lifecycle is MissionRequestLifecycle.AWAITING_APPROVAL
    assert awaiting.approval_reasons == (PREVALIDATED_PLAN_APPROVAL_REASON,)
    assert controller.submissions == []

    accepted = engine.approve(awaiting.request_id, awaiting.draft_revision, held.draft_digest)
    assert accepted.lifecycle is MissionRequestLifecycle.ACCEPTED
    assert len(controller.submissions) == 1
    assert controller.submissions[0].mission.mission_id == held.mission_id

    # Invalid catalog operation fails deterministically with REVIEW_INPUT so retry never invokes LLM
    bad_plan = _fixture_plan()
    tasks = cast(list[JSONObject], bad_plan["tasks"])
    roles = cast(list[JSONObject], tasks[0]["roles"])
    contract = cast(JSONObject, roles[0]["contract"])
    execution = cast(JSONObject, roles[0]["execution"])
    exec_contract = cast(JSONObject, execution["capability_contract"])
    contract["name"] = "nonexistent_operation"
    exec_contract["name"] = "nonexistent_operation"
    failed = engine.create_from_plan("bad plan", bad_plan, submission_mode="submit_when_ready")
    assert failed.lifecycle is MissionRequestLifecycle.FAILED
    assert failed.recovery_evidence is not None
    assert failed.recovery_evidence.action is RecoveryAction.REVIEW_INPUT
    with pytest.raises(MissionRequestError, match="review_input"):
        engine.retry(failed.request_id)


def test_prevalidated_plan_without_reviewer_follows_approval_policy_directly(
    tmp_path: Path,
) -> None:
    """When no semantic reviewer is configured, submit_when_ready submits directly if unblocked."""
    engine, controller = _build_engine(
        tmp_path,
        interpreter=ExplodingInterpreter(),
        planner=ExplodingPlanner(),
        reviewer=None,
        allow_prevalidated_plan_submission=True,
        approval_policy=frozenset(),
    )
    accepted = engine.create_from_plan(
        "fast deterministic dispatch",
        _fixture_plan(),
        submission_mode="submit_when_ready",
    )
    assert accepted.lifecycle is MissionRequestLifecycle.ACCEPTED
    assert len(controller.submissions) == 1


def test_http_v03_prevalidated_plan_lifecycle_and_disabled_refusal(tmp_path: Path) -> None:
    """HTTP v0.3 prevalidated plan ingress enforces opt-in, validation, idempotency, approval."""
    disabled_engine, _ = _build_engine(tmp_path / "http-disabled")
    disabled_server = MissionRequestHttpServer(("127.0.0.1", 0), disabled_engine, 1_048_576)
    disabled_thread = threading.Thread(target=disabled_server.serve_forever, daemon=True)
    disabled_thread.start()
    try:
        base_url = f"http://127.0.0.1:{disabled_server.server_port}"
        status, body = _http_json(
            f"{base_url}/v1/mission-requests",
            "POST",
            {
                "schema_version": "roboguide.mission-request-create/v0.3",
                "instruction": "verified plan",
                "plan": _fixture_plan(),
                "submission_mode": "draft_only",
            },
        )
        assert status == 403
        assert "disabled" in str(body["error"])
    finally:
        disabled_server.shutdown()
        disabled_server.server_close()
        disabled_thread.join(timeout=5)

    enabled_engine, controller = _build_engine(
        tmp_path / "http-enabled",
        interpreter=ExplodingInterpreter(),
        planner=ExplodingPlanner(),
        reviewer=ExplodingReviewer(AssertionError("Reviewer must not run")),
        allow_prevalidated_plan_submission=True,
    )
    server = MissionRequestHttpServer(("127.0.0.1", 0), enabled_engine, 1_048_576)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base_url = f"http://127.0.0.1:{server.server_port}"
        bad_status, _ = _http_json(
            f"{base_url}/v1/mission-requests",
            "POST",
            {
                "schema_version": "roboguide.mission-request-create/v0.3",
                "instruction": "missing mode",
                "plan": _fixture_plan(),
            },
        )
        assert bad_status == 400

        create_payload: JSONObject = {
            "schema_version": "roboguide.mission-request-create/v0.3",
            "instruction": "field-verified handover",
            "plan": _fixture_plan(),
            "submission_mode": "submit_when_ready",
            "constraints": ["low speed"],
        }
        status, created = _http_json(
            f"{base_url}/v1/mission-requests",
            "POST",
            create_payload,
            headers={"Idempotency-Key": "preval-001"},
        )
        assert status == 201
        assert created["lifecycle"] == "AwaitingApproval"
        assert created["approval_reasons"] == [PREVALIDATED_PLAN_APPROVAL_REASON]
        assert controller.submissions == []

        # Idempotent replay returns the exact same Mission Request without creating a duplicate.
        replay_status, replayed = _http_json(
            f"{base_url}/v1/mission-requests",
            "POST",
            create_payload,
            headers={"Idempotency-Key": "preval-001"},
        )
        assert replay_status == 201
        assert replayed["request_id"] == created["request_id"]

        request_id = cast(str, created["request_id"])
        mission_id = cast(str, created["mission_id"])
        approve_status, approved = _http_json(
            f"{base_url}/v1/mission-requests/{request_id}/approve",
            "POST",
            {
                "draft_revision": created["draft_revision"],
                "draft_digest": created["draft_digest"],
            },
            headers={"Idempotency-Key": "preval-approve-001"},
        )
        assert approve_status == 200
        assert approved["lifecycle"] == "Accepted"
        assert len(controller.submissions) == 1

        lookup_status, lookup = _http_json(
            f"{base_url}/v1/mission-requests/by-mission/{mission_id}",
            "GET",
        )
        assert lookup_status == 200
        assert lookup["request_id"] == request_id
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_reviewer_prompt_calibrates_delegation_review_without_weakening_safety() -> None:
    """Reviewer prompt allows grounded task.delegate@v1 execution-report and preserves guards."""
    reviewer_prompt = Path("mission/prompts/v0/reviewer.md").read_text(encoding="utf-8")
    assert "task.delegate@v1" in reviewer_prompt
    assert "do not issue `RejectDraft` merely because the delegated" in reviewer_prompt
    assert "stylistic paraphrasing or wording preferences" in reviewer_prompt
    assert "Reject meta-tasks" in reviewer_prompt


def test_engine_rejects_advisory_policy_without_configured_reviewer(tmp_path: Path) -> None:
    """Constructing MissionRequestEngine with advisory policy and no Reviewer fails closed."""
    with pytest.raises(MissionRequestError, match="configured Reviewer"):
        _build_engine(
            tmp_path,
            reviewer=None,
            review_policy=ReviewPolicy.ADVISORY,
        )


def test_blocking_policy_still_fails_closed_on_reviewer_outage(tmp_path: Path) -> None:
    """Default blocking review_policy retains fail-closed Failed behavior on Reviewer faults."""
    reviewer = ExplodingReviewer(
        MissionProviderError("upstream reviewer unavailable", status_code=503)
    )
    engine, controller = _build_engine(
        tmp_path,
        reviewer=reviewer,
        review_policy=ReviewPolicy.BLOCKING,
    )
    failed = engine.create("strict review mission")
    assert failed.lifecycle is MissionRequestLifecycle.FAILED
    assert failed.approval_required is False
    assert controller.submissions == []


def test_prevalidated_plan_respects_submission_receipt_failure(tmp_path: Path) -> None:
    """Controller rejection on a prevalidated plan maps cleanly to Blocked with unchanged retry."""

    class RejectThenAcceptController(AcceptingController):
        """Reject first POST with HTTP 409 and accept the explicit unchanged retry."""

        def __init__(self) -> None:
            """Initialize attempt counter."""
            super().__init__()
            self.attempts = 0

        def submit_plan(self, plan: MissionPlan) -> SubmissionReceipt:
            """Return 409 on attempt 1, then accept on attempt 2."""
            self.attempts += 1
            if self.attempts == 1:
                return SubmissionReceipt(False, 409, "slot busy")
            return super().submit_plan(plan)

    controller = RejectThenAcceptController()
    engine, _ = _build_engine(
        tmp_path,
        interpreter=ExplodingInterpreter(),
        planner=ExplodingPlanner(),
        reviewer=None,
        controller=controller,
        allow_prevalidated_plan_submission=True,
    )
    blocked = engine.create_from_plan(
        "retryable prevalidated plan", _fixture_plan(), submission_mode="submit_when_ready"
    )
    assert blocked.lifecycle is MissionRequestLifecycle.BLOCKED
    assert controller.attempts == 1
    assert controller.submissions == []

    accepted = engine.retry(blocked.request_id)
    assert accepted.lifecycle is MissionRequestLifecycle.ACCEPTED
    assert controller.attempts == 2
    assert len(controller.submissions) == 1


def test_prevalidated_plan_runs_configured_plan_validator_before_draft_admission(
    tmp_path: Path,
) -> None:
    """Controller validate-plan rejection fails prevalidated admission before persisting a draft."""
    calls: list[str] = []

    def reject_plan(plan: MissionPlan) -> None:
        """Record the validated Mission ID and reject deterministically."""
        calls.append(plan.mission.mission_id)
        raise ValueError("controller validate-plan rejected capacity")

    controller = AcceptingController()
    engine = MissionRequestEngine(
        MissionRequestStore(tmp_path / "requests.sqlite3"),
        ExplodingInterpreter(),
        ExplodingPlanner(),
        controller,
        CanonicalCapabilityCatalog.load(CATALOG),
        frozenset(),
        SequenceIds(),
        SequenceClock(),
        allow_prevalidated_plan_submission=True,
        plan_validator=reject_plan,
    )
    failed = engine.create_from_plan(
        "plan rejected by controller validator",
        _fixture_plan(),
        submission_mode="submit_when_ready",
    )
    assert failed.lifecycle is MissionRequestLifecycle.FAILED
    assert failed.plan is None
    assert failed.draft_digest is None
    assert failed.recovery_evidence is not None
    assert failed.recovery_evidence.action is RecoveryAction.REVIEW_INPUT
    assert calls == [failed.mission_id]
    assert controller.submissions == []
