"""Read-only assembly of bounded Mission grounding evidence from existing projections."""

from __future__ import annotations

import hashlib
import http.client
import json
import math
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from email.message import Message
from pathlib import Path
from typing import Any, Protocol, cast

from mission.embodied_evidence import (
    EMBODIED_MEMORY_CONTENT_SCHEMAS,
    FAILURE_EPISODE_SCHEMA,
    FAILURE_EPISODE_V2_SCHEMA,
    MAX_EMBODIED_MEMORY_BYTES,
    MAX_SCENE_TOPOLOGY_BYTES,
    PASSAGE_STATE_SCHEMA,
    EmbodiedEvidenceError,
    SceneTopologyEvidence,
    canonical_embodied_bytes,
    qualify_passage_state_for_world,
    validate_embodied_memory_content,
)
from mission.entity_planning import EntityPlanningEvidence
from mission.failure_index import FailureDeadline, IndexedFailure, VerifiedFailureIndex
from mission.grounding_context import (
    GroundingContextError,
    GroundingContextSizeError,
    GroundingContextSnapshot,
    GroundingFreshness,
    GroundingGap,
    MemoryContentStatus,
    MemoryGroundingEvidence,
    StateGroundingEvidence,
    dialogue_digest,
    evidence_id,
    grounding_selection_policy_ref,
)
from mission.models import JSONObject, JSONValue
from mission.origin_evidence import MAX_ORIGIN_BYTES, ORIGIN_SCHEMA, canonical_origin
from mission.passage_planning import PASSAGE_COVERAGE_GAPS, PassageScope
from mission.planning_world_evidence import (
    AuthoritativePlanningWorldEvidence,
    PlanningWorldEvidenceError,
)
from mission.request_record import DialogueTurn
from mission.scene_grounding import SCENE_TARGETS_SCHEMA, qualify_scene_targets
from mission.security_context import authenticated_tenant
from mission.semantic_evidence import AuthoritativeSemanticEvidence, SemanticEvidenceError

MAX_GROUNDING_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_SEMANTIC_EVIDENCE_BYTES = 512 * 1024
PHYSICAL_REPORT_SCHEMA = "roboguide.world.robot-physical-observation/v0.1"
_STATE_RECORD_FIELDS = {
    "object",
    "semantic",
    "source",
    "channel_id",
    "value",
    "stale",
}
_STATE_VALUE_FIELDS = {
    "payload_schema",
    "value",
    "source_observed_at_ms",
    "received_at_ms",
    "valid_for_ms",
    "confidence_millionths",
    "source_epoch",
    "sequence",
}
_MEMORY_MANIFEST_FIELDS = {
    "schema",
    "selector",
    "kind",
    "provider_id",
    "owner",
    "scope",
    "visibility",
    "payload_schema",
    "media_type",
    "artifact",
    "source_mission_id",
    "source_execution_id",
    "source_task_ref",
    "created_at",
}
_SPATIAL_MEMORY_VIEW_FIELDS = {
    *_MEMORY_MANIFEST_FIELDS,
    "typed_extension",
    "status",
}


class GroundingReadError(RuntimeError):
    """Report an invalid endpoint, transport failure, or malformed grounding projection."""


class GroundingAcquisitionError(GroundingReadError):
    """Report a transient source acquisition failure that may succeed on bounded retry."""


class MissionGroundingReader(Protocol):
    """Capture one immutable context without granting Mission Intelligence State authority."""

    def capture(
        self,
        request_id: str,
        dialogue: tuple[DialogueTurn, ...],
        captured_at_ms: int,
    ) -> GroundingContextSnapshot:
        """Return evidence bound to the exact supplied dialogue revision."""
        ...


class EmptyMissionGroundingReader:
    """Provide a valid empty snapshot for offline and compatibility composition roots."""

    def capture(
        self,
        request_id: str,
        dialogue: tuple[DialogueTurn, ...],
        captured_at_ms: int,
    ) -> GroundingContextSnapshot:
        """Create an empty context that still carries request and dialogue identity."""
        return GroundingContextSnapshot.create(
            request_id=request_id,
            dialogue_digest=dialogue_digest(tuple(turn.to_json() for turn in dialogue)),
            captured_at_ms=captured_at_ms,
            selection_policy_ref=grounding_selection_policy_ref(frozenset()),
        )


