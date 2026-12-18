"""Mission Request orchestration across interpretation, review, approval, and submission."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, replace
from typing import Any, Protocol, cast

from mission.approval import ApprovalPolicy
from mission.authorization import AuthorizationProfile
from mission.capability_catalog import CanonicalCapabilityCatalog
from mission.controller import MissionControllerError, MissionPlanSubmitter, SubmissionReceipt
from mission.deployment_assessment import DIAGNOSTIC_SCHEMAS, InitialOperationAssessment
from mission.deployment_recovery import (
    MAX_ATTEMPTS,
    MAX_DURATION_MS,
    DeploymentRecoveryAction,
    DeploymentRecoveryAttempt,
    DeploymentRecoveryDecision,
    DeploymentRecoverySession,
    frozen_document,
)
from mission.embodied_evidence import PASSAGE_CLEARANCE_REASONS, PASSAGE_STATE_SCHEMA
from mission.failure_refresh import FailureIndexWorker, FailureRefreshPolicy
from mission.grounding_context import (
    GroundingContextSnapshot,
    GroundingFreshness,
    admitted_physical_entity_ids,
    dialogue_digest,
    fresh_passage_statuses,
)
from mission.grounding_reader import (
    EmptyMissionGroundingReader,
    GroundingReadError,
    HttpMissionGroundingReader,
    MissionGroundingReader,
)
from mission.intent import GroundedIntent
from mission.models import JSONObject, MissionPlan
from mission.passage_planning import (
    PassagePlanningBlocked,
    PassageScope,
    indexed_failures_changed,
    validate_passage_plan,
)
from mission.planners import MissionPlanner
from mission.planning_profile import DeploymentPlanningProfile
from mission.posture_verifier import PostureGoalVerifier
from mission.provenance import implementation_identity, trace_deliberation
from mission.provenance import snapshot as provenance_snapshot
from mission.provider_errors import MissionIdentityError
from mission.recovery import (
    FailureReason,
    FailureStage,
    RecoveryAction,
    RequestRecoveryEvidence,
    classify_failure,
)
from mission.rejected_draft import (
    DraftValidationUnavailable,
    RejectedDraftEvidence,
    RejectedPlanError,
    build_rejected_draft_evidence,
)
from mission.request_record import (
    DialogueSpeaker,
    DialogueTurn,
    DialogueTurnKind,
    IntentAssessment,
    MissionInterpreter,
    MissionRequestError,
    MissionRequestLifecycle,
    MissionRequestRecord,
)
from mission.request_store import HttpCommandIdentity, HttpWriterLease, MissionRequestStore
from mission.review import (
    PREVALIDATED_PLAN_APPROVAL_PREFIX,
    PREVALIDATED_PLAN_APPROVAL_REASON,
    REVIEW_ESCALATION_DRAFT_REJECTED,
    REVIEW_ESCALATION_PREFIX,
    REVIEW_ESCALATION_REPAIR_BUDGET_EXHAUSTED,
    REVIEW_ESCALATION_REPAIR_FAILED,
    REVIEW_ESCALATION_REPAIR_UNAVAILABLE,
    REVIEW_ESCALATION_REVIEWER_UNAVAILABLE,
    MissionPlanRepairer,
    MissionPlanReview,
    MissionPlanReviewAttempt,
    MissionPlanReviewer,
    MissionReviewRoute,
    ReviewPolicy,
    route_mission_review,
)
from mission.semantic_admission import validate_authoritative_executor_constraints
from mission.submission_evidence import (
    ControllerAdmissionEvidence,
    ControllerSubmissionEvidence,
    canonical_plan_digest,
)
from mission.submission_intent import SubmissionIntent


class IdGenerator(Protocol):
    """Generate collision-resistant internal identities behind an injectable boundary."""

    def __call__(self) -> str:
        """Return one lowercase 32-character identity token."""
        ...


class Clock(Protocol):
    """Provide wall-clock evidence for Mission Request persistence."""

    def __call__(self) -> int:
        """Return current Unix time in nonnegative milliseconds."""
        ...


def uuid_token() -> str:
    """Generate one process-independent UUID4 token without exposing it to the user input."""
    return uuid.uuid4().hex


def unix_time_ms() -> int:
    """Return current Unix time in milliseconds for API evidence timestamps."""
    return time.time_ns() // 1_000_000


class _Unset:
    """Distinguish an omitted optional field update from an explicit null replacement."""


_UNSET = _Unset()


class _RequestLockEntry:
    """Retain one request-scoped reentrant lock while active callers reference it."""

    def __init__(self) -> None:
        """Initialize an unused lock entry for one Mission Request identity."""
        self.lock = threading.RLock()
        self.users = 0


class MissionRequestEngine:
    """Drive clarification, planning, review, approval, and accepted-plan submission."""

    def __init__(
        self,
        store: MissionRequestStore,
        interpreter: MissionInterpreter,
        planner: MissionPlanner,
        controller: MissionPlanSubmitter,
        capability_catalog: CanonicalCapabilityCatalog,
        approval_policy: ApprovalPolicy | frozenset[str],
        id_generator: IdGenerator = uuid_token,
        clock: Clock = unix_time_ms,
        reviewer: MissionPlanReviewer | None = None,
        repairer: MissionPlanRepairer | None = None,
        max_repair_attempts: int = 0,
        grounding_reader: MissionGroundingReader | None = None,
        prevalidation_recovery_attempts: int = 0,
        provider_identity: JSONObject | None = None,
        controller_preflight_enabled: bool = False,
        max_deployment_recovery_attempts: int = 0,
        deployment_recovery_timeout_ms: int = 900_000,
        readiness_probe: Callable[[], bool] | None = None,
        posture_verifier: PostureGoalVerifier | None = None,
        verify_grounding_freshness_on_approval: bool = False,
        planning_profile: DeploymentPlanningProfile | None = None,
        passage_scope: PassageScope | None = None,
        failure_refresh: FailureRefreshPolicy | None = None,
        review_policy: ReviewPolicy = ReviewPolicy.BLOCKING,
        allow_prevalidated_plan_submission: bool = False,
        plan_validator: Callable[[MissionPlan], None] | None = None,
    ) -> None:
        """Retain bounded dependencies and fail interrupted transitions closed on startup."""
        if max_repair_attempts < 0:
            raise MissionRequestError("max_repair_attempts must be nonnegative")
        if prevalidation_recovery_attempts < 0:
            raise MissionRequestError("prevalidation recovery attempts must be nonnegative")
        if max_repair_attempts > 0 and (reviewer is None or repairer is None):
            raise MissionRequestError("automatic repair requires Reviewer and Repairer ports")
        if not isinstance(review_policy, ReviewPolicy):
            raise MissionRequestError("review_policy must be a ReviewPolicy")
        if review_policy is ReviewPolicy.ADVISORY and reviewer is None:
            raise MissionRequestError("advisory review_policy requires a configured Reviewer")
        if not isinstance(allow_prevalidated_plan_submission, bool):
            raise MissionRequestError("allow_prevalidated_plan_submission must be a Boolean")
        if plan_validator is not None and not callable(plan_validator):
            raise MissionRequestError("plan_validator must be callable")
        self._store = store
        self.posture_verifier = posture_verifier
        self._readiness_probe = readiness_probe
        self._interpreter = interpreter
        self._planner = planner
        self._controller = controller
        self._capability_catalog = capability_catalog
        self._planning_profile = planning_profile
        if (
            isinstance(grounding_reader, HttpMissionGroundingReader)
            and grounding_reader.passage_scope
        ):
            if passage_scope is not None and passage_scope != grounding_reader.passage_scope:
                raise MissionRequestError("passage guard and reader scopes differ")
            passage_scope = grounding_reader.passage_scope
        self._passage_scope = passage_scope
        self._approval_policy = (
            ApprovalPolicy.from_contracts(approval_policy)
            if isinstance(approval_policy, frozenset)
            else approval_policy
        )
        self._id_generator = id_generator
        self._clock = clock
        self._reviewer = reviewer
        self._repairer = repairer
        self._review_policy = review_policy
        self._allow_prevalidated_plan_submission = allow_prevalidated_plan_submission
        self._plan_validator = plan_validator
        self._max_repair_attempts = max_repair_attempts
        self._prevalidation_recovery_attempts = prevalidation_recovery_attempts
        self._provider_identity = cast(
            JSONObject, json.loads(json.dumps(provider_identity or {}, allow_nan=False))
        )
        self._provenance_identity = json.dumps(
            {
                "implementation": implementation_identity(),
                **({"passage_scope": passage_scope.fingerprint} if passage_scope else {}),
                **(
                    {"review_policy": review_policy.value}
                    if review_policy is not ReviewPolicy.BLOCKING
                    else {}
                ),
                **(
                    {"allow_prevalidated_plan_submission": True}
                    if allow_prevalidated_plan_submission
                    else {}
                ),
                "provider": self._provider_identity,
                "catalog_digest": canonical_plan_digest(capability_catalog.to_json()),
                "approval_policy_digest": canonical_plan_digest(asdict(self._approval_policy)),
            },
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        if len(self._provenance_identity.encode()) > 64 * 1024:
            raise MissionRequestError("configured provenance identity exceeds its byte budget")
        if not isinstance(controller_preflight_enabled, bool):
            raise MissionRequestError("controller preflight flag must be a Boolean")
        self._controller_preflight_enabled = controller_preflight_enabled
        if (
            type(max_deployment_recovery_attempts) is not int
            or not 0 <= max_deployment_recovery_attempts <= MAX_ATTEMPTS
        ):
            raise MissionRequestError("deployment recovery attempts must be between 0 and 3")
        if (
            type(deployment_recovery_timeout_ms) is not int
            or not 0 < deployment_recovery_timeout_ms <= MAX_DURATION_MS
        ):
            raise MissionRequestError("deployment recovery timeout is invalid")
        if max_deployment_recovery_attempts and (
            not controller_preflight_enabled
            or reviewer is None
            or not callable(getattr(repairer, "reconsider_deployment", None))
        ):
            raise MissionRequestError(
                "deployment recovery requires preflight, Reviewer and a reconsideration port"
            )
        self._max_deployment_recovery_attempts = max_deployment_recovery_attempts
        self._deployment_recovery_timeout_ms = deployment_recovery_timeout_ms
        if not isinstance(verify_grounding_freshness_on_approval, bool):
            raise MissionRequestError("verify_grounding_freshness_on_approval must be a Boolean")
        self._verify_grounding_freshness_on_approval = verify_grounding_freshness_on_approval
        self._grounding_reader = grounding_reader or EmptyMissionGroundingReader()
        self.failure_worker: FailureIndexWorker | None = None
        if failure_refresh:
            if not isinstance(grounding_reader, HttpMissionGroundingReader):
                raise MissionRequestError("failure refresh requires a verified HTTP reader")
            self.failure_worker = FailureIndexWorker(grounding_reader, failure_refresh)
        self._identity_lock = threading.Lock()
        self._request_locks_guard = threading.Lock()
        self._request_locks: dict[str, _RequestLockEntry] = {}
        startup_lease = self._store.acquire_http_service_lock()
        try:
            self._recover_interrupted()
        finally:
            startup_lease.close()

    def create(self, instruction: str, submission_mode: str | None = None) -> MissionRequestRecord:
        """Create internal identities and drive a new instruction until its first stable state."""
        intent = SubmissionIntent(submission_mode) if submission_mode is not None else None
        instruction = instruction.strip()
        if not instruction:
            raise MissionRequestError("instruction must be nonblank text")
        with self._identity_lock:
            now = self._clock()
            record = MissionRequestRecord(
                request_id=f"request-{self._id_generator()}",
                mission_id=f"mission-{self._id_generator()}",
                dialogue=(
                    DialogueTurn(
                        turn_id="turn-0001",
                        speaker=DialogueSpeaker.USER,
                        kind=DialogueTurnKind.INSTRUCTION,
                        content=instruction,
                        created_at_ms=now,
                    ),
                ),
                lifecycle=MissionRequestLifecycle.RECEIVED,
                submission_intent=intent,
                assessment=None,
                plan=None,
                grounding_context=None,
                draft_revision=0,
                draft_digest=None,
                approval_required=False,
                approval_reasons=(),
                issues=(),
                created_at_ms=now,
                updated_at_ms=now,
                repair_attempts=0,
                review_history=(),
            )
            self._save_record(record)
        with self._locked_request(record.request_id):
            return self._process(record)

    @property
    def allows_prevalidated_plan_submission(self) -> bool:
        """Report whether this engine accepts operator-supplied canonical MissionPlans."""
        return self._allow_prevalidated_plan_submission

    def create_from_plan(
        self,
        instruction: str,
        plan_document: JSONObject,
        submission_mode: str = "draft_only",
        constraints: tuple[str, ...] = (),
    ) -> MissionRequestRecord:
        """Admit an operator-supplied MissionPlan without calling an external LLM."""
        if not self._allow_prevalidated_plan_submission:
            raise MissionRequestError("prevalidated plan submission is disabled")
        try:
            intent = SubmissionIntent(submission_mode)
        except ValueError as error:
            raise MissionRequestError(str(error)) from error
        instruction = instruction.strip()
        if not instruction:
            raise MissionRequestError("instruction must be nonblank text")
        if not isinstance(constraints, tuple) or any(
            not isinstance(item, str) or not item.strip() for item in constraints
        ):
            raise MissionRequestError("constraints must contain nonblank text")
        normalized_constraints = tuple(item.strip() for item in constraints)
        cloned_plan = _clone_prevalidated_plan_document(plan_document)
        with self._identity_lock:
            now = self._clock()
            record = MissionRequestRecord(
                request_id=f"request-{self._id_generator()}",
                mission_id=f"mission-{self._id_generator()}",
                dialogue=(
                    DialogueTurn(
                        turn_id="turn-0001",
                        speaker=DialogueSpeaker.USER,
                        kind=DialogueTurnKind.INSTRUCTION,
                        content=instruction,
                        created_at_ms=now,
                    ),
                ),
                lifecycle=MissionRequestLifecycle.RECEIVED,
                submission_intent=intent,
                assessment=None,
                plan=None,
                grounding_context=None,
                draft_revision=0,
                draft_digest=None,
                approval_required=False,
                approval_reasons=(),
                issues=(),
                created_at_ms=now,
                updated_at_ms=now,
                repair_attempts=0,
                review_history=(),
            )
            self._save_record(record)
        with self._locked_request(record.request_id):
            return self._admit_prevalidated_plan(record, cloned_plan, normalized_constraints)

    def _admit_prevalidated_plan(
        self,
        record: MissionRequestRecord,
        plan_document: JSONObject,
        constraints: tuple[str, ...],
    ) -> MissionRequestRecord:
        """Ground, deterministically validate, and governance-gate a prevalidated MissionPlan."""
        identity = self._assert_deliberation_configuration(record)
        with trace_deliberation(record.request_id, identity):
            stage = "grounding"
            try:
                record = self._update(
                    record,
                    lifecycle=MissionRequestLifecycle.INTERPRETING,
                    submission_intent=(
                        SubmissionIntent(record.submission_intent.mode)
                        if record.submission_intent
                        else None
                    ),
                    submission_evidence=None,
                    admission_evidence=None,
                    failure_evidence=None,
                    recovery_evidence=None,
                )
                if (
                    self._passage_scope
                    and self.failure_worker
                    and not self.failure_worker.permits()
                ):
                    return self._hold_passage(record, "passage_index_unavailable")
                grounding_context = self._grounding_reader.capture(
                    record.request_id, record.dialogue, self._clock()
                )
                self._validate_grounding_context(record, grounding_context)
                record = self._update(record, grounding_context=grounding_context)
                stage = "draft_validation"
                mission = cast(JSONObject, plan_document["mission"])
                bound_plan = cast(
                    JSONObject,
                    {**plan_document, "mission": {**mission, "id": record.mission_id}},
                )
                plan = MissionPlan.from_json(bound_plan)
                assessment = IntentAssessment(
                    objective=plan.mission.objective,
                    constraints=constraints,
                    assumptions=("prevalidated-plan-submitted-by-operator",),
                    open_questions=(),
                )
                grounded_intent = assessment.grounded_intent()
                if self._plan_validator is not None:
                    self._plan_validator(plan)
                record = self._record_draft(record, assessment, grounded_intent, plan)
            except Exception as error:
                if stage == "draft_validation" and isinstance(error, PassagePlanningBlocked):
                    return self._update(
                        record,
                        lifecycle=MissionRequestLifecycle.BLOCKED,
                        plan=None,
                        draft_digest=None,
                        approval_required=False,
                        issues=(str(error),),
                    )
                return self._update(
                    record,
                    lifecycle=MissionRequestLifecycle.FAILED,
                    approval_required=False,
                    issues=(str(error),),
                    failure_evidence=self._failure_evidence(
                        record, stage, str(error), FailureReason.DRAFT_REJECTED
                    ),
                    recovery_evidence=self._recovery_evidence(
                        record, FailureStage(stage), FailureReason.DRAFT_REJECTED
                    ),
                )
            extra_reasons = (
                (PREVALIDATED_PLAN_APPROVAL_REASON,) if self._reviewer is not None else ()
            )
            return self._advance_admitted_draft(record, extra_approval_reasons=extra_reasons)

    def get(self, request_id: str) -> MissionRequestRecord:
        """Return one request or raise a stable unknown-request error."""
        record = self._store.get(request_id)
        if record is None:
            raise MissionRequestError(f"unknown Mission Request {request_id}")
        return record

    def list_requests(self, tenant_id: str, *, limit: int = 20) -> tuple[MissionRequestRecord, ...]:
        """Return recent Mission Requests for one authenticated tenant."""
        return self._store.list_requests(tenant_id, limit=limit)

    def request_for_mission(self, mission_id: str, tenant_id: str) -> str | None:
        """Resolve an original Request without deliberation, submission or tenant migration."""
        return self._store.request_for_mission(mission_id, tenant_id)

    def posture_verification(self, request_id: str) -> JSONObject:
        """Return original observer records after the HTTP boundary checks Request ownership."""
        record = self.get(request_id)
        worker = self.posture_verifier
        return {
            "schema_version": "roboguide.mi-posture-verification-status/v0.1",
            "request_id": record.request_id,
            "mission_id": record.mission_id,
            "enabled": worker is not None,
            "jobs": cast(Any, worker.store.jobs(mission_id=record.mission_id) if worker else []),
        }

    def record_http_audit(
        self,
        *,
        principal_id: str,
        tenant_id: str,
        role: str,
        method: str,
        path: str,
        correlation_id: str,
        idempotency_key: str,
    ) -> None:
        """Persist one authenticated HTTP command without changing Mission lifecycle state."""
        self._store.record_http_audit(
            principal_id=principal_id,
            tenant_id=tenant_id,
            role=role,
            method=method,
            path=path,
            correlation_id=correlation_id,
            idempotency_key=idempotency_key,
            recorded_at_ms=self._clock(),
        )

    def metrics(self) -> JSONObject:
        """Return aggregate Mission Service metrics without exposing request contents."""
        return self._store.metrics()

    def metrics_prometheus(self) -> str:
        """Return aggregate scrapeable metrics without exposing tenant or request identities."""
        return self._store.metrics_prometheus()

    @contextmanager
    def authenticated_command(
        self, tenant_id: str, administrator: bool, http_command: HttpCommandIdentity | None = None
    ) -> Iterator[None]:
        """Carry authenticated ownership through all intermediate durable command transitions."""
        with self._store.authenticated_command(tenant_id, administrator, http_command):
            yield

    def acquire_http_service_lock(self) -> HttpWriterLease:
        """Hold the declared single-process SQLite writer profile for one HTTP server."""
        return self._store.acquire_http_service_lock()

    def accept_authorization(self, profile: AuthorizationProfile) -> None:
        """Fence deployment grant rollback durably before the HTTP service publishes it."""
        self._store.accept_authorization(profile)

    def http_command(self, identity: HttpCommandIdentity, *, reconcile: bool = False) -> JSONObject:
        """Expose durable progress or an interrupted outcome without replaying a command."""
        if reconcile:
            return self._store.reconcile_http_command(identity, self._clock())
        return self._store.http_command(identity)

    def readiness(self) -> JSONObject:
        """Report writer availability after startup recovery has completed."""
        result = self._store.readiness()
        if self._readiness_probe is not None:
            try:
                ready = self._readiness_probe()
            except MissionControllerError:
                ready = False
            result["controller"] = "ready" if ready else "unavailable"
            result["ready"] = ready
        if self.posture_verifier is not None:
            try:
                observer_ready = self.posture_verifier.ready()
            except (OSError, ValueError, RuntimeError, sqlite3.Error):
                observer_ready = False
            result["posture_verifier"] = "ready" if observer_ready else "unavailable"
            result["ready"] = result["ready"] is True and observer_ready
        if self.failure_worker:
            status = self.failure_worker.status()
            result["failure_index"] = status
            result["ready"] = result["ready"] is True and status == "ready"
        return result

    def bind_request_tenant(self, request_id: str, tenant_id: str) -> None:
        """Bind one request to the authenticated tenant that created or first mutated it."""
        self._store.bind_request_tenant(request_id, tenant_id, self._clock())

    def request_tenant(self, request_id: str) -> str | None:
        """Return the durable tenant owner for HTTP access control."""
        return self._store.request_tenant(request_id)

    def provenance(
        self, request_id: str, *, after_sequence: int = 0, limit: int = 32
    ) -> JSONObject:
        """Read original configuration/call history without model or Controller IO."""
        self.get(request_id)
        return self._store.provenance(request_id, after_sequence=after_sequence, limit=limit)

    def migrate_request_tenant(
        self, request_id: str, tenant_id: str, source_digest: str, subject: str
    ) -> JSONObject:
        """Serialize explicit legacy ownership migration without deliberating again."""
        with self._locked_request(request_id):
            return self._store.migrate_request_tenant(
                request_id, tenant_id, source_digest, subject, self._clock()
            )

    def begin_http_idempotency(
        self,
        *,
        principal_id: str,
        tenant_id: str,
        method: str,
        path: str,
        idempotency_key: str,
        request_digest: str,
    ) -> tuple[str, int | None, JSONObject | None]:
        """Reserve or replay one authenticated HTTP mutation identity."""
        return self._store.begin_http_idempotency(
            principal_id=principal_id,
            tenant_id=tenant_id,
            method=method,
            path=path,
            idempotency_key=idempotency_key,
            request_digest=request_digest,
            created_at_ms=self._clock(),
        )

    def complete_http_idempotency(
        self,
        *,
        principal_id: str,
        tenant_id: str,
        method: str,
        path: str,
        idempotency_key: str,
        status_code: int,
        response: JSONObject,
    ) -> None:
        """Persist one successful HTTP response after its domain transition commits."""
        self._store.complete_http_idempotency(
            principal_id=principal_id,
            tenant_id=tenant_id,
            method=method,
            path=path,
            idempotency_key=idempotency_key,
            status_code=status_code,
            response=response,
            completed_at_ms=self._clock(),
        )

    def grounding_context(self, request_id: str, context_digest: str) -> GroundingContextSnapshot:
        """Return one historical deliberation snapshot without refreshing its evidence."""
        context = self._store.grounding_context(request_id, context_digest)
        if context is None:
            raise MissionRequestError(
                f"unknown Mission Request grounding context {context_digest} for {request_id}"
            )
        return context

    def add_message(
        self, request_id: str, text: str, question_id: str | None = None
    ) -> MissionRequestRecord:
        """Append one optionally targeted answer without fabricating ambiguous reply identity."""
        text = text.strip()
        if not text:
            raise MissionRequestError("message text must be nonblank")
        if question_id is not None and not question_id.strip():
            raise MissionRequestError("question_id must be nonblank text when supplied")
        with self._locked_request(request_id):
            record = self.get(request_id)
            if record.lifecycle in {
                MissionRequestLifecycle.ACCEPTED,
                MissionRequestLifecycle.CANCELLED,
                MissionRequestLifecycle.SUBMITTING,
            }:
                raise MissionRequestError(
                    f"cannot add a message while request is {record.lifecycle.value}"
                )
            if self._submission_attempted(record):
                raise MissionRequestError(
                    "submitted plans cannot be replaced by a dialogue message"
                )
            updated = self._update(
                record,
                submission_intent=(
                    SubmissionIntent(record.submission_intent.mode)
                    if record.submission_intent
                    else None
                ),
                dialogue=(
                    *record.dialogue,
                    self._clarification_answer(record, text, question_id),
                ),
                lifecycle=MissionRequestLifecycle.RECEIVED,
                assessment=None,
                plan=None,
                grounding_context=None,
                draft_digest=None,
                approval_required=False,
                approval_reasons=(),
                issues=(),
                repair_attempts=0,
                review_history=(),
                recovery_evidence=None,
            )
            return self._process(updated)

    def execute(
        self, request_id: str, draft_revision: int, draft_digest: str
    ) -> MissionRequestRecord:
        """Authorize only the displayed current draft, retaining independent risk approval."""
        with self._locked_request(request_id):
            record = self.get(request_id)
            if (
                record.lifecycle is not MissionRequestLifecycle.AWAITING_EXECUTION
                or record.submission_intent is None
                or record.submission_intent.mode != "draft_only"
                or record.plan is None
                or type(draft_revision) is not int
                or record.draft_revision != draft_revision
                or record.draft_digest != draft_digest
                or canonical_plan_digest(record.plan.to_json()) != draft_digest
            ):
                raise MissionRequestError(
                    "execute requires the exact currently displayed waiting draft"
                )
            self._assert_deliberation_configuration(record, require_original=True)
            record = self._update(
                record,
                submission_intent=SubmissionIntent("draft_only", draft_revision, draft_digest),
            )
            return self._advance_admitted_draft(record)

    def approve(
        self, request_id: str, draft_revision: int, draft_digest: str
    ) -> MissionRequestRecord:
        """Approve only the current risk-gated immutable draft and submit it once."""
        with self._locked_request(request_id):
            record = self.get(request_id)
            if record.lifecycle is not MissionRequestLifecycle.AWAITING_APPROVAL:
                raise MissionRequestError("request is not awaiting approval")
            self._assert_deliberation_configuration(record, require_original=True)
            if (
                record.draft_revision != draft_revision
                or record.draft_digest != draft_digest
                or record.plan is None
            ):
                raise MissionRequestError("approval references a stale MissionPlan draft")
            if (
                self._verify_grounding_freshness_on_approval
                and record.grounding_context is not None
            ):
                self._verify_approval_grounding_unchanged(record)
            return self._submit(record)

    def _verify_approval_grounding_unchanged(self, record: MissionRequestRecord) -> None:
        """Reject approval when passage observations used at planning time expired or flipped."""
        original = record.grounding_context
        if original is None:
            return
        current = self._grounding_reader.capture(record.request_id, record.dialogue, self._clock())
        if indexed_failures_changed(original, current):
            raise MissionRequestError(
                "indexed failure evidence changed before approval; regenerate plan"
            )
        orig_state_outage = any(g.source == "controller-state" for g in original.gaps)
        curr_state_outage = any(g.source == "controller-state" for g in current.gaps)
        if curr_state_outage and not orig_state_outage:
            raise MissionRequestError("World State unavailable before approval; regenerate plan")
        orig_passages = {
            (st.object_id, st.source, st.channel_id): (
                st.freshness,
                st.value.get("status") if isinstance(st.value, dict) else None,
            )
            for st in original.state_evidence
            if st.payload_schema == PASSAGE_STATE_SCHEMA
        }
        curr_passages = {
            (st.object_id, st.source, st.channel_id): (
                st.freshness,
                st.value.get("status") if isinstance(st.value, dict) else None,
            )
            for st in current.state_evidence
            if st.payload_schema == PASSAGE_STATE_SCHEMA
        }
        for key, (orig_fresh, orig_status) in orig_passages.items():
            curr_entry = curr_passages.get(key)
            if curr_entry is None:
                raise MissionRequestError(
                    "grounding evidence disappeared before approval; regenerate plan"
                )
            curr_fresh, curr_status = curr_entry
            if orig_fresh is GroundingFreshness.FRESH and curr_fresh is GroundingFreshness.STALE:
                raise MissionRequestError(
                    "grounding evidence expired before approval; regenerate plan"
                )
            if orig_status != curr_status:
                raise MissionRequestError(
                    "grounding evidence changed before approval; regenerate plan"
                )
        if not _fresh_recovery_bindings(original).issubset(_fresh_recovery_bindings(current)):
            raise MissionRequestError("passage clearance changed before approval; regenerate plan")
        original_statuses = fresh_passage_statuses(original.state_evidence)
        for passage, statuses in fresh_passage_statuses(current.state_evidence).items():
            if len(statuses) > 1 and statuses != original_statuses.get(passage):
                raise MissionRequestError(
                    "conflicting fresh passage observations before approval; regenerate plan"
                )
        for key, (curr_fresh, curr_status) in curr_passages.items():
            if (
                (key not in orig_passages or orig_passages[key][0] is GroundingFreshness.STALE)
                and curr_fresh is GroundingFreshness.FRESH
                and curr_status in {"closed", "blocked"}
            ):
                raise MissionRequestError(
                    "new blocking passage observation arrived before approval; regenerate plan"
                )

    def retry(self, request_id: str) -> MissionRequestRecord:
        """Route an explicit retry from typed evidence without replaying an ambiguous POST."""
        with self._locked_request(request_id):
            record = self.get(request_id)
            if record.lifecycle not in {
                MissionRequestLifecycle.FAILED,
                MissionRequestLifecycle.BLOCKED,
            }:
                raise MissionRequestError("only Failed or Blocked requests can be retried")
            recovery = record.recovery_evidence
            if recovery is None:
                if self._submission_attempted(record):
                    recovery = self._recovery_evidence(
                        record,
                        FailureStage.CONTROLLER_SUBMISSION,
                        FailureReason.SUBMISSION_AMBIGUOUS,
                    )
                    record = self._update(record, recovery_evidence=recovery)
                else:
                    return self._process(self._update(record, issues=(), repair_attempts=0))
            if recovery.action is RecoveryAction.RESUBMIT_UNCHANGED:
                return self._submit(record)
            if recovery.action is RecoveryAction.RECHECK_DEPLOYMENT:
                return self._submit(record)
            if recovery.action is RecoveryAction.RECONCILE_SUBMISSION:
                return self._reconcile_submission(record, recovery)
            if recovery.action is RecoveryAction.REVIEW_INPUT:
                raise MissionRequestError(
                    f"retry requires {recovery.action.value} before deliberation"
                )
            if recovery.action not in {
                RecoveryAction.RETRY_DELIBERATION,
                RecoveryAction.CHECK_CONFIGURATION,
            }:
                raise MissionRequestError("this request cannot be retried through deliberation")
            # This explicit operator command acknowledges the infrastructure
            # remediation. It does not grant an automatic Provider retry loop.
            return self._process(
                self._update(record, issues=(), repair_attempts=0, recovery_evidence=None)
            )

    def cancel(self, request_id: str) -> MissionRequestRecord:
        """Cancel pre-execution deliberation without fabricating Mission cancellation."""
        with self._locked_request(request_id):
            record = self.get(request_id)
            if record.lifecycle is MissionRequestLifecycle.ACCEPTED:
                raise MissionRequestError("accepted Missions must use the Mission cancel API")
            if record.lifecycle is MissionRequestLifecycle.SUBMITTING or (
                self._submission_attempted(record)
                and (
                    record.recovery_evidence is None
                    or record.recovery_evidence.reason is not FailureReason.SUBMISSION_REJECTED
                )
            ):
                raise MissionRequestError(
                    "unresolved submissions must use Controller reconciliation/cancellation"
                )
            if record.lifecycle is MissionRequestLifecycle.CANCELLED:
                return record
            return self._update(
                record,
                lifecycle=MissionRequestLifecycle.CANCELLED,
                approval_required=False,
            )

    def _reconcile_submission(
        self, record: MissionRequestRecord, recovery: RequestRecoveryEvidence
    ) -> MissionRequestRecord:
        """Read one authority receipt or legacy identity observation without replaying a POST."""
        authority = getattr(self._controller, "observe_admission", None)
        observer = getattr(self._controller, "observe_mission", None)
        sent = record.submission_evidence
        if not callable(observer) and not callable(authority):
            raise MissionRequestError(
                "submission is unresolved; a read-only Controller observer is required"
            )
        try:
            if callable(authority) and sent is not None:
                admission = authority(record.mission_id)
                if admission is not None:
                    if not isinstance(admission, ControllerAdmissionEvidence) or (
                        admission.mission_id != record.mission_id
                        or sent.submitted_mission_id != record.mission_id
                        or sent.submitted_plan_digest != record.draft_digest
                        or admission.accepted_request_body_sha256 != sent.raw_request_body_sha256
                        or record.plan is None
                        or _plan_digest(record.plan) != record.draft_digest
                    ):
                        raise MissionControllerError(
                            "Controller admission does not match original POST"
                        )
                    return self._update(
                        record,
                        lifecycle=MissionRequestLifecycle.ACCEPTED,
                        issues=(),
                        approval_required=False,
                        admission_evidence=admission,
                        recovery_evidence=self._recovery_evidence(
                            record,
                            FailureStage.CONTROLLER_SUBMISSION,
                            FailureReason.SUBMISSION_RECONCILED,
                        ),
                    )
                observation: JSONObject = {
                    "schema_version": "roboguide.controller-mission-observation/v0.1",
                    "mission_id": record.mission_id,
                    "lookup_result": "not_found",
                    "status_code": 404,
                    "group_id": None,
                    "mission_status": None,
                }
            elif callable(observer):
                observation = observer(record.mission_id)
                if not isinstance(observation, dict):
                    raise MissionControllerError("Controller observer returned invalid evidence")
            else:
                raise MissionControllerError("original prepared POST fingerprint is unavailable")
            recovery = recovery.observe_controller(observation)
        except Exception as error:
            recovery = recovery.observe_controller(
                {
                    "schema_version": "roboguide.controller-mission-observation/v0.1",
                    "mission_id": record.mission_id,
                    "lookup_result": "unavailable",
                    "status_code": None,
                    "group_id": None,
                    "mission_status": None,
                    "error_type": type(error).__name__[:128],
                }
            )
        return self._update(record, recovery_evidence=recovery)

    def _process(self, record: MissionRequestRecord) -> MissionRequestRecord:
        """Freeze a deliberation invocation and retain calls through its transitions."""
        identity = self._assert_deliberation_configuration(record)
        with trace_deliberation(record.request_id, identity):
            return self._process_traced(record)

    def _assert_deliberation_configuration(
        self, record: MissionRequestRecord, *, require_original: bool = False
    ) -> str:
        """Require original model/Catalog/policy identities before continuing a dialogue."""
        identity = (
            record.grounding_context.dialogue_digest
            if record.grounding_context is not None
            else dialogue_digest(tuple(turn.to_json() for turn in record.dialogue))
        )
        current = canonical_plan_digest(json.loads(self._provenance_identity))
        previous = self._store.deliberation_configuration(record.request_id, identity)
        if require_original and previous is None:
            raise MissionRequestError(
                "original deliberation identity is unavailable; a new reviewed dialogue is required"
            )
        if previous is not None and previous != current:
            raise MissionRequestError(
                "deliberation configuration changed; explicit new dialogue is required"
            )
        return identity

    def _process_traced(self, record: MissionRequestRecord) -> MissionRequestRecord:
        """Interpret and plan until clarification, approval, or submission is required."""
        stage = "grounding"
        refresh = record.lifecycle is MissionRequestLifecycle.BLOCKED and record.plan is None
        try:
            record = self._update(
                record,
                lifecycle=MissionRequestLifecycle.INTERPRETING,
                submission_intent=(
                    SubmissionIntent(record.submission_intent.mode)
                    if record.submission_intent
                    else None
                ),
                submission_evidence=None,
                admission_evidence=None,
                failure_evidence=None,
                recovery_evidence=None,
            )
            if self._passage_scope and self.failure_worker and not self.failure_worker.permits():
                return self._hold_passage(record, "passage_index_unavailable")
            grounding_context = record.grounding_context
            if grounding_context is None or refresh:
                grounding_context = self._grounding_reader.capture(
                    record.request_id, record.dialogue, self._clock()
                )
            self._validate_grounding_context(record, grounding_context)
            record = self._update(record, grounding_context=grounding_context)
            stage = "interpreter"
            assessment = self._interpreter.interpret(record.dialogue, grounding_context)
            if assessment.open_questions:
                return self._update(
                    record,
                    dialogue=(
                        *record.dialogue,
                        *self._clarification_questions(record, assessment.open_questions),
                    ),
                    lifecycle=MissionRequestLifecycle.NEEDS_CLARIFICATION,
                    assessment=assessment,
                    plan=None,
                    draft_digest=None,
                    approval_required=False,
                    issues=(),
                )
            record = self._update(record, assessment=assessment)
            grounded_intent = assessment.grounded_intent()
            stage = "planner"
            plan, record = self._plan_with_recovery(record, grounded_intent, grounding_context)
            stage = "draft_validation"
            record = self._record_draft(record, assessment, grounded_intent, plan)
        except Exception as error:
            latest = getattr(error, "record", None)
            if isinstance(latest, MissionRequestRecord):
                record = latest
            if stage == "planner" and isinstance(error, PassagePlanningBlocked):
                return self._update(
                    record,
                    lifecycle=MissionRequestLifecycle.BLOCKED,
                    plan=None,
                    draft_digest=None,
                    approval_required=False,
                    issues=(str(error),),
                )
            return self._update(
                record,
                lifecycle=MissionRequestLifecycle.FAILED,
                approval_required=False,
                issues=(str(error),),
                failure_evidence=self._failure_evidence(
                    record, stage, str(error), classify_failure(error)
                ),
                recovery_evidence=self._recovery_evidence(
                    record, FailureStage(stage), classify_failure(error)
                ),
            )
        return self._review_and_advance(record, grounded_intent)

    def _plan_with_recovery(
        self,
        record: MissionRequestRecord,
        grounded_intent: GroundedIntent,
        grounding_context: GroundingContextSnapshot,
    ) -> tuple[MissionPlan, MissionRequestRecord]:
        """Plan with bounded pre-validation regeneration for structure failures.

        The initial attempt runs the frozen Planner inputs unchanged. A
        ``RejectedPlanError`` (model-draft structure failure) is persisted as
        rejected-draft evidence, then regenerated with structured feedback
        under a separate, startup-frozen budget; every attempt re-runs full
        normalization and MissionPlan validation. Provider transport,
        authentication, and task-identity failures are not
        ``RejectedPlanError`` and never trigger recovery. Budget exhaustion
        re-raises the last rejection so the caller records the MI failure.
        """
        cycle_attempts = 0
        last_error: RejectedPlanError | None = None
        try:
            while True:
                if last_error is not None:
                    regenerator = getattr(self._planner, "regenerate", None)
                    if not callable(regenerator):
                        raise last_error
                try:
                    if last_error is None:
                        return (
                            self._planner.plan(
                                mission_id=record.mission_id,
                                grounded_intent=grounded_intent,
                                capability_catalog=self._capability_catalog,
                                grounding_context=grounding_context,
                            ),
                            record,
                        )
                    if not callable(regenerator):
                        raise MissionRequestError("Planner regeneration port became unavailable")
                    regenerated_plan = cast(
                        MissionPlan,
                        regenerator(
                            mission_id=record.mission_id,
                            grounded_intent=grounded_intent,
                            capability_catalog=self._capability_catalog,
                            grounding_context=grounding_context,
                            previous_provider_output=last_error.provider_output,
                            validation_errors=[
                                dict(issue) for issue in last_error.validation_errors
                            ],
                        ),
                    )
                    return regenerated_plan, record
                except RejectedPlanError as error:
                    cycle_attempts += 1
                    last_error = error
                    record = self._record_rejected_output(
                        record, grounding_context, error, "planner"
                    )
                    if cycle_attempts > self._prevalidation_recovery_attempts:
                        raise
                except (MissionIdentityError, DraftValidationUnavailable) as error:
                    record = self._record_rejected_output(
                        record, grounding_context, error, "planner"
                    )
                    raise
        except Exception as error:
            # Any exception leaving the loop — budget exhaustion, a provider
            # fault during regeneration, or an unexpected error — carries the
            # newest persisted record so the caller's failure transition never
            # overwrites already-saved drafts with a stale snapshot.
            error.record = record  # type: ignore[attr-defined]
            raise

    def _record_rejected_output(
        self,
        record: MissionRequestRecord,
        grounding_context: GroundingContextSnapshot,
        error: RejectedPlanError | MissionIdentityError | DraftValidationUnavailable,
        deliberation_stage: str,
    ) -> MissionRequestRecord:
        """Persist one Planner or Repairer model-draft rejection with unique request ordering."""
        evidence = build_rejected_draft_evidence(
            request_id=record.request_id,
            mission_id=record.mission_id,
            attempt_index=len(record.rejected_drafts) + 1,
            error=error,
            grounding_context_digest=grounding_context.context_digest,
            semantic_evidence_digest=(
                grounding_context.semantic_evidence.evidence_digest
                if grounding_context.semantic_evidence is not None
                else None
            ),
            provider_identity=self._provider_identity,
            persisted_at_ms=self._clock(),
            deliberation_stage=deliberation_stage,
        )
        return self._update(
            record,
            rejected_drafts=(*record.rejected_drafts, evidence),
        )

    def _repair_with_recovery(
        self,
        record: MissionRequestRecord,
        grounded_intent: GroundedIntent,
        plan: MissionPlan,
        review: MissionPlanReview,
        grounding_context: GroundingContextSnapshot,
    ) -> tuple[MissionPlan, MissionRequestRecord]:
        """Retry only invalid Repairer drafts under the frozen prevalidation budget.

        Each rejected model output is persisted before regeneration. Provider,
        identity, and unexpected failures leave the newest persisted request
        attached to the exception for the caller's terminal transition.
        """
        repairer = self._repairer
        if repairer is None:
            raise MissionRequestError("repair requires a configured Repairer")
        cycle_attempts = 0
        last_error: RejectedPlanError | None = None
        try:
            while True:
                if last_error is not None:
                    regenerator = getattr(repairer, "regenerate", None)
                    if not callable(regenerator):
                        raise last_error
                try:
                    if last_error is None:
                        return (
                            repairer.repair(
                                record.mission_id,
                                grounded_intent,
                                plan,
                                review,
                                self._capability_catalog,
                                grounding_context,
                            ),
                            record,
                        )
                    if not callable(regenerator):
                        raise MissionRequestError("Repairer regeneration port became unavailable")
                    regenerated = cast(
                        MissionPlan,
                        regenerator(
                            mission_id=record.mission_id,
                            grounded_intent=grounded_intent,
                            rejected_plan=plan,
                            review=review,
                            capability_catalog=self._capability_catalog,
                            grounding_context=grounding_context,
                            previous_provider_output=last_error.provider_output,
                            validation_errors=[
                                dict(issue) for issue in last_error.validation_errors
                            ],
                        ),
                    )
                    return regenerated, record
                except RejectedPlanError as error:
                    cycle_attempts += 1
                    last_error = error
                    record = self._record_rejected_output(
                        record, grounding_context, error, "repairer"
                    )
                    if cycle_attempts > self._prevalidation_recovery_attempts:
                        raise
                except (MissionIdentityError, DraftValidationUnavailable) as error:
                    record = self._record_rejected_output(
                        record, grounding_context, error, "repairer"
                    )
                    raise
        except Exception as error:
            error.record = record  # type: ignore[attr-defined]
            raise

    @contextmanager
    def _locked_request(self, request_id: str) -> Iterator[None]:
        """Serialize one Request lifecycle without holding a service-wide external-call lock."""
        with self._request_locks_guard:
            entry = self._request_locks.setdefault(request_id, _RequestLockEntry())
            entry.users += 1
        try:
            with entry.lock:
                yield
        finally:
            with self._request_locks_guard:
                entry.users -= 1
                if entry.users == 0:
                    del self._request_locks[request_id]

    def _record_draft(
        self,
        record: MissionRequestRecord,
        assessment: IntentAssessment,
        grounded_intent: GroundedIntent,
        plan: MissionPlan,
        *,
        repair_attempts: int | None = None,
    ) -> MissionRequestRecord:
        """Validate and persist one immutable draft revision before semantic Review."""
        plan.validate_implementation_support()
        plan.validate_physical_entity_grounding(
            admitted_physical_entity_ids(self._require_grounding_context(record))
        )
        validate_authoritative_executor_constraints(plan, self._require_grounding_context(record))
        if plan.mission.mission_id != record.mission_id:
            raise MissionRequestError("Planner changed the requested mission id")
        if plan.mission.objective != grounded_intent.objective:
            raise MissionRequestError("Planner changed the grounded mission objective")
        self._capability_catalog.validate_plan(plan)
        context = self._require_grounding_context(record)
        if context.entity_planning is not None:
            context.entity_planning.validate_plan(plan, self._planning_profile)
        revision = record.draft_revision + 1
        return self._update(
            record,
            lifecycle=MissionRequestLifecycle.DRAFTED,
            submission_intent=(
                SubmissionIntent(record.submission_intent.mode)
                if record.submission_intent
                else None
            ),
            assessment=assessment,
            plan=plan,
            draft_revision=revision,
            draft_digest=_plan_digest(plan),
            approval_required=False,
            approval_reasons=(),
            issues=(),
            repair_attempts=(
                record.repair_attempts if repair_attempts is None else repair_attempts
            ),
            recovery_evidence=None,
        )

    def _review_and_advance(
        self, record: MissionRequestRecord, grounded_intent: GroundedIntent
    ) -> MissionRequestRecord:
        """Review and optionally repair drafts until a bounded stable outcome is reached."""
        if self._reviewer is None:
            return self._advance_admitted_draft(record)
        while True:
            record = self._update(record, lifecycle=MissionRequestLifecycle.REVIEWING)
            plan = record.plan
            digest = record.draft_digest
            if plan is None or digest is None:
                return self._update(
                    record,
                    lifecycle=MissionRequestLifecycle.FAILED,
                    issues=("review requires an immutable MissionPlan draft",),
                )
            try:
                review = self._reviewer.review(
                    grounded_intent,
                    plan,
                    self._capability_catalog,
                    self._require_grounding_context(record),
                )
            except Exception as error:
                failure = self._failure_evidence(
                    record, "reviewer", str(error), classify_failure(error)
                )
                if self._review_policy is ReviewPolicy.ADVISORY:
                    return self._escalate_advisory_review(
                        record,
                        REVIEW_ESCALATION_REVIEWER_UNAVAILABLE,
                        issues=(f"mission review failed: {error}",),
                        failure_evidence=failure,
                    )
                return self._update(
                    record,
                    lifecycle=MissionRequestLifecycle.FAILED,
                    issues=(f"mission review failed: {error}",),
                    failure_evidence=failure,
                    recovery_evidence=self._recovery_evidence(
                        record, FailureStage.REVIEWER, classify_failure(error)
                    ),
                )
            attempt = MissionPlanReviewAttempt(
                draft_revision=record.draft_revision,
                draft_digest=digest,
                grounding_context_digest=self._require_grounding_context(record).context_digest,
                review=review,
                reviewed_at_ms=self._clock(),
            )
            record = self._update(
                record,
                review_history=(*record.review_history, attempt),
            )
            route = route_mission_review(review)
            if route is MissionReviewRoute.APPROVED:
                return self._advance_admitted_draft(record)
            if route is MissionReviewRoute.CLARIFICATION:
                questions = tuple(issue.message for issue in review.issues)
                return self._update(
                    record,
                    dialogue=(
                        *record.dialogue,
                        *self._clarification_questions(record, questions),
                    ),
                    lifecycle=MissionRequestLifecycle.NEEDS_CLARIFICATION,
                    approval_required=False,
                    issues=(),
                )
            if route is MissionReviewRoute.REJECTED:
                if self._review_policy is ReviewPolicy.ADVISORY:
                    return self._escalate_advisory_review(
                        record,
                        REVIEW_ESCALATION_DRAFT_REJECTED,
                        issues=("mission review rejected automatic repair",),
                    )
                return self._update(
                    record,
                    lifecycle=MissionRequestLifecycle.FAILED,
                    approval_required=False,
                    issues=("mission review rejected automatic repair",),
                    failure_evidence=self._failure_evidence(record, "reviewer", "draft_rejected"),
                    recovery_evidence=self._recovery_evidence(
                        record, FailureStage.REVIEWER, FailureReason.DRAFT_REJECTED
                    ),
                )
            if record.repair_attempts >= self._max_repair_attempts:
                if self._review_policy is ReviewPolicy.ADVISORY:
                    return self._escalate_advisory_review(
                        record,
                        REVIEW_ESCALATION_REPAIR_BUDGET_EXHAUSTED,
                        issues=("mission review repair attempts exhausted",),
                    )
                return self._update(
                    record,
                    lifecycle=MissionRequestLifecycle.FAILED,
                    approval_required=False,
                    issues=("mission review repair attempts exhausted",),
                    failure_evidence=self._failure_evidence(
                        record, "reviewer", "repair_budget_exhausted"
                    ),
                    recovery_evidence=self._recovery_evidence(
                        record, FailureStage.REVIEWER, FailureReason.REPAIR_BUDGET_EXHAUSTED
                    ),
                )
            if self._repairer is None:
                if self._review_policy is ReviewPolicy.ADVISORY:
                    return self._escalate_advisory_review(
                        record,
                        REVIEW_ESCALATION_REPAIR_UNAVAILABLE,
                        issues=("mission review requires repair but no Repairer is configured",),
                    )
                return self._update(
                    record,
                    lifecycle=MissionRequestLifecycle.FAILED,
                    approval_required=False,
                    issues=("mission review requires repair but no Repairer is configured",),
                    failure_evidence=self._failure_evidence(
                        record, "reviewer", "repair_unavailable"
                    ),
                    recovery_evidence=self._recovery_evidence(
                        record, FailureStage.REVIEWER, FailureReason.REPAIR_UNAVAILABLE
                    ),
                )
            assessment = record.assessment
            if assessment is None:
                return self._update(
                    record,
                    lifecycle=MissionRequestLifecycle.FAILED,
                    approval_required=False,
                    issues=("mission repair requires a grounded intent assessment",),
                )
            record = self._update(record, lifecycle=MissionRequestLifecycle.REPAIRING)
            try:
                repaired_plan, record = self._repair_with_recovery(
                    record,
                    grounded_intent,
                    plan,
                    review,
                    self._require_grounding_context(record),
                )
                record = self._record_draft(
                    record,
                    assessment,
                    grounded_intent,
                    repaired_plan,
                    repair_attempts=record.repair_attempts + 1,
                )
            except Exception as error:
                latest = getattr(error, "record", None)
                if isinstance(latest, MissionRequestRecord):
                    record = latest
                failure = self._failure_evidence(
                    record, "repairer", str(error), classify_failure(error)
                )
                if (
                    self._review_policy is ReviewPolicy.ADVISORY
                    and record.plan is not None
                    and record.draft_digest is not None
                ):
                    return self._escalate_advisory_review(
                        record,
                        REVIEW_ESCALATION_REPAIR_FAILED,
                        issues=(f"mission repair failed: {error}",),
                        failure_evidence=failure,
                    )
                return self._update(
                    record,
                    lifecycle=MissionRequestLifecycle.FAILED,
                    approval_required=False,
                    issues=(f"mission repair failed: {error}",),
                    failure_evidence=failure,
                    recovery_evidence=self._recovery_evidence(
                        record, FailureStage.REPAIRER, classify_failure(error)
                    ),
                )

    def _escalate_advisory_review(
        self,
        record: MissionRequestRecord,
        escalation_reason: str,
        *,
        issues: tuple[str, ...],
        failure_evidence: JSONObject | None | _Unset = _UNSET,
    ) -> MissionRequestRecord:
        """Preserve a deterministically valid draft for explicit operator approval."""
        record = self._update(
            record,
            issues=issues,
            failure_evidence=failure_evidence,
        )
        return self._advance_admitted_draft(record, extra_approval_reasons=(escalation_reason,))

    def _hold_passage(self, record: MissionRequestRecord, reason: str) -> MissionRequestRecord:
        """Invalidate an unsubmitted grant and require an explicit replan with new evidence."""
        session = record.deployment_recovery
        if self._submission_attempted(record) or (
            session and session.attempts and session.attempts[-1].outcome == "pending"
        ):
            # A prior submission or an in-flight reconsideration retains its original evidence.
            raise MissionRequestError("passage recheck refused: " + reason)
        return self._update(
            record,
            lifecycle=MissionRequestLifecycle.BLOCKED,
            plan=None,
            draft_digest=None,
            # Successful preflight leaves an interim draft-bound recovery marker.
            # Discard it with the grant. Keep all completed reconsideration history.
            recovery_evidence=None,
            approval_required=False,
            approval_reasons=(),
            submission_intent=(
                SubmissionIntent(record.submission_intent.mode)
                if record.submission_intent
                else None
            ),
            issues=(reason,),
        )

    def _check_passage(
        self, record: MissionRequestRecord, plan: MissionPlan, *, refresh: bool
    ) -> MissionRequestRecord | None:
        """Validate any final writer and repeat the decision before a scoped handoff."""
        scope = self._passage_scope
        if scope is None:
            return None
        if self.failure_worker and not self.failure_worker.permits():
            return self._hold_passage(record, "passage_index_unavailable")
        context = self._require_grounding_context(record)
        try:
            validate_passage_plan(context, scope, plan)
            if refresh:
                current = self._grounding_reader.capture(
                    record.request_id, record.dialogue, self._clock()
                )
                self._validate_grounding_context(record, current)
                validate_passage_plan(current, scope, plan)
                if indexed_failures_changed(context, current) or not _fresh_recovery_bindings(
                    context
                ).issubset(_fresh_recovery_bindings(current)):
                    raise PassagePlanningBlocked("passage_evidence_changed")
        except GroundingReadError:
            return self._hold_passage(record, "passage_evidence_incomplete")
        except PassagePlanningBlocked as error:
            return self._hold_passage(record, str(error))
        return None

    def _draft_approved_by_reviewer(self, record: MissionRequestRecord) -> bool:
        """Return whether the latest semantic review approved the exact current draft."""
        if not record.review_history:
            return False
        latest = record.review_history[-1]
        return (
            latest.review.approved
            and latest.draft_revision == record.draft_revision
            and latest.draft_digest == record.draft_digest
        )

    def _advance_admitted_draft(
        self,
        record: MissionRequestRecord,
        *,
        extra_approval_reasons: tuple[str, ...] = (),
    ) -> MissionRequestRecord:
        """Apply approval policy after configured semantic and deterministic admission gates."""
        plan = record.plan
        if plan is None:
            raise MissionRequestError("approved request has no MissionPlan")
        assessment = record.assessment
        if assessment is None:
            raise MissionRequestError("approved request has no grounded intent assessment")
        held = self._check_passage(record, plan, refresh=False)
        if held is not None:
            return held
        decision = self._approval_policy.evaluate(plan, assessment.grounded_intent())
        carried_governance = tuple(
            reason
            for reason in record.approval_reasons
            if reason.startswith((REVIEW_ESCALATION_PREFIX, PREVALIDATED_PLAN_APPROVAL_PREFIX))
        )
        governance_reasons = _merge_approval_reasons(carried_governance, extra_approval_reasons)
        if (
            self._reviewer is not None
            and not self._draft_approved_by_reviewer(record)
            and not governance_reasons
        ):
            if self._review_policy is ReviewPolicy.ADVISORY:
                governance_reasons = (REVIEW_ESCALATION_REVIEWER_UNAVAILABLE,)
            else:
                raise MissionRequestError("draft has not passed required semantic review")
        approval_reasons = _merge_approval_reasons(decision.matched_rule_ids, governance_reasons)
        approval_required = decision.required or bool(governance_reasons)
        if record.submission_intent is not None and not record.submission_intent.permits(
            record.draft_revision, record.draft_digest
        ):
            return self._update(
                record,
                lifecycle=MissionRequestLifecycle.AWAITING_EXECUTION,
                approval_required=approval_required,
                approval_reasons=approval_reasons,
            )
        if approval_required:
            return self._update(
                record,
                lifecycle=MissionRequestLifecycle.AWAITING_APPROVAL,
                approval_required=True,
                approval_reasons=approval_reasons,
            )
        return self._submit(record)

    def _submit(self, record: MissionRequestRecord) -> MissionRequestRecord:
        """Submit the current complete plan and reduce the receipt to a stable request state."""
        self._assert_deliberation_configuration(record, require_original=True)
        if record.submission_intent is not None and not record.submission_intent.permits(
            record.draft_revision, record.draft_digest
        ):
            raise MissionRequestError(
                "submission requires original intent or an exact execute grant"
            )
        plan = record.plan
        if plan is None:
            raise MissionRequestError("cannot submit a request without a MissionPlan")
        assessment: InitialOperationAssessment | None = None
        if (
            record.recovery_evidence is not None
            and record.recovery_evidence.action is RecoveryAction.RECHECK_DEPLOYMENT
            and not self._controller_preflight_enabled
        ):
            raise MissionRequestError(
                "deployment-held request requires enabled preflight before retry"
            )
        if self._controller_preflight_enabled:
            record, assessment = self._assess_deployment(record, plan)
            if assessment is None or assessment.decision != "not_blocked":
                return self._recover_deployment_hold(record, assessment)
        held = self._check_passage(record, plan, refresh=True)
        if held is not None:
            return held
        record = self._update(
            record,
            lifecycle=MissionRequestLifecycle.SUBMITTING,
            approval_required=False,
            submission_evidence=None,
            admission_evidence=None,
            recovery_evidence=self._recovery_evidence(
                record,
                FailureStage.CONTROLLER_SUBMISSION,
                FailureReason.SUBMISSION_IN_FLIGHT,
                deployment_assessment=assessment,
            ),
        )
        try:
            if self.posture_verifier is not None:
                from mission.security_context import authenticated_tenant

                self.posture_verifier.prepare(plan, authenticated_tenant())
            observed_submit = getattr(self._controller, "submit_plan_observed", None)

            def before_send(evidence: ControllerSubmissionEvidence) -> None:
                """Durably bind actual prepared bytes before the sole external POST effect."""
                nonlocal record
                record = self._update(
                    record, submission_evidence=replace(evidence, request_id=record.request_id)
                )

            receipt = (
                observed_submit(plan, before_send)
                if callable(observed_submit)
                else self._controller.submit_plan(plan)
            )
            self._validate_submission_receipt(record, receipt)
            if self.posture_verifier is not None:
                self.posture_verifier.admission_result(plan, accepted=receipt.accepted)
        except Exception as error:
            observed = (
                error.submission_evidence if isinstance(error, MissionControllerError) else None
            )
            return self._update(
                record,
                lifecycle=MissionRequestLifecycle.FAILED,
                issues=(f"submission failed: {error}",),
                submission_evidence=(
                    replace(observed, request_id=record.request_id) if observed else None
                ),
                failure_evidence=self._failure_evidence(
                    record, "controller_submission", str(error)
                ),
                recovery_evidence=self._recovery_evidence(
                    record, FailureStage.CONTROLLER_SUBMISSION, FailureReason.SUBMISSION_AMBIGUOUS
                ),
            )
        return self._reduce_submission_receipt(record, receipt)

    def _assess_deployment(
        self, record: MissionRequestRecord, plan: MissionPlan
    ) -> tuple[MissionRequestRecord, InitialOperationAssessment | None]:
        """Observe initial support once; keep deployment holds outside semantic review.

        Explicit retry reevaluates the same approved plan and immutable context.
        This query does not call a Provider, change dialogue or submit a Mission;
        optional reconsideration is a separate, durably budgeted transition.
        Unknown candidates in a usable assessment
        are allowed; not_blocked is neither feasibility nor admission evidence.
        """
        record = self._update(
            record,
            lifecycle=MissionRequestLifecycle.SUBMITTING,
            approval_required=False,
            submission_evidence=None,
            admission_evidence=None,
            failure_evidence=None,
            recovery_evidence=self._recovery_evidence(
                record,
                FailureStage.CONTROLLER_PREFLIGHT,
                FailureReason.DEPLOYMENT_ASSESSMENT_UNAVAILABLE,
                deployment_assessment=None,
            ),
        )
        assessment = None
        detail = "Controller initial support assessment unavailable"
        reason = FailureReason.DEPLOYMENT_ASSESSMENT_UNAVAILABLE
        try:
            assessor = getattr(self._controller, "assess_initial_support", None)
            if not callable(assessor):
                raise MissionControllerError("configured Controller has no initial assessment port")
            result = assessor(plan)
            if not isinstance(result, InitialOperationAssessment) or not result.matches_plan(plan):
                raise MissionControllerError(
                    "Controller assessment is detached from the reviewed plan"
                )
            assessment = result
            if assessment.decision == "not_blocked":
                return record, assessment
            detail = assessment.reason_code
            if assessment.decision == "blocked":
                reason = FailureReason.DEPLOYMENT_SUPPORT_BLOCKED
        except Exception as error:
            detail = (
                "Controller initial support assessment unavailable: "
                f"{type(error).__name__}: {error}"
            )
        recovery = self._recovery_evidence(
            record,
            FailureStage.CONTROLLER_PREFLIGHT,
            reason,
            deployment_assessment=assessment,
        )
        record = self._update(
            record,
            lifecycle=MissionRequestLifecycle.BLOCKED,
            approval_required=False,
            issues=(detail,),
            failure_evidence=self._failure_evidence(record, "controller_preflight", detail, reason),
            recovery_evidence=recovery,
        )
        return record, assessment

    def _recover_deployment_hold(
        self, record: MissionRequestRecord, assessment: InitialOperationAssessment | None
    ) -> MissionRequestRecord:
        """Retain actual deployment-reconsideration model identity within the original dialogue."""
        identity = self._assert_deliberation_configuration(record, require_original=True)
        with trace_deliberation(record.request_id, identity):
            return self._recover_deployment_hold_traced(record, assessment)

    def _recover_deployment_hold_traced(
        self, record: MissionRequestRecord, assessment: InitialOperationAssessment | None
    ) -> MissionRequestRecord:
        """Let MI propose one bounded next step, then re-enter ordinary Review and Control.

        Time/count budgets are persisted before each model effect. A repeat reply,
        expired source, unbound feedback or submission ambiguity cannot trigger
        another call. Transport faults are recorded, never automatically retried.
        """
        if not self._max_deployment_recovery_attempts or assessment is None:
            return record
        plan = record.plan
        context = self._require_grounding_context(record)
        intent_assessment = record.assessment
        if (
            self._submission_attempted(record)
            or plan is None
            or intent_assessment is None
            or assessment.schema_version not in DIAGNOSTIC_SCHEMAS
            or assessment.reason_code
            in {
                "source_unconfigured",
                "source_expired",
                "controller_restored",
                "world_already_admitted",
            }
            or any(
                item is None
                for item in (
                    assessment.source_digest,
                    assessment.world_snapshot_digest,
                    assessment.local_how_digest,
                )
            )
            or assessment.received_at_ms is None
            or assessment.expires_at_ms is None
            or not assessment.received_at_ms <= assessment.assessed_at_ms < assessment.expires_at_ms
            or not 0 < assessment.expires_at_ms - assessment.received_at_ms <= 600_000
            or not record.review_history
            or not record.review_history[-1].review.approved
            or record.review_history[-1].draft_digest != record.draft_digest
            or record.review_history[-1].grounding_context_digest != context.context_digest
        ):
            return record
        now = self._clock()
        session = record.deployment_recovery or DeploymentRecoverySession(
            record.request_id,
            record.mission_id,
            self._max_deployment_recovery_attempts,
            now,
            now + self._deployment_recovery_timeout_ms,
        )
        if (
            len(session.attempts)
            >= min(session.max_attempts, self._max_deployment_recovery_attempts)
            or not session.started_at_ms <= now < session.expires_at_ms
        ):
            return self._update(
                record, issues=(*record.issues, "deployment recovery count/time budget exhausted")
            )
        comparable = assessment.to_json()
        comparable.pop("assessed_at_ms")
        if session.attempts:
            prior_attempt = session.attempts[-1]
            if prior_attempt.grounding_context_digest != context.context_digest or any(
                getattr(prior_attempt.assessment, field) != getattr(assessment, field)
                for field in (
                    "source_digest",
                    "world_snapshot_digest",
                    "local_how_digest",
                    "received_at_ms",
                    "expires_at_ms",
                )
            ):
                return self._update(
                    record,
                    issues=(
                        *record.issues,
                        "deployment recovery context/source changed; recovery held",
                    ),
                )
            previous = prior_attempt.assessment.to_json()
            previous.pop("assessed_at_ms")
            if previous == comparable:
                return self._update(
                    record, issues=(*record.issues, "unchanged deployment feedback; recovery held")
                )
        attempt = DeploymentRecoveryAttempt(
            len(session.attempts) + 1,
            frozen_document(plan.to_json()),
            canonical_plan_digest(plan.to_json()),
            context.context_digest,
            assessment,
            now,
        )
        session = replace(session, attempts=(*session.attempts, attempt))
        record = self._update(
            record, lifecycle=MissionRequestLifecycle.REPAIRING, deployment_recovery=session
        )
        raw: JSONObject | None = None
        decision: DeploymentRecoveryDecision | None = None
        error: Exception | None = None
        try:
            reconsider = getattr(self._repairer, "reconsider_deployment", None)
            if not callable(reconsider):
                raise MissionRequestError("deployment reconsideration port unavailable")
            result = reconsider(
                record.mission_id,
                intent_assessment.grounded_intent(),
                plan,
                assessment,
                self._capability_catalog,
                context,
                session,
            )
            if (
                not isinstance(result, tuple)
                or len(result) != 2
                or not isinstance(result[0], DeploymentRecoveryDecision)
                or not isinstance(result[1], dict)
            ):
                raise MissionRequestError("deployment reconsideration returned invalid evidence")
            decision, raw = result
            frozen_document(raw)
            if (
                decision.replacement_plan is not None
                and decision.replacement_plan.mission.mission_id != record.mission_id
            ):
                raise MissionRequestError("deployment reconsideration changed Mission identity")
        except Exception as failure:
            error = failure
            raw = None
            observed = getattr(failure, "recovery_provider_output", None)
            if isinstance(observed, dict):
                try:
                    frozen_document(observed)
                except (ValueError, TypeError):
                    pass
                else:
                    raw = observed
            if isinstance(
                failure, RejectedPlanError | MissionIdentityError | DraftValidationUnavailable
            ):
                record = self._record_rejected_output(record, context, failure, "repairer")
        finished = self._clock()
        if finished < attempt.started_at_ms:
            finished = attempt.started_at_ms
            error = error or MissionRequestError(
                "deployment recovery clock regressed; result not applied"
            )
        expired = finished >= session.expires_at_ms
        attempt = replace(
            attempt,
            finished_at_ms=finished,
            outcome="failed" if error else "expired" if expired else "decided",
            decision=None if error else decision,
            provider_output_json=frozen_document(raw) if raw is not None else None,
            error_type=type(error).__name__ if error else None,
        )
        session = replace(session, attempts=(*session.attempts[:-1], attempt))
        record = self._update(
            record, lifecycle=MissionRequestLifecycle.BLOCKED, deployment_recovery=session
        )
        if error is not None:
            return self._update(
                record,
                issues=(f"deployment reconsideration failed: {type(error).__name__}",),
                failure_evidence=self._failure_evidence(
                    record, "repairer", type(error).__name__, classify_failure(error)
                ),
            )
        if expired or decision is None:
            return self._update(record, issues=("deployment recovery time budget exhausted",))
        if decision.action is DeploymentRecoveryAction.WAIT:
            return self._update(record, issues=(assessment.reason_code, decision.explanation))
        if decision.action is DeploymentRecoveryAction.RECHECK:
            return self._submit(record)
        replacement = decision.replacement_plan
        if (
            replacement is None
            or canonical_plan_digest(replacement.to_json()) == record.draft_digest
        ):
            return self._update(
                record, issues=("deployment reconsideration returned an unchanged draft",)
            )
        try:
            record = self._record_draft(
                record, intent_assessment, intent_assessment.grounded_intent(), replacement
            )
        except Exception as failure:
            return self._update(
                record,
                issues=("deployment replacement failed deterministic admission",),
                failure_evidence=self._failure_evidence(
                    record, "draft_validation", str(failure), classify_failure(failure)
                ),
            )
        return self._review_and_advance(record, intent_assessment.grounded_intent())

    def _reduce_submission_receipt(
        self, record: MissionRequestRecord, receipt: SubmissionReceipt
    ) -> MissionRequestRecord:
        """Persist the actual receipt and stable lifecycle together without replaying a POST."""
        evidence = (
            replace(receipt.evidence, request_id=record.request_id) if receipt.evidence else None
        )
        if receipt.accepted:
            return self._update(
                record,
                lifecycle=MissionRequestLifecycle.ACCEPTED,
                issues=(),
                submission_evidence=evidence,
                failure_evidence=None,
                recovery_evidence=self._recovery_evidence(
                    record,
                    FailureStage.CONTROLLER_SUBMISSION,
                    FailureReason.SUBMISSION_ACCEPTED,
                    receipt.status_code,
                ),
            )
        return self._update(
            record,
            lifecycle=MissionRequestLifecycle.BLOCKED,
            submission_evidence=evidence,
            issues=(f"Controller HTTP {receipt.status_code}: {receipt.detail}",),
            failure_evidence=self._failure_evidence(
                record, "controller_submission", receipt.detail
            ),
            recovery_evidence=self._recovery_evidence(
                record,
                FailureStage.CONTROLLER_SUBMISSION,
                FailureReason.SUBMISSION_REJECTED
                if receipt.status_code in {400, 409, 422}
                else FailureReason.SUBMISSION_AMBIGUOUS,
                receipt.status_code,
            ),
        )

    def _validate_submission_receipt(
        self, record: MissionRequestRecord, receipt: SubmissionReceipt
    ) -> None:
        """Reject contradictory receipts without claiming definitive non-acceptance."""
        evidence = receipt.evidence
        plan = record.plan
        if (
            plan is None
            or record.draft_digest != _plan_digest(plan)
            or plan.mission.mission_id != record.mission_id
            or type(receipt.accepted) is not bool
            or type(receipt.status_code) is not int
            or not 100 <= receipt.status_code <= 599
            or receipt.accepted != (receipt.status_code in {200, 202})
            or (
                evidence is not None
                and (
                    evidence.submitted_mission_id != record.mission_id
                    or evidence.submitted_plan_digest != record.draft_digest
                    or evidence.controller_status_code != receipt.status_code
                    or evidence.transport_error is not None
                    or (
                        receipt.accepted
                        and (
                            evidence.controller_mission_id != record.mission_id
                            or not isinstance(evidence.controller_group_id, str)
                            or not evidence.controller_group_id.strip()
                            or len(evidence.controller_group_id) > 256
                            or evidence.transport_error is not None
                        )
                    )
                )
            )
        ):
            failure = MissionControllerError("Controller receipt contradicts the submitted draft")
            failure.submission_evidence = evidence
            raise failure

    def _update(
        self,
        record: MissionRequestRecord,
        *,
        dialogue: tuple[DialogueTurn, ...] | None = None,
        lifecycle: MissionRequestLifecycle | None = None,
        assessment: IntentAssessment | None | _Unset = _UNSET,
        plan: MissionPlan | None | _Unset = _UNSET,
        draft_revision: int | None = None,
        draft_digest: str | None | _Unset = _UNSET,
        approval_required: bool | None = None,
        issues: tuple[str, ...] | None = None,
        repair_attempts: int | None = None,
        review_history: tuple[MissionPlanReviewAttempt, ...] | None = None,
        approval_reasons: tuple[str, ...] | None = None,
        grounding_context: GroundingContextSnapshot | None | _Unset = _UNSET,
        submission_evidence: ControllerSubmissionEvidence | None | _Unset = _UNSET,
        failure_evidence: JSONObject | None | _Unset = _UNSET,
        rejected_drafts: tuple[RejectedDraftEvidence, ...] | None = None,
        recovery_evidence: RequestRecoveryEvidence | None | _Unset = _UNSET,
        admission_evidence: ControllerAdmissionEvidence | None | _Unset = _UNSET,
        deployment_recovery: DeploymentRecoverySession | None | _Unset = _UNSET,
        submission_intent: SubmissionIntent | None | _Unset = _UNSET,
    ) -> MissionRequestRecord:
        """Persist one immutable state replacement with a fresh update timestamp."""
        updated = replace(
            record,
            submission_intent=record.submission_intent
            if isinstance(submission_intent, _Unset)
            else submission_intent,
            deployment_recovery=record.deployment_recovery
            if isinstance(deployment_recovery, _Unset)
            else deployment_recovery,
            dialogue=record.dialogue if dialogue is None else dialogue,
            lifecycle=record.lifecycle if lifecycle is None else lifecycle,
            assessment=(record.assessment if isinstance(assessment, _Unset) else assessment),
            plan=record.plan if isinstance(plan, _Unset) else plan,
            draft_revision=(record.draft_revision if draft_revision is None else draft_revision),
            draft_digest=(
                record.draft_digest if isinstance(draft_digest, _Unset) else draft_digest
            ),
            approval_required=(
                record.approval_required if approval_required is None else approval_required
            ),
            issues=record.issues if issues is None else issues,
            repair_attempts=(
                record.repair_attempts if repair_attempts is None else repair_attempts
            ),
            review_history=(record.review_history if review_history is None else review_history),
            rejected_drafts=(
                record.rejected_drafts if rejected_drafts is None else rejected_drafts
            ),
            approval_reasons=(
                record.approval_reasons if approval_reasons is None else approval_reasons
            ),
            grounding_context=(
                record.grounding_context
                if isinstance(grounding_context, _Unset)
                else grounding_context
            ),
            updated_at_ms=self._clock(),
            submission_evidence=(
                record.submission_evidence
                if isinstance(submission_evidence, _Unset)
                else submission_evidence
            ),
            failure_evidence=(
                record.failure_evidence
                if isinstance(failure_evidence, _Unset)
                else failure_evidence
            ),
            recovery_evidence=(
                record.recovery_evidence
                if isinstance(recovery_evidence, _Unset)
                else recovery_evidence
            ),
            admission_evidence=(
                record.admission_evidence
                if isinstance(admission_evidence, _Unset)
                else admission_evidence
            ),
        )
        self._save_record(updated)
        return updated

    def _save_record(self, record: MissionRequestRecord) -> None:
        """Atomically link transitions to configuration and actual call evidence."""
        context = record.grounding_context
        evidence = provenance_snapshot(
            self._provenance_identity,
            record.request_id,
            context.dialogue_digest
            if context is not None
            else dialogue_digest(tuple(turn.to_json() for turn in record.dialogue)),
            canonical_plan_digest(record.to_json()),
            context.context_digest if context is not None else None,
            record.draft_revision,
            record.lifecycle.value,
        )
        self._store.save(record, provenance=evidence)

    def _recovery_evidence(
        self,
        record: MissionRequestRecord,
        stage: FailureStage,
        reason: FailureReason,
        status_code: int | None = None,
        deployment_assessment: InitialOperationAssessment | None | _Unset = _UNSET,
    ) -> RequestRecoveryEvidence:
        """Freeze the recovery boundary beside its draft/context before an external effect."""
        return RequestRecoveryEvidence(
            record.request_id,
            record.mission_id,
            stage,
            reason,
            record.draft_revision,
            record.draft_digest,
            record.grounding_context.context_digest if record.grounding_context else None,
            self._clock(),
            status_code,
            deployment_assessment=(
                record.recovery_evidence.deployment_assessment
                if record.recovery_evidence is not None
                else None
            )
            if isinstance(deployment_assessment, _Unset)
            else deployment_assessment,
        )

    def _submission_attempted(self, record: MissionRequestRecord) -> bool:
        """Fence submitted and ambiguous legacy plans without inspecting diagnostic wording."""
        if record.recovery_evidence is not None:
            return record.recovery_evidence.stage is FailureStage.CONTROLLER_SUBMISSION
        if record.submission_evidence is not None:
            return True
        if record.submission_intent is not None and not record.submission_intent.permits(
            record.draft_revision, record.draft_digest
        ):
            return False
        failure = record.failure_evidence
        if failure is not None and (
            failure.get("request_id") == record.request_id
            and failure.get("mission_id") == record.mission_id
        ):
            stage = failure.get("stage")
            if isinstance(stage, str) and stage in {item.value for item in FailureStage}:
                return stage == FailureStage.CONTROLLER_SUBMISSION.value
        return record.plan is not None and record.lifecycle in {
            MissionRequestLifecycle.FAILED,
            MissionRequestLifecycle.BLOCKED,
        }

    def _failure_evidence(
        self,
        record: MissionRequestRecord,
        stage: str,
        detail: str,
        reason: FailureReason | None = None,
    ) -> JSONObject:
        """Observe the failing boundary without changing retry or lifecycle policy."""
        return {
            "schema_version": "roboguide.mission-request-failure/v0.1",
            "request_id": record.request_id,
            "mission_id": record.mission_id,
            "stage": stage,
            "failure_owner": "MODEL"
            if stage in {"interpreter", "planner", "draft_validation", "reviewer", "repairer"}
            and reason
            not in {
                FailureReason.INTERNAL_FAILURE,
                FailureReason.PROVIDER_AUTHENTICATION,
                FailureReason.PROVIDER_CONFIGURATION,
                FailureReason.PROVIDER_REJECTION,
                FailureReason.PROVIDER_TRANSPORT,
                FailureReason.PROVIDER_TRANSIENT,
            }
            else "SUT_SYSTEM",
            "detail": detail,
            "observed_at_ms": self._clock(),
        }

    def _require_grounding_context(self, record: MissionRequestRecord) -> GroundingContextSnapshot:
        """Return the immutable context shared by this deliberation or fail closed."""
        if record.grounding_context is None:
            raise MissionRequestError("Mission deliberation has no grounding context snapshot")
        return record.grounding_context

    def _validate_grounding_context(
        self,
        record: MissionRequestRecord,
        context: GroundingContextSnapshot,
    ) -> None:
        """Reject a reader result not bound to the exact request and current model input."""
        expected_dialogue = dialogue_digest(tuple(turn.to_json() for turn in record.dialogue))
        if context.request_id != record.request_id:
            raise MissionRequestError("grounding reader returned another Mission Request context")
        if context.dialogue_digest != expected_dialogue:
            raise MissionRequestError("grounding reader returned a stale dialogue context")

    def _clarification_questions(
        self, record: MissionRequestRecord, questions: tuple[str, ...]
    ) -> tuple[DialogueTurn, ...]:
        """Create ordered Mission Intelligence question turns without mixing review evidence."""
        created_at_ms = self._clock()
        offset = len(record.dialogue)
        return tuple(
            DialogueTurn(
                turn_id=f"turn-{offset + index + 1:04d}",
                speaker=DialogueSpeaker.MISSION_INTELLIGENCE,
                kind=DialogueTurnKind.CLARIFICATION_QUESTION,
                content=question,
                created_at_ms=created_at_ms,
            )
            for index, question in enumerate(questions)
        )

    def _clarification_answer(
        self, record: MissionRequestRecord, text: str, question_id: str | None
    ) -> DialogueTurn:
        """Bind an answer only when its target is explicit or uniquely inferable."""
        answered = {turn.in_reply_to for turn in record.dialogue if turn.in_reply_to is not None}
        current_questions: list[DialogueTurn] = []
        for turn in reversed(record.dialogue):
            if turn.kind is not DialogueTurnKind.CLARIFICATION_QUESTION:
                break
            if turn.turn_id not in answered:
                current_questions.append(turn)
        current_questions.reverse()
        if question_id is not None:
            question = next(
                (turn for turn in current_questions if turn.turn_id == question_id),
                None,
            )
            if question is None:
                raise MissionRequestError(
                    "question_id must identify a current unanswered clarification question"
                )
        else:
            question = current_questions[0] if len(current_questions) == 1 else None
        return DialogueTurn(
            turn_id=f"turn-{len(record.dialogue) + 1:04d}",
            speaker=DialogueSpeaker.USER,
            kind=DialogueTurnKind.CLARIFICATION_ANSWER,
            content=text,
            created_at_ms=self._clock(),
            in_reply_to=None if question is None else question.turn_id,
        )

    def _recover_interrupted(self) -> None:
        """Fence process-interrupted transient states instead of resuming model or HTTP effects."""
        transient = {
            MissionRequestLifecycle.RECEIVED,
            MissionRequestLifecycle.INTERPRETING,
            MissionRequestLifecycle.DRAFTED,
            MissionRequestLifecycle.REVIEWING,
            MissionRequestLifecycle.REPAIRING,
            MissionRequestLifecycle.SUBMITTING,
        }
        for record in self._store.records():
            if record.lifecycle in transient:
                if (
                    record.recovery_evidence is not None
                    and record.recovery_evidence.stage is FailureStage.CONTROLLER_PREFLIGHT
                ):
                    session = record.deployment_recovery
                    if (
                        session is not None
                        and session.attempts
                        and session.attempts[-1].outcome == "pending"
                    ):
                        interrupted = replace(
                            session.attempts[-1],
                            outcome="interrupted",
                            finished_at_ms=max(self._clock(), session.attempts[-1].started_at_ms),
                        )
                        record = self._update(
                            record,
                            deployment_recovery=replace(
                                session, attempts=(*session.attempts[:-1], interrupted)
                            ),
                        )
                    issue = "Controller preflight interrupted by Mission Service restart"
                    self._update(
                        record,
                        lifecycle=MissionRequestLifecycle.BLOCKED,
                        approval_required=False,
                        issues=(issue,),
                        failure_evidence=self._failure_evidence(
                            record,
                            FailureStage.CONTROLLER_PREFLIGHT.value,
                            issue,
                            FailureReason.DEPLOYMENT_ASSESSMENT_UNAVAILABLE,
                        ),
                        recovery_evidence=self._recovery_evidence(
                            record,
                            FailureStage.CONTROLLER_PREFLIGHT,
                            FailureReason.DEPLOYMENT_ASSESSMENT_UNAVAILABLE,
                            deployment_assessment=None,
                        ),
                    )
                    continue
                sent = record.submission_evidence
                if (
                    record.lifecycle is MissionRequestLifecycle.SUBMITTING
                    and sent is not None
                    and sent.request_id == record.request_id
                    and sent.controller_status_code in {200, 202, 400, 409, 422}
                ):
                    try:
                        self._validate_submission_receipt(
                            record,
                            SubmissionReceipt(
                                sent.controller_status_code in {200, 202},
                                sent.controller_status_code,
                                "restored durable Controller receipt",
                                sent,
                            ),
                        )
                    except MissionControllerError:
                        pass
                    else:
                        # The real receipt was saved atomically before the
                        # service crashed. Reduce that existing fact; never
                        # replay the POST or infer acceptance from a lookup.
                        self._reduce_submission_receipt(
                            record,
                            SubmissionReceipt(
                                sent.controller_status_code in {200, 202},
                                sent.controller_status_code,
                                "restored durable Controller receipt",
                                sent,
                            ),
                        )
                        continue
                stages = {
                    MissionRequestLifecycle.RECEIVED: FailureStage.GROUNDING,
                    MissionRequestLifecycle.INTERPRETING: FailureStage.INTERPRETER
                    if record.grounding_context is not None
                    else FailureStage.GROUNDING,
                    MissionRequestLifecycle.DRAFTED: FailureStage.DRAFT_VALIDATION,
                    MissionRequestLifecycle.REVIEWING: FailureStage.REVIEWER,
                    MissionRequestLifecycle.REPAIRING: FailureStage.REPAIRER,
                    MissionRequestLifecycle.SUBMITTING: FailureStage.CONTROLLER_SUBMISSION,
                }
                stage = stages[record.lifecycle]
                issue = (
                    "submission interrupted by Mission Service restart"
                    if record.lifecycle is MissionRequestLifecycle.SUBMITTING
                    else "deliberation interrupted by Mission Service restart"
                )
                self._update(
                    record,
                    lifecycle=MissionRequestLifecycle.FAILED,
                    approval_required=False,
                    issues=(issue,),
                    failure_evidence=self._failure_evidence(
                        record, stage.value, issue, FailureReason.INTERNAL_FAILURE
                    ),
                    recovery_evidence=self._recovery_evidence(
                        record,
                        stage,
                        FailureReason.SUBMISSION_AMBIGUOUS
                        if record.lifecycle is MissionRequestLifecycle.SUBMITTING
                        else FailureReason.DELIBERATION_INTERRUPTED,
                    ),
                )


def _plan_digest(plan: MissionPlan) -> str:
    """Compute the immutable approval identity of one canonical MissionPlan draft."""
    return canonical_plan_digest(plan.to_json())


def _merge_approval_reasons(*groups: tuple[str, ...]) -> tuple[str, ...]:
    """Deduplicate approval reasons in stable order without discarding any gate."""
    seen: set[str] = set()
    merged: list[str] = []
    for group in groups:
        for reason in group:
            if reason not in seen:
                seen.add(reason)
                merged.append(reason)
    return tuple(merged)


def _clone_prevalidated_plan_document(plan_document: JSONObject) -> JSONObject:
    """Validate basic JSON shape and clone an operator-supplied MissionPlan document."""
    if not isinstance(plan_document, dict) or not all(
        isinstance(key, str) for key in plan_document
    ):
        raise MissionRequestError("prevalidated plan must be a JSON object")
    try:
        cloned = json.loads(json.dumps(plan_document, allow_nan=False))
    except (TypeError, ValueError) as error:
        raise MissionRequestError("prevalidated plan must be finite JSON") from error
    if not isinstance(cloned, dict):
        raise MissionRequestError("prevalidated plan must be a JSON object")
    mission = cloned.get("mission")
    if not isinstance(mission, dict):
        raise MissionRequestError("prevalidated plan must contain a mission object")
    objective = mission.get("objective")
    if not isinstance(objective, str) or not objective.strip():
        raise MissionRequestError("prevalidated plan mission.objective must be nonblank text")
    mission_id = mission.get("id")
    if mission_id is not None and (not isinstance(mission_id, str) or not mission_id.strip()):
        raise MissionRequestError("prevalidated plan mission.id must be nonblank text")
    return cast(JSONObject, cloned)


def _fresh_recovery_bindings(snapshot: GroundingContextSnapshot) -> set[tuple[str, str, str, str]]:
    """Bind explicit loaded-access clearance to its attributed channel and verified prior."""
    digests = {
        item.artifact.get("content_digest")
        for item in snapshot.memory_evidence
        if item.content is not None
        and item.artifact is not None
        and isinstance(item.artifact.get("content_digest"), str)
    }
    result = set()
    for state in snapshot.state_evidence:
        if (
            state.payload_schema != PASSAGE_STATE_SCHEMA
            or state.freshness is not GroundingFreshness.FRESH
        ):
            continue
        value = state.value
        if (
            not isinstance(value, dict)
            or value.get("status") != "open"
            or value.get("reason") not in PASSAGE_CLEARANCE_REASONS
        ):
            continue
        digest = value.get("artifact_digest")
        if isinstance(digest, str) and digest in digests:
            result.add((state.object_id, state.source, state.channel_id, digest))
    return result