class GroundingJsonTransport(Protocol):
    """Fetch one bounded JSON object behind an injectable read-only transport boundary."""

    def get_json(self, url: str, timeout_seconds: float) -> JSONObject:
        """Return one decoded object or raise a stable grounding transport failure."""
        ...


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject redirects so configured grounding authorities cannot change at response time."""

    def redirect_request(
        self,
        request: urllib.request.Request,
        response: Any,
        code: int,
        msg: str,
        headers: Message,
        newurl: str,
    ) -> None:
        """Reject a server-selected target without issuing another request."""
        raise GroundingReadError(f"grounding endpoint returned redirect HTTP {code}")


class GroundingContentTransport(Protocol):
    """Read bounded exact bytes from the same configured and authenticated Artifact authority."""

    def get_bytes(self, url: str, timeout_seconds: float) -> bytes:
        """Return exact response bytes without JSON normalization or redirect following."""
        ...


class UrllibGroundingJsonTransport:
    """Read bounded JSON from fixed State and Memory HTTP origins."""

    def __init__(self, tls_contexts: dict[str, ssl.SSLContext] | None = None) -> None:
        """Create a redirect-rejecting opener for all grounding reads."""
        self._opener = urllib.request.build_opener(_NoRedirectHandler())
        self._tls_openers = {
            origin: urllib.request.build_opener(
                _NoRedirectHandler(), urllib.request.HTTPSHandler(context=context)
            )
            for origin, context in (tls_contexts or {}).items()
        }

    def get_json(self, url: str, timeout_seconds: float) -> JSONObject:
        """Fetch one JSON document and distinguish retryable acquisition failures."""
        raw = self.get_bytes(url, timeout_seconds)
        try:
            decoded: object = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise GroundingReadError("grounding endpoint returned invalid JSON") from error
        if not isinstance(decoded, dict) or not all(isinstance(key, str) for key in decoded):
            raise GroundingReadError("grounding endpoint response must be an object")
        return cast(JSONObject, decoded)

    def get_bytes(self, url: str, timeout_seconds: float) -> bytes:
        """Fetch bounded original bytes under the existing origin, TLS and tenant constraints."""
        headers = {"Accept": "application/json"}
        tenant = authenticated_tenant()
        if tenant is not None:
            headers["X-RoboGuide-Tenant"] = tenant
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            parsed = urllib.parse.urlsplit(url)
            opener = self._tls_openers.get(f"{parsed.scheme}://{parsed.netloc}", self._opener)
            with opener.open(request, timeout=timeout_seconds) as response:
                if response.status != 200:
                    raise GroundingReadError(f"grounding endpoint returned HTTP {response.status}")
                raw = response.read(MAX_GROUNDING_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as error:
            failure = (
                GroundingAcquisitionError
                if error.code in {408, 425, 429, 500, 502, 503, 504}
                else GroundingReadError
            )
            raise failure(f"grounding endpoint returned HTTP {error.code}") from error
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as error:
            raise GroundingAcquisitionError(
                f"grounding endpoint request failed: {error}"
            ) from error
        if len(raw) > MAX_GROUNDING_RESPONSE_BYTES:
            raise GroundingReadError("grounding endpoint response exceeds local limit")
        return cast(bytes, raw)


@dataclass(slots=True)
class GroundingCaptureMetrics:
    """Per-capture transport measurements, outside the frozen evidence document."""

    request_id: str = ""
    catalog_requests: int = 0
    catalog_latency_ms: float = 0
    body_requests: int = 0
    body_bytes: int = 0
    memory_retrieval_latency_ms: float = 0
    body_latency_ms: float = 0
    state_requests: int = 0
    total_capture_latency_ms: float = 0
    excluded_candidates_count: int = 0
    index_hits: int = 0
    indexed_candidates: int = 0
    pending_candidates: int = 0
    grouped_candidates: int = 0
    failure_groups: tuple[tuple[str, tuple[str, ...]], ...] = ()


class HttpMissionGroundingReader:
    """Build a fail-soft snapshot from World State and Global Memory catalog metadata."""

    def __init__(
        self,
        controller_endpoint: str,
        artifact_endpoint: str,
        timeout_seconds: float,
        max_state_evidence: int,
        max_memory_evidence: int,
        transport: GroundingJsonTransport | None = None,
        *,
        admitted_world_payload_schemas: frozenset[str] = frozenset(),
        entity_planning_enabled: bool = False,
        max_gaps: int = 32,
        max_acquisition_attempts: int = 2,
        semantic_evidence_path: Path | None = None,
        planning_world_evidence_path: Path | None = None,
        planning_world_evidence_required: bool = False,
        admitted_memory_content_schemas: frozenset[str] = frozenset(),
        content_transport: GroundingContentTransport | None = None,
        scene_topology_path: Path | None = None,
        memory_query_limit: int | None = None,
        admitted_memory_providers: frozenset[str] | None = None,
        expected_world_digest: str | None = None,
        failure_index_enabled: bool = False,
        passage_scope: PassageScope | None = None,
        failure_deadlines: tuple[FailureDeadline, ...] = (),
    ) -> None:
        """Bind fixed origins and positive evidence budgets without accepting query injection."""
        self._controller_endpoint = _endpoint(controller_endpoint, "Controller")
        self._artifact_endpoint = _endpoint(artifact_endpoint, "Artifact")
        if timeout_seconds <= 0:
            raise GroundingReadError("grounding timeout must be positive")
        if (
            max_state_evidence <= 0
            or max_memory_evidence <= 0
            or max_gaps <= 0
            or max_acquisition_attempts <= 0
        ):
            raise GroundingReadError("grounding evidence budgets must be positive")
        self._timeout_seconds = timeout_seconds
        self._entity_planning_enabled = entity_planning_enabled
        self._max_state_evidence = max_state_evidence
        self._max_memory_evidence = max_memory_evidence
        self._max_gaps = max_gaps
        self._max_acquisition_attempts = max_acquisition_attempts
        self._transport = transport or UrllibGroundingJsonTransport()
        supported_content_schemas = {ORIGIN_SCHEMA} | EMBODIED_MEMORY_CONTENT_SCHEMAS
        if admitted_memory_content_schemas - supported_content_schemas:
            raise GroundingReadError("unsupported Memory content schema admission")
        if memory_query_limit is not None and not 1 <= memory_query_limit <= 512:
            raise GroundingReadError("grounding memory_query_limit must be between 1 and 512")
        self._admitted_memory_content_schemas = admitted_memory_content_schemas
        self._admitted_failure_schemas = admitted_memory_content_schemas.intersection(
            {FAILURE_EPISODE_SCHEMA, FAILURE_EPISODE_V2_SCHEMA}
        )
        self._scene_topology_path = scene_topology_path
        if expected_world_digest is not None and not re.fullmatch(
            r"sha256:[0-9a-f]{64}", expected_world_digest
        ):
            raise GroundingReadError("invalid grounding expected world digest")
        self._expected_world_digest = expected_world_digest
        self._passage_scope = passage_scope
        self._failure_deadlines = {rule.digest: rule for rule in failure_deadlines}
        if len(self._failure_deadlines) != len(failure_deadlines):
            raise GroundingReadError("duplicate failure review policy")
        if passage_scope is not None and scene_topology_path is None:
            raise GroundingReadError("a scoped passage reader requires a scene topology")
        self._failure_index = (
            VerifiedFailureIndex() if failure_index_enabled or passage_scope else None
        )
        if (
            self._failure_index or failure_deadlines
        ) and FAILURE_EPISODE_V2_SCHEMA not in admitted_memory_content_schemas:
            raise GroundingReadError("failure indexing requires admission of scoped failures")
        self._admitted_memory_providers = admitted_memory_providers
        self._last_metrics = GroundingCaptureMetrics()
        self._memory_query_limit = memory_query_limit
        self._content_transport = content_transport or (
            self._transport if isinstance(self._transport, UrllibGroundingJsonTransport) else None
        )
        if admitted_memory_content_schemas and self._content_transport is None:
            raise GroundingReadError("Memory content admission requires an exact-byte transport")
        self._semantic_evidence_path = semantic_evidence_path
        self._planning_world_evidence_path = planning_world_evidence_path
        if planning_world_evidence_required and planning_world_evidence_path is None:
            raise GroundingReadError("required planning world evidence needs a configured path")
        self._planning_world_evidence_required = planning_world_evidence_required
        if any(not schema.strip() for schema in admitted_world_payload_schemas):
            raise GroundingReadError("admitted World payload schemas must be nonblank")
        self._admitted_world_payload_schemas = admitted_world_payload_schemas
        self._selection_policy_ref = grounding_selection_policy_ref(admitted_world_payload_schemas)
        if PHYSICAL_REPORT_SCHEMA in admitted_world_payload_schemas:
            self._selection_policy_ref += "#physical-profile=v0.1"
        if SCENE_TARGETS_SCHEMA in admitted_world_payload_schemas:
            self._selection_policy_ref += "#scene-targets-profile=v0.2"
        if admitted_memory_content_schemas:
            self._selection_policy_ref += "#memory-content=" + ",".join(
                sorted(admitted_memory_content_schemas)
            )

        if admitted_memory_providers is not None or expected_world_digest is not None:
            policy = [
                sorted(admitted_memory_providers)
                if admitted_memory_providers is not None
                else None,
                expected_world_digest,
            ]
            self._selection_policy_ref += (
                "#isolation=" + hashlib.sha256(json.dumps(policy).encode()).hexdigest()
            )

        if self._failure_index:
            self._selection_policy_ref += "#failure-index=v1"
        if failure_deadlines:
            rules = sorted((r.digest, r.review_at_ms, r.expires_at_ms) for r in failure_deadlines)
            self._selection_policy_ref += (
                "#review=" + hashlib.sha256(json.dumps(rules).encode()).hexdigest()
            )
        if passage_scope:
            self._selection_policy_ref += "#passage-scope=" + passage_scope.fingerprint

    @property
    def passage_scope(self) -> PassageScope | None:
        """Expose the same fixed traversal profile to the draft admission boundary."""
        return self._passage_scope

    @property
    def last_metrics(self) -> GroundingCaptureMetrics:
        """Return a detached copy of the latest completed capture measurements."""
        return replace(self._last_metrics)

    def capture(
        self,
        request_id: str,
        dialogue: tuple[DialogueTurn, ...],
        captured_at_ms: int,
    ) -> GroundingContextSnapshot:
        """Capture independent State and Memory reads while retaining partial-failure gaps."""
        started = time.perf_counter_ns()
        metrics = GroundingCaptureMetrics(request_id=request_id)
        gaps = _GroundingGapCollector(
            self._max_gaps,
            prioritize_coverage=bool(self._admitted_failure_schemas),
        )
        scene_topology = self._read_scene_topology(gaps)
        state, state_read_clock = self._read_state(gaps, metrics)
        memory_started = time.perf_counter_ns()
        memory = self._read_memory(
            gaps,
            metrics,
            dialogue=dialogue,
            scene_topology=scene_topology,
            state=state,
            captured_at_ms=captured_at_ms,
        )
        metrics.memory_retrieval_latency_ms = (time.perf_counter_ns() - memory_started) / 1e6
        semantic_evidence = self._read_semantic_evidence(gaps)
        planning_world_evidence = self._read_planning_world_evidence(gaps)
        entity_planning = None
        if self._entity_planning_enabled:
            try:
                entity_planning = EntityPlanningEvidence.from_json(
                    self._get_json(f"{self._controller_endpoint}/v1/planning/entities?version=v0.2")
                )
            except (ValueError, GroundingReadError) as error:
                raise GroundingAcquisitionError(
                    f"required entity planning evidence unavailable: {error}"
                ) from error
        state = _physical_state_before_freeze(state, state_read_clock, gaps)
        snapshot = self._bounded_snapshot(
            entity_planning=entity_planning,
            scene_topology=scene_topology,
            request_id=request_id,
            dialogue_digest=dialogue_digest(tuple(turn.to_json() for turn in dialogue)),
            captured_at_ms=captured_at_ms,
            state_evidence=state,
            memory_evidence=memory,
            gaps=gaps.finish(),
            semantic_evidence=semantic_evidence,
            planning_world_evidence=planning_world_evidence,
        )

        metrics.total_capture_latency_ms = (time.perf_counter_ns() - started) / 1e6
        self._last_metrics = metrics
        return snapshot

    def _read_scene_topology(self, gaps: _GroundingGapCollector) -> SceneTopologyEvidence | None:
        """Read optional deployment scene topology without allowing query-time path overrides."""
        if self._scene_topology_path is None:
            return None
        try:
            raw = self._scene_topology_path.read_bytes()
            if len(raw) > MAX_SCENE_TOPOLOGY_BYTES:
                raise GroundingReadError("scene topology exceeds local limit")
            document = json.loads(raw.decode("utf-8"))
            return SceneTopologyEvidence.from_json(document)
        except (
            OSError,
            UnicodeDecodeError,
            json.JSONDecodeError,
            GroundingReadError,
            EmbodiedEvidenceError,
        ) as error:
            gaps.add("scene_topology_unavailable", "scene-topology", str(error))
            return None

    def _read_semantic_evidence(
        self, gaps: _GroundingGapCollector
    ) -> AuthoritativeSemanticEvidence | None:
        """Read one fixed adapter artifact without allowing MI to select its source."""
        if self._semantic_evidence_path is None:
            return None
        try:
            raw = self._semantic_evidence_path.read_bytes()
            if len(raw) > MAX_SEMANTIC_EVIDENCE_BYTES:
                raise GroundingReadError("semantic evidence exceeds local limit")
            document = json.loads(raw.decode("utf-8"))
            return AuthoritativeSemanticEvidence.from_json(document)
        except (
            OSError,
            UnicodeDecodeError,
            json.JSONDecodeError,
            GroundingReadError,
            SemanticEvidenceError,
        ) as error:
            gaps.add("semantic_evidence_unavailable", "authoritative-semantic-evidence", str(error))
            return None

    def _read_planning_world_evidence(
        self, gaps: _GroundingGapCollector
    ) -> AuthoritativePlanningWorldEvidence | None:
        """Read one fixed pre-reset world artifact and preserve malformed-source gaps."""
        if self._planning_world_evidence_path is None:
            return None
        try:
            raw = self._planning_world_evidence_path.read_bytes()
            if len(raw) > MAX_SEMANTIC_EVIDENCE_BYTES:
                raise GroundingReadError("planning world evidence exceeds local limit")
            document = json.loads(raw.decode("utf-8"))
            return AuthoritativePlanningWorldEvidence.from_json(document)
        except (
            OSError,
            UnicodeDecodeError,
            json.JSONDecodeError,
            GroundingReadError,
            PlanningWorldEvidenceError,
        ) as error:
            gaps.add(
                "planning_world_evidence_unavailable",
                "authoritative-planning-world-evidence",
                str(error),
            )
            if self._planning_world_evidence_required:
                raise GroundingReadError(
                    "required planning world evidence is unavailable or invalid"
                ) from error
            return None

    def _read_state(
        self, gaps: _GroundingGapCollector, metrics: GroundingCaptureMetrics
    ) -> tuple[tuple[StateGroundingEvidence, ...], tuple[JSONValue, int] | None]:
        """Read only World records and preserve the Controller's freshness assessment."""
        path = "/v1/state/records?" + urllib.parse.urlencode({"object_class": "world"})
        started_ns = time.monotonic_ns()
        try:
            response = self._get_json(f"{self._controller_endpoint}{path}", metrics)
            if response.get("schema") != "roboguide.state-query/v0.1":
                raise GroundingReadError("unsupported State query schema")
            records = _array(response, "records")
        except (GroundingReadError, GroundingContextError, KeyError) as error:
            gaps.add("state_unavailable", "controller-state", str(error))
            return (), None
        evidence: list[StateGroundingEvidence] = []
        for index, raw in enumerate(records):
            try:
                item = _state_evidence(
                    raw,
                    self._admitted_world_payload_schemas,
                    controller_observed_at_ms=response.get("observed_at_ms"),
                    local_read_elapsed_ms=math.ceil((time.monotonic_ns() - started_ns) / 1_000_000),
                )
            except (GroundingContextError, KeyError) as error:
                gaps.add(
                    "state_record_rejected",
                    "controller-state",
                    f"record {index}: {error}",
                )
                continue
            if item is not None:
                evidence.append(item)
        evidence.sort(key=lambda item: item.evidence_id)
        if len(evidence) > self._max_state_evidence:
            evidence = evidence[: self._max_state_evidence]
            gaps.add(
                "state_results_truncated",
                "controller-state",
                f"retained at most {self._max_state_evidence} World State records",
            )
        return tuple(evidence), (response.get("observed_at_ms"), started_ns)

    def _read_memory_content(
        self,
        item: MemoryGroundingEvidence,
        gaps: _GroundingGapCollector,
        metrics: GroundingCaptureMetrics,
        timeout_seconds: float,
    ) -> MemoryGroundingEvidence:
        """Read admitted JSON content bytes, verify SHA-256, and retain metadata on failure."""
        if item.payload_schema not in self._admitted_memory_content_schemas:
            return item
        try:
            artifact = item.artifact
            is_origin = item.payload_schema == ORIGIN_SCHEMA
            max_bytes = MAX_ORIGIN_BYTES if is_origin else MAX_EMBODIED_MEMORY_BYTES
            if (
                item.visibility != "exchangeable"
                or item.media_type != "application/json"
                or artifact is None
                or self._content_transport is None
                or (
                    is_origin
                    and (item.kind != "experience" or item.provider_id != "reported-origins")
                )
            ):
                raise GroundingReadError("Memory manifest is not qualified for content reading")
            digest, size = artifact.get("content_digest"), artifact.get("byte_size")
            if (
                not isinstance(digest, str)
                or len(digest) != 71
                or not digest.startswith("sha256:")
                or any(char not in "0123456789abcdef" for char in digest[7:])
                or type(size) is not int
                or not 0 < size <= max_bytes
            ):
                raise GroundingReadError("Memory Artifact identity or byte bound is invalid")
            start = time.perf_counter_ns()
            metrics.body_requests += 1
            try:
                raw = self._content_transport.get_bytes(
                    self._artifact_endpoint + "/v1/artifacts/" + digest[7:], timeout_seconds
                )
                metrics.body_bytes += len(raw)
            finally:
                metrics.body_latency_ms += (time.perf_counter_ns() - start) / 1e6
            if len(raw) != size or "sha256:" + hashlib.sha256(raw).hexdigest() != digest:
                raise GroundingReadError("Memory Artifact bytes differ from manifest")
            decoded: object = json.loads(raw.decode("utf-8"))
            content = _object(decoded, "Memory content")
            if is_origin:
                if raw != canonical_origin(content):
                    raise GroundingReadError("origin bytes are not canonical")
                target_status = MemoryContentStatus.VERIFIED_ORIGIN
            else:
                validate_embodied_memory_content(
                    item.payload_schema,
                    item.kind,
                    content,
                    memory_id=item.memory_id,
                )
                if raw != canonical_embodied_bytes(content) and raw != canonical_embodied_bytes(
                    content, ensure_ascii=False
                ):
                    raise GroundingReadError("embodied Memory bytes are not canonical")
                target_status = MemoryContentStatus.VERIFIED_CONTENT
            updated = item.to_json()
            updated.pop("evidence_id")
            updated.update(content=content, content_status=target_status.value)
            verified = replace(
                item,
                content=content,
                content_status=target_status,
                evidence_id=evidence_id("memory", updated),
            )
            return verified
        except (
            GroundingReadError,
            GroundingContextError,
            EmbodiedEvidenceError,
            UnicodeDecodeError,
            ValueError,
            OverflowError,
        ) as error:
            gaps.add("memory_content_rejected", item.evidence_id, str(error))
            return item

    def _memory_catalog(
        self, gaps: _GroundingGapCollector, metrics: GroundingCaptureMetrics
    ) -> tuple[list[MemoryGroundingEvidence], bool]:
        """Apply visibility and provider admission before any lookup or body request."""
        url = f"{self._artifact_endpoint}/v1/memories"
        if self._memory_query_limit is not None:
            url += "?" + urllib.parse.urlencode({"limit": self._memory_query_limit})
        try:
            response = self._get_json(url, metrics)
            if response.get("schema") != "roboguide.memory-catalog/v0.1":
                raise GroundingReadError("unsupported Memory catalog schema")
            manifests = _array(response, "memories")
        except (GroundingReadError, GroundingContextError, KeyError) as error:
            gaps.add("memory_unavailable", "memory-catalog", str(error))
            return [], True
        evidence: list[MemoryGroundingEvidence] = []
        for index, raw in enumerate(manifests):
            try:
                manifest = _object(raw, "Memory candidate")
                selector = _object(manifest.get("selector"), "selector")
                scope = _object(manifest.get("scope"), "scope")
                reason = None
                if scope.get("kind") != "global":
                    reason = "scope_not_global"
                elif manifest.get("visibility") != "exchangeable" and (
                    manifest.get("visibility") != "discoverable"
                    or self._admitted_memory_providers is not None
                    or _text(manifest, "payload_schema") in self._admitted_memory_content_schemas
                ):
                    reason = "visibility_not_exchangeable"
                elif (
                    self._admitted_memory_providers is not None
                    and _text(manifest, "provider_id") not in self._admitted_memory_providers
                ):
                    reason = "provider_not_admitted"
                if reason:
                    gaps.add(
                        "memory_candidate_excluded",
                        "memory-isolation",
                        f"{selector.get('memory_id')}@{selector.get('revision_id')}: {reason}",
                    )
                    metrics.excluded_candidates_count += 1
                    continue
                item = _memory_evidence(raw)
            except (GroundingContextError, KeyError) as error:
                gaps.add(
                    "memory_manifest_rejected",
                    "memory-catalog",
                    f"manifest {index}: {error}",
                )
                continue
            if item is not None:
                evidence.append(item)
        limited = (
            self._memory_query_limit is not None and len(manifests) >= self._memory_query_limit
        )
        return evidence, limited

    def refresh_failure_index(
        self, *, max_bodies: int = 32, cancelled: Callable[[], bool] | None = None
    ) -> GroundingCaptureMetrics:
        """Verify a bounded batch between requests. Never install planning evidence here."""
        if self._failure_index is None or type(max_bodies) is not int or not 1 <= max_bodies <= 64:
            raise GroundingReadError("enable failure indexing and request 1..64 bodies")
        metrics = GroundingCaptureMetrics()
        gaps = _GroundingGapCollector(self._max_gaps, prioritize_coverage=True)
        started = time.monotonic()
        if self._passage_scope is not None:
            topology = self._read_scene_topology(gaps)
            if topology is None or not any(
                route.from_region == self._passage_scope.origin
                and route.to_region == self._passage_scope.destination
                and len(route.via_passages) == 1
                for route in topology.routes
            ):
                raise GroundingReadError("configured crossing topology is unavailable")
        evidence, limited = self._memory_catalog(gaps, metrics)
        if limited or any(g.code == "memory_manifest_rejected" for g in gaps.finish()):
            raise GroundingReadError("cannot refresh from an incomplete Memory catalog")
        failures = [item for item in evidence if item.payload_schema == FAILURE_EPISODE_V2_SCHEMA]
        attempts = 0
        for item in failures:
            if cancelled is not None and cancelled():
                break
            if self._failure_index.lookup(item) is not None:
                metrics.index_hits += 1
                continue
            remaining = self._timeout_seconds - (time.monotonic() - started)
            if remaining <= 0 or attempts >= max_bodies:
                break
            attempts += 1
            verified = self._read_memory_content(item, gaps, metrics, remaining)
            if verified.content:
                self._failure_index.remember(item, IndexedFailure.from_verified(verified))
                metrics.indexed_candidates += 1
        metrics.pending_candidates = sum(
            self._failure_index.lookup(item) is None for item in failures
        )
        metrics.memory_retrieval_latency_ms = (time.monotonic() - started) * 1000
        return metrics

    def _failure_exclusion(
        self, facts: IndexedFailure, topology: SceneTopologyEvidence | None, passages: set[str]
    ) -> str | None:
        """Apply the current deployment and trip to verified facts on hits and misses."""
        if self._scene_topology_path is not None and topology is None:
            return "scene_unavailable"
        if topology is not None and facts.scene != topology.scene_id:
            return "scene_mismatch"
        if (
            self._expected_world_digest
            and facts.world
            and facts.world != self._expected_world_digest
        ):
            return "world_digest_mismatch"
        if self._passage_scope:
            return facts.task_exclusion(self._passage_scope, passages)
        return None

    def _read_memory(
        self,
        gaps: _GroundingGapCollector,
        metrics: GroundingCaptureMetrics,
        *,
        dialogue: tuple[DialogueTurn, ...],
        scene_topology: SceneTopologyEvidence | None,
        state: tuple[StateGroundingEvidence, ...],
        captured_at_ms: int,
    ) -> tuple[MemoryGroundingEvidence, ...]:
        """Rank authorized candidates and retain a verified representative per condition."""
        evidence, limited = self._memory_catalog(gaps, metrics)
        prioritize_embodied = bool(
            (self._admitted_memory_content_schemas & EMBODIED_MEMORY_CONTENT_SCHEMAS)
            or scene_topology is not None
        )
        if prioritize_embodied:
            dialogue_text = " ".join(turn.content.lower() for turn in dialogue)
            topo_tokens = (
                {tok.lower() for tok in scene_topology.known_identifiers()}
                if scene_topology is not None
                else set()
            )
            evidence.sort(
                key=lambda item: _memory_relevance_sort_key(
                    item,
                    admitted_schemas=self._admitted_memory_content_schemas,
                    dialogue_text=dialogue_text,
                    topology_tokens=topo_tokens,
                )
            )
        else:
            evidence.sort(key=lambda item: item.evidence_id)
        scope = self._passage_scope
        passages = (
            {
                pid
                for route in scene_topology.routes
                if route.from_region == scope.origin and route.to_region == scope.destination
                for pid in route.via_passages
            }
            if scope and scene_topology
            else set()
        )
        # Never merge a cited receipt with any sibling, even if its observation expires
        # during the subsequent Artifact requests.
        cited = {
            citation
            for record in state
            if record.payload_schema == PASSAGE_STATE_SCHEMA
            and isinstance(record.value, dict)
            and isinstance((citation := record.value.get("artifact_digest")), str)
        }
        scoped = FAILURE_EPISODE_V2_SCHEMA in self._admitted_memory_content_schemas
        extra = min(32, self._max_memory_evidence) if scoped else 0
        deadline = time.monotonic() + self._timeout_seconds
        retained: list[MemoryGroundingEvidence] = []
        deferred: list[MemoryGroundingEvidence] = []
        groups: dict[tuple[str, IndexedFailure, str], tuple[str, list[str]]] = {}
        examined = 0
        remaining: list[MemoryGroundingEvidence] = []

        def read_candidate(item: MemoryGroundingEvidence) -> MemoryGroundingEvidence | None:
            """Charge only examined candidates, whether first seen or selected from the index."""
            nonlocal examined
            if len(retained) >= self._max_memory_evidence:
                return None
            timeout = self._timeout_seconds
            if examined >= self._max_memory_evidence:
                timeout = deadline - time.monotonic()
                if (
                    examined >= self._max_memory_evidence + extra
                    or timeout <= 0
                    or item.payload_schema not in self._admitted_memory_content_schemas
                ):
                    return None
            examined += 1
            return self._read_memory_content(item, gaps, metrics, timeout)

        for pos, item in enumerate(evidence):
            indexed = (
                self._failure_index if item.payload_schema == FAILURE_EPISODE_V2_SCHEMA else None
            )
            facts = indexed.lookup(item) if indexed else None
            if facts:
                metrics.index_hits += 1
            result = None
            if facts is None:
                result = read_candidate(item)
                if result is None:
                    remaining = evidence[pos:]
                    break
                if item.payload_schema == FAILURE_EPISODE_V2_SCHEMA and result.content:
                    facts = IndexedFailure.from_verified(result)
                    if indexed:
                        indexed.remember(item, facts)
                        metrics.indexed_candidates += 1
            phase = "active"
            group_key = None
            if facts:
                reason = self._failure_exclusion(facts, scene_topology, passages)
                if reason:
                    gaps.add(
                        "memory_candidate_excluded",
                        "memory-isolation",
                        f"{item.memory_id}@{item.revision_id}: {reason}",
                    )
                    metrics.excluded_candidates_count += 1
                    continue
                digest = str((item.artifact or {})["content_digest"])
                rule = self._failure_deadlines.get(digest)
                if rule:
                    phase = rule.phase(captured_at_ms)
                if indexed and facts.passage and digest not in cited:
                    group_key = (item.provider_id, facts, phase)
                    if group_key in groups:
                        groups[group_key][1].append(digest)
                        metrics.grouped_candidates += 1
                        continue
            if result is None:
                result = read_candidate(item)
                if result is None:
                    remaining = evidence[pos:]
                    break
            if scoped and result.content_status is MemoryContentStatus.METADATA_ONLY:
                deferred.append(result)
                continue
            if group_key:
                groups[group_key] = (
                    result.evidence_id,
                    [str((item.artifact or {})["content_digest"])],
                )
            if phase != "active":
                gaps.add(
                    "failure_" + phase,
                    result.evidence_id,
                    "local review policy requires confirmation",
                )
            retained.append(result)
        metrics.failure_groups = tuple(
            (ref, tuple(sorted(members))) for ref, members in groups.values() if len(members) > 1
        )
        for ref, members in metrics.failure_groups:
            checksum = hashlib.sha256(json.dumps(members).encode()).hexdigest()
            gaps.add("failure_episodes_grouped", ref, f"{len(members)} receipts sha256:{checksum}")
        available = self._max_memory_evidence - len(retained)
        retained.extend(deferred[:available])
        if remaining or len(deferred) > available:
            gaps.add(
                "memory_results_truncated",
                "memory-catalog",
                f"retained at most {self._max_memory_evidence} Global Memory manifests",
            )
        if self._admitted_failure_schemas and (
            any(row.payload_schema in self._admitted_failure_schemas for row in remaining)
            or limited
        ):
            gaps.add(
                "memory_coverage_incomplete",
                "memory-catalog",
                "failure coverage limited by the catalog or verification budget",
            )
        # Preserve relevance order here for the byte budget. Snapshot.create canonicalizes IDs.
        if not scoped:
            retained.sort(key=lambda item: item.evidence_id)
        return tuple(retained)

    def _get_json(self, url: str, metrics: GroundingCaptureMetrics | None = None) -> JSONObject:
        """Retry only transient acquisition failures before preserving one final source gap."""
        failure: GroundingAcquisitionError | None = None
        for _attempt in range(self._max_acquisition_attempts):
            start = time.perf_counter_ns()
            catalog = url.startswith(self._artifact_endpoint + "/v1/memories")
            if metrics is not None:
                if catalog:
                    metrics.catalog_requests += 1
                else:
                    metrics.state_requests += 1
            try:
                return self._transport.get_json(url, self._timeout_seconds)
            except GroundingAcquisitionError as error:
                failure = error
            finally:
                if metrics is not None and catalog:
                    metrics.catalog_latency_ms += (time.perf_counter_ns() - start) / 1e6
        if failure is None:  # pragma: no cover - constructor guarantees one or more attempts
            raise AssertionError("grounding acquisition attempts must be positive")
        raise GroundingAcquisitionError(
            f"acquisition failed after {self._max_acquisition_attempts} attempts: {failure}"
        ) from failure

    def _bounded_snapshot(
        self,
        *,
        request_id: str,
        dialogue_digest: str,
        captured_at_ms: int,
        state_evidence: tuple[StateGroundingEvidence, ...],
        memory_evidence: tuple[MemoryGroundingEvidence, ...],
        gaps: tuple[GroundingGap, ...],
        semantic_evidence: AuthoritativeSemanticEvidence | None,
        planning_world_evidence: AuthoritativePlanningWorldEvidence | None,
        entity_planning: EntityPlanningEvidence | None,
        scene_topology: SceneTopologyEvidence | None = None,
    ) -> GroundingContextSnapshot:
        """Drop deterministic stable tails until the complete snapshot fits its hard limit."""
        retained_state = list(state_evidence)
        retained_memory = list(memory_evidence)
        retained_gaps = list(gaps)
        removed_state = 0
        removed_memory = 0
        while True:
            current_gaps = _snapshot_gaps(
                tuple(retained_gaps),
                self._max_gaps,
                removed_state,
                removed_memory,
            )
            try:
                return GroundingContextSnapshot.create(
                    request_id=request_id,
                    dialogue_digest=dialogue_digest,
                    captured_at_ms=captured_at_ms,
                    state_evidence=tuple(retained_state),
                    memory_evidence=tuple(retained_memory),
                    gaps=current_gaps,
                    selection_policy_ref=self._selection_policy_ref,
                    entity_planning=entity_planning,
                    scene_topology=scene_topology,
                    semantic_evidence=semantic_evidence,
                    planning_world_evidence=planning_world_evidence,
                )
            except GroundingContextSizeError:
                if retained_memory:
                    retained_memory.pop()
                    removed_memory += 1
                elif retained_state:
                    retained_state.pop()
                    removed_state += 1
                elif retained_gaps:
                    retained_gaps.pop()
                else:
                    raise


class _GroundingGapCollector:
    """Bound retained diagnostics while counting evidence that was deliberately omitted."""

    def __init__(self, maximum: int, *, prioritize_coverage: bool) -> None:
        """Initialize one capture-local collector with a strictly positive result bound."""
        self._maximum = maximum
        self._prioritize_coverage = prioritize_coverage
        self._gaps: list[GroundingGap] = []
        self._omitted = 0
        self._annotations: list[GroundingGap] = []

    def add(self, code: str, source: str, detail: str) -> None:
        """Retain one bounded diagnostic or count it when the configured limit is full."""
        gap = GroundingGap(code, source, _bounded_gap_detail(detail))
        if code in {"failure_expired", "failure_needs_review", "failure_episodes_grouped"}:
            self._annotations.append(gap)
            return
        if self._prioritize_coverage and code in PASSAGE_COVERAGE_GAPS:
            self._gaps.insert(0, gap)
            if len(self._gaps) > self._maximum:
                self._gaps.pop()
                self._omitted += 1
            return
        if len(self._gaps) < self._maximum:
            self._gaps.append(gap)
        else:
            self._omitted += 1

    def finish(self) -> tuple[GroundingGap, ...]:
        """Return retained diagnostics and one explicit omission summary when required."""
        if self._annotations:
            # Never lose a review decision behind exclusions. If decision evidence
            # itself cannot fit, withhold route selection until it can be recaptured.
            required = [
                g for g in self._gaps if g.code in PASSAGE_COVERAGE_GAPS
            ] + self._annotations
            others = [g for g in self._gaps if g.code not in PASSAGE_COVERAGE_GAPS]
            if len(required) > self._maximum:
                incomplete = GroundingGap(
                    "memory_coverage_incomplete",
                    "memory-catalog",
                    "failure decision audit exceeds the configured diagnostic budget",
                )
                return (incomplete, *required[: self._maximum - 1])
            room = self._maximum - len(required)
            if not room:
                return tuple(required)
            self._omitted += max(0, len(others) - room)
            self._gaps = required + others[:room]
        if self._omitted == 0:
            return tuple(self._gaps)
        summary = GroundingGap(
            "grounding_diagnostics_truncated",
            "mission-grounding",
            f"omitted {self._omitted + 1} additional grounding diagnostics",
        )
        if self._maximum == 1:
            if self._prioritize_coverage and self._gaps[0].code in PASSAGE_COVERAGE_GAPS:
                return (self._gaps[0],)
            return (summary,)
        return (*self._gaps[: self._maximum - 1], summary)


def _snapshot_gaps(
    gaps: tuple[GroundingGap, ...],
    maximum: int,
    removed_state: int,
    removed_memory: int,
) -> tuple[GroundingGap, ...]:
    """Add one mandatory summary when evidence was removed to meet the byte budget."""
    if removed_state == 0 and removed_memory == 0:
        return gaps
    summary = GroundingGap(
        "grounding_snapshot_truncated",
        "mission-grounding",
        f"byte limit omitted {removed_state} State and {removed_memory} Memory evidence records",
    )
    if maximum == 1:
        return (summary,)
    ordered = sorted(gaps, key=lambda item: (item.source, item.code, item.detail))
    return (*ordered[: maximum - 1], summary)


def _bounded_gap_detail(detail: str) -> str:
    """Limit untrusted source diagnostics before they enter durable model-visible evidence."""
    maximum = 512
    return detail if len(detail) <= maximum else f"{detail[: maximum - 3]}..."


def _state_evidence(
    raw: JSONValue,
    admitted_world_payload_schemas: frozenset[str],
    *,
    controller_observed_at_ms: JSONValue = None,
    local_read_elapsed_ms: int | None = None,
) -> StateGroundingEvidence | None:
    """Sanitize one federated State record and exclude every deployment/control object."""
    item = _object(raw, "State record")
    _require_fields(item, _STATE_RECORD_FIELDS, "State record")
    object_ref = _object(item.get("object"), "State record.object")
    _require_fields(object_ref, {"class", "object_type", "object_id"}, "State record.object")
    if object_ref.get("class") != "world":
        return None
    semantic = _text(item, "semantic")
    if semantic not in {"reported", "observed", "derived", "belief"}:
        return None
    payload = _object(item.get("value"), "State record.value")
    _require_fields(payload, _STATE_VALUE_FIELDS, "State record.value")
    payload_schema = _text(payload, "payload_schema")
    if payload_schema not in admitted_world_payload_schemas:
        return None
    if payload_schema == PHYSICAL_REPORT_SCHEMA:
        _qualify_physical_report(
            object_ref,
            payload,
            controller_observed_at_ms=controller_observed_at_ms,
            local_read_elapsed_ms=local_read_elapsed_ms,
        )
    elif payload_schema == SCENE_TARGETS_SCHEMA:
        qualify_scene_targets(
            object_ref,
            payload,
            source=item.get("source"),
            channel_id=item.get("channel_id"),
            semantic=semantic,
            stale=item.get("stale"),
            controller_observed_at_ms=controller_observed_at_ms,
            local_read_elapsed_ms=local_read_elapsed_ms,
        )
    stale = item.get("stale")
    if not isinstance(stale, bool):
        raise GroundingContextError("World State record must carry a freshness assessment")
    if payload_schema == PASSAGE_STATE_SCHEMA:
        try:
            stale = qualify_passage_state_for_world(
                object_ref,
                payload,
                stale=stale,
                controller_observed_at_ms=controller_observed_at_ms,
                local_read_elapsed_ms=local_read_elapsed_ms,
            )
        except EmbodiedEvidenceError as error:
            raise GroundingContextError(str(error)) from error
    sanitized: JSONObject = {
        "object": {
            "class": "world",
            "object_type": _text(object_ref, "object_type"),
            "object_id": _text(object_ref, "object_id"),
        },
        "semantic": semantic,
        "source": _text(item, "source"),
        "channel_id": _text(item, "channel_id"),
        "payload_schema": payload_schema,
        "value": payload["value"],
        "source_observed_at_ms": _optional_integer(payload, "source_observed_at_ms"),
        "received_at_ms": _integer(payload, "received_at_ms"),
        "valid_for_ms": _integer(payload, "valid_for_ms"),
        "freshness": GroundingFreshness.STALE.value if stale else GroundingFreshness.FRESH.value,
        "confidence_millionths": _optional_integer(payload, "confidence_millionths"),
        "source_epoch": _optional_text(payload, "source_epoch"),
        "sequence": _integer(payload, "sequence"),
    }
    return StateGroundingEvidence.from_json(
        {"evidence_id": evidence_id("state", sanitized), **sanitized}
    )


def _physical_number(value: JSONValue) -> bool:
    """Recognize bounded finite physical scalars without treating booleans as measurements."""
    try:
        return type(value) in {int, float} and math.isfinite(cast(int | float, value))
    except OverflowError:
        return False


def _physical_state_before_freeze(
    evidence: tuple[StateGroundingEvidence, ...],
    read_clock: tuple[JSONValue, int] | None,
    gaps: _GroundingGapCollector,
) -> tuple[StateGroundingEvidence, ...]:
    """Recheck original budgets after Memory and optional evidence acquisition finish.

    Each capture retains its own clock pair, so concurrent captures cannot reuse another
    response's Controller time. Only inclusion changes; original evidence stays immutable.
    Later model deliberation still requires a fresh execution preflight.
    """
    retained: list[StateGroundingEvidence] = []
    for item in evidence:
        if item.payload_schema not in {
            PHYSICAL_REPORT_SCHEMA,
            SCENE_TARGETS_SCHEMA,
            PASSAGE_STATE_SCHEMA,
        }:
            retained.append(item)
            continue
        try:
            if read_clock is None:
                raise GroundingContextError("physical_profile_original_read_clock_missing")
            observed_at_ms, started_ns = read_clock
            if item.payload_schema == PASSAGE_STATE_SCHEMA:
                try:
                    now_stale = qualify_passage_state_for_world(
                        {
                            "class": "world",
                            "object_type": item.object_type,
                            "object_id": item.object_id,
                        },
                        {
                            "value": item.value,
                            "received_at_ms": item.received_at_ms,
                            "valid_for_ms": item.valid_for_ms,
                        },
                        stale=item.freshness is GroundingFreshness.STALE,
                        controller_observed_at_ms=observed_at_ms,
                        local_read_elapsed_ms=math.ceil(
                            (time.monotonic_ns() - started_ns) / 1_000_000
                        ),
                    )
                except EmbodiedEvidenceError as error:
                    raise GroundingContextError(str(error)) from error
                if now_stale and item.freshness is not GroundingFreshness.STALE:
                    expired = item.to_json()
                    expired.pop("evidence_id")
                    expired["freshness"] = GroundingFreshness.STALE.value
                    item = StateGroundingEvidence.from_json(
                        {"evidence_id": evidence_id("state", expired), **expired}
                    )
                retained.append(item)
                continue
            if item.payload_schema == SCENE_TARGETS_SCHEMA:
                qualify_scene_targets(
                    {
                        "class": "world",
                        "object_type": item.object_type,
                        "object_id": item.object_id,
                    },
                    {
                        "value": item.value,
                        "received_at_ms": item.received_at_ms,
                        "valid_for_ms": item.valid_for_ms,
                        "source_epoch": item.source_epoch,
                        "sequence": item.sequence,
                    },
                    source=item.source,
                    channel_id=item.channel_id,
                    semantic=item.semantic,
                    stale=item.freshness is GroundingFreshness.STALE,
                    controller_observed_at_ms=observed_at_ms,
                    local_read_elapsed_ms=math.ceil((time.monotonic_ns() - started_ns) / 1_000_000),
                )
                retained.append(item)
                continue
            _qualify_physical_report(
                {"object_id": item.object_id},
                {
                    "value": item.value,
                    "received_at_ms": item.received_at_ms,
                    "valid_for_ms": item.valid_for_ms,
                },
                controller_observed_at_ms=observed_at_ms,
                local_read_elapsed_ms=math.ceil((time.monotonic_ns() - started_ns) / 1_000_000),
            )
        except GroundingContextError as error:
            gaps.add(
                "state_record_rejected", "controller-state", f"before snapshot freeze: {error}"
            )
            continue
        retained.append(item)
    retained.sort(key=lambda item: item.evidence_id)
    return tuple(retained)


def _qualify_physical_report(
    object_ref: JSONObject,
    envelope: JSONObject,
    *,
    controller_observed_at_ms: JSONValue,
    local_read_elapsed_ms: int | None,
) -> None:
    """Reject expired nested reports without renewing, rewriting or comparing source clocks.

    Controller receipt/observation times share one clock; local monotonic elapsed time
    conservatively includes the complete GET and parsing already performed. Publisher
    timestamps are retained only as evidence, never subtracted from Controller clocks.
    This admits diagnostic reports only, not arrival, stopping or motion authority.
    """
    value = _object(envelope.get("value"), "physical report")
    if value.get("physical_entity_id") != object_ref.get("object_id"):
        raise GroundingContextError("physical_profile_entity_mismatch")
    received, valid_for = envelope.get("received_at_ms"), envelope.get("valid_for_ms")
    if (
        type(controller_observed_at_ms) is not int
        or type(received) is not int
        or received < 0
        or controller_observed_at_ms < received
        or type(local_read_elapsed_ms) is not int
        or local_read_elapsed_ms < 0
        or type(valid_for) is not int
        or valid_for <= 0
    ):
        raise GroundingContextError("physical_profile_controller_clock_unavailable_or_rollback")
    retained_ms = controller_observed_at_ms - received + local_read_elapsed_ms
    posture = _object(value.get("posture"), "physical report.posture")
    availability, reported = posture.get("availability"), posture.get("reported_posture")
    if availability == "reported_current":
        age, ttl = posture.get("aggregate_age_ms"), posture.get("source_stale_ms")
        remaining = posture.get("remaining_at_publisher_ms")
        if (
            not isinstance(reported, str)
            or reported not in {"standing", "down"}
            or not _physical_number(age)
            or cast(float, age) < 0
            or type(ttl) is not int
            or not 0 < ttl <= 60000
            or type(remaining) is not int
            or not 0 < remaining <= min(5000, ttl) - cast(float, age)
            or remaining <= retained_ms
            or retained_ms >= valid_for
        ):
            raise GroundingContextError("physical_profile_posture_expired_or_unqualified")
    elif availability not in ("unknown", "unavailable") or reported is not None:
        raise GroundingContextError("physical_profile_unknown_posture_cannot_be_current")
    battery = value.get("battery")
    if isinstance(battery, dict) and battery.get("availability") == "reported_current":
        percent, remaining = battery.get("percent"), battery.get("remaining_at_publisher_ms")
        source_age, source_ttl = posture.get("aggregate_age_ms"), posture.get("source_stale_ms")
        if (
            not _physical_number(percent)
            or not 0 <= cast(float, percent) <= 100
            or type(remaining) is not int
            or not retained_ms < remaining <= 5000
            or not _physical_number(source_age)
            or cast(float, source_age) < 0
            or type(source_ttl) is not int
            or not 0 < source_ttl <= 60000
            or remaining > min(5000, source_ttl) - cast(float, source_age)
            or retained_ms >= valid_for
        ):
            raise GroundingContextError("physical_profile_battery_expired_or_unqualified")
    mapping = _object(value.get("mapping"), "physical report.mapping")
    if mapping.get("localization_verified") is not False or any(
        mapping.get(key) is not None
        for key in ("pose_measurement_time", "localization_quality", "map_revision_id")
    ):
        raise GroundingContextError("physical_profile_pose_authority_not_provided")
    if mapping.get("response_availability") == "reported_current_response":
        age = mapping.get("response_age_ms")
        if (
            not _physical_number(age)
            or cast(float, age) < 0
            or cast(float, age) + retained_ms > 10000
            or retained_ms >= valid_for
        ):
            raise GroundingContextError("physical_profile_mapping_response_expired")
    elif (
        mapping.get("response_availability") not in (None, "unknown", "unavailable")
        or mapping.get("reported_pose") is not None
    ):
        raise GroundingContextError("physical_profile_mapping_response_unqualified")


def _memory_evidence(raw: JSONValue) -> MemoryGroundingEvidence | None:
    """Sanitize one manifest while excluding local/group scope and unsupported Memory kinds."""
    item = _object(raw, "Memory manifest")
    schema = _text(item, "schema")
    if schema == "roboguide.memory-manifest/v0.1":
        _require_fields(item, _MEMORY_MANIFEST_FIELDS, "Memory manifest")
    elif schema == "roboguide.memory-manifest-view/v0.1":
        _require_fields(item, _SPATIAL_MEMORY_VIEW_FIELDS, "Spatial Memory manifest view")
        if item["typed_extension"] != "map":
            raise GroundingContextError("unsupported typed Memory manifest extension")
        if _text(item, "status") not in {"Declared", "Published"}:
            raise GroundingContextError("unknown Spatial Memory revision status")
    else:
        raise GroundingContextError("unsupported Memory manifest schema")
    kind = _text(item, "kind")
    if schema == "roboguide.memory-manifest-view/v0.1" and kind != "spatial":
        raise GroundingContextError("typed map Memory view must declare spatial kind")
    scope_value = _object(item.get("scope"), "Memory manifest.scope")
    scope = _text(scope_value, "kind")
    if scope == "execution_group":
        _require_fields(
            scope_value,
            {"kind", "execution_group_id"},
            "Memory manifest.scope",
        )
        _text(scope_value, "execution_group_id")
    elif scope in {"local", "global"}:
        _require_fields(scope_value, {"kind"}, "Memory manifest.scope")
    else:
        raise GroundingContextError("Memory manifest has an unknown scope kind")
    if kind not in {"semantic", "experience", "spatial"} or scope != "global":
        return None
    selector = _object(item.get("selector"), "Memory manifest.selector")
    _require_fields(selector, {"memory_id", "revision_id"}, "Memory manifest.selector")
    owner = _object(item.get("owner"), "Memory manifest.owner")
    _validate_memory_owner(
        owner,
        local_system_id_optional=schema == "roboguide.memory-manifest-view/v0.1",
    )
    artifact_raw = item.get("artifact")
    artifact = None if artifact_raw is None else _object(artifact_raw, "Memory manifest.artifact")
    if artifact is not None:
        _require_fields(artifact, {"content_digest", "byte_size"}, "Memory manifest.artifact")
        _text(artifact, "content_digest")
        _nonnegative_integer(artifact, "byte_size")
    task_raw = item.get("source_task_ref")
    source_task = None if task_raw is None else _object(task_raw, "Memory manifest.source_task_ref")
    if source_task is not None:
        _require_fields(source_task, {"mission_id", "task_id"}, "Memory manifest.source_task_ref")
        _text(source_task, "mission_id")
        _text(source_task, "task_id")
    created_at = item.get("created_at")
    if isinstance(created_at, dict):
        created_at = created_at.get("millis")
    if isinstance(created_at, bool) or not isinstance(created_at, int):
        raise GroundingContextError("Memory manifest.created_at must be an integer timestamp")
    sanitized: JSONObject = {
        "selector": {
            "memory_id": _text(selector, "memory_id"),
            "revision_id": _text(selector, "revision_id"),
        },
        "kind": kind,
        "provider_id": _text(item, "provider_id"),
        "owner": owner,
        "scope": scope,
        "visibility": _text(item, "visibility"),
        "payload_schema": _text(item, "payload_schema"),
        "media_type": _text(item, "media_type"),
        "artifact": artifact,
        "source_mission_id": _optional_text(item, "source_mission_id"),
        "source_execution_id": _optional_text(item, "source_execution_id"),
        "source_task_ref": source_task,
        "created_at_ms": created_at,
        "content_status": "MetadataOnly",
    }
    return MemoryGroundingEvidence.from_json(
        {"evidence_id": evidence_id("memory", sanitized), **sanitized}
    )


def _endpoint(value: str, name: str) -> str:
    """Validate one fixed HTTP origin without path, credentials, query, or fragment."""
    parsed = urllib.parse.urlparse(value)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
    ):
        raise GroundingReadError(f"{name} grounding endpoint must be a fixed HTTP(S) origin")
    return value.rstrip("/")


def _object(value: object, path: str) -> JSONObject:
    """Return one string-keyed JSON object or reject malformed transport data."""
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise GroundingContextError(f"{path} must be an object")
    return cast(JSONObject, value)


def _array(value: JSONObject, field: str) -> list[JSONValue]:
    """Read one JSON array from a transport response."""
    item = value.get(field)
    if not isinstance(item, list):
        raise GroundingContextError(f"{field} must be an array")
    return item


def _text(value: Mapping[str, JSONValue], field: str) -> str:
    """Read one required nonblank text field."""
    item = value.get(field)
    if not isinstance(item, str) or not item.strip():
        raise GroundingContextError(f"{field} must be nonblank text")
    return item


def _optional_text(value: Mapping[str, JSONValue], field: str) -> str | None:
    """Read one optional nonblank text field."""
    item = value.get(field)
    if item is None:
        return None
    if not isinstance(item, str) or not item.strip():
        raise GroundingContextError(f"{field} must be nonblank text or null")
    return item


def _integer(value: Mapping[str, JSONValue], field: str) -> int:
    """Read one integer without accepting Boolean coercion."""
    item = value.get(field)
    if isinstance(item, bool) or not isinstance(item, int):
        raise GroundingContextError(f"{field} must be an integer")
    return item


def _optional_integer(value: Mapping[str, JSONValue], field: str) -> int | None:
    """Read one optional integer without accepting Boolean coercion."""
    item = value.get(field)
    if item is None:
        return None
    if isinstance(item, bool) or not isinstance(item, int):
        raise GroundingContextError(f"{field} must be an integer or null")
    return item


def _nonnegative_integer(value: Mapping[str, JSONValue], field: str) -> int:
    """Read one nonnegative integer without accepting Boolean coercion."""
    item = _integer(value, field)
    if item < 0:
        raise GroundingContextError(f"{field} must be nonnegative")
    return item


def _validate_memory_owner(owner: JSONObject, *, local_system_id_optional: bool) -> None:
    """Validate the exact existing generic or typed-map Memory ownership envelope."""
    owner_kind = _text(owner, "owner")
    if owner_kind == "robo_guide":
        _require_fields(owner, {"owner", "component"}, "Memory manifest.owner")
        _text(owner, "component")
        return
    if owner_kind == "node":
        _require_fields(
            owner,
            {"owner", "node_id", "local_system_id"},
            "Memory manifest.owner",
        )
        _text(owner, "node_id")
        if local_system_id_optional:
            _optional_text(owner, "local_system_id")
        else:
            _text(owner, "local_system_id")
        return
    raise GroundingContextError("Memory manifest has an unknown owner kind")


def _require_fields(value: Mapping[str, JSONValue], expected: set[str], path: str) -> None:
    """Reject missing or additional fields in one versioned grounding source object."""
    if set(value) != expected:
        raise GroundingContextError(f"{path} fields do not match its declared schema")


def _memory_relevance_sort_key(
    item: MemoryGroundingEvidence,
    *,
    admitted_schemas: frozenset[str],
    dialogue_text: str,
    topology_tokens: set[str],
) -> tuple[int, int, int, str]:
    """Prioritize admitted content schemas, entity/region matches, and newest creation times."""
    admitted_rank = 0 if item.payload_schema in admitted_schemas else 1
    mem_lower = item.memory_id.lower()
    hit = any(tok in mem_lower or mem_lower in dialogue_text for tok in topology_tokens) or (
        mem_lower in dialogue_text
    )
    hit_rank = 0 if hit else 1
    return (admitted_rank, hit_rank, -item.created_at_ms, item.evidence_id)
