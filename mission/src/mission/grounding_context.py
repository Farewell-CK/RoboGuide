"""Immutable, source-aware evidence supplied to Mission deliberation."""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from dataclasses import dataclass
from enum import StrEnum
from typing import cast

from mission.embodied_evidence import (
    EMBODIED_MEMORY_CONTENT_SCHEMAS,
    FAILURE_EPISODE_V2_SCHEMA,
    PASSAGE_STATE_SCHEMA,
    EmbodiedEvidenceError,
    SceneTopologyEvidence,
    canonical_embodied_bytes,
    validate_embodied_memory_content,
    validate_failure_episode_v2,
)
from mission.entity_planning import EntityPlanningEvidence
from mission.models import JSONObject, JSONValue
from mission.origin_evidence import ORIGIN_SCHEMA, validate_origin
from mission.planning_world_evidence import (
    AuthoritativePlanningWorldEvidence,
    PlanningWorldEvidenceError,
)
from mission.semantic_evidence import AuthoritativeSemanticEvidence, SemanticEvidenceError

GROUNDING_CONTEXT_SCHEMA = "roboguide.grounding-context/v0.2"
GROUNDING_CONTEXT_PLANNING_WORLD_SCHEMA = "roboguide.grounding-context/v0.3"
GROUNDING_CONTEXT_CONTENT_SCHEMA = "roboguide.grounding-context/v0.4"
ENTITY_GROUNDING_SCHEMA = "roboguide.grounding-context/v0.5"
EMBODIED_GROUNDING_SCHEMA = "roboguide.grounding-context/v0.6"
SCOPED_GROUNDING_SCHEMA = "roboguide.grounding-context/v0.7"
EMBODIED_GENERATIONS = {EMBODIED_GROUNDING_SCHEMA, SCOPED_GROUNDING_SCHEMA}
LEGACY_GROUNDING_CONTEXT_SCHEMA = "roboguide.grounding-context/v0.1"
GROUNDING_SELECTION_POLICY = "roboguide.mission-grounding/admitted-world-and-global-memory/v0.2"
PHYSICAL_ENTITY_REFERENCE_SCHEMA = "roboguide.world.physical-entity-reference/v0.1"
MAX_GROUNDING_CONTEXT_BYTES = 512 * 1024
EMPTY_GROUNDING_SELECTION_POLICY_REF = (
    f"{GROUNDING_SELECTION_POLICY}#world-payload-schemas="
    "sha256:4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945"
)
_DIGEST = re.compile(r"^sha256:[a-f0-9]{64}$")


class GroundingContextError(ValueError):
    """Report malformed or internally inconsistent Mission grounding evidence."""


class GroundingContextSizeError(GroundingContextError):
    """Report a snapshot whose canonical representation exceeds the local hard limit."""


class GroundingFreshness(StrEnum):
    """Preserve the Controller's receive-relative freshness assessment."""

    FRESH = "Fresh"
    STALE = "Stale"


class MemoryContentStatus(StrEnum):
    """Describe how much of one discovered Memory revision entered the snapshot."""

    METADATA_ONLY = "MetadataOnly"
    VERIFIED_ORIGIN = "VerifiedReportedOrigin"
    VERIFIED_CONTENT = "VerifiedMemoryContent"


@dataclass(frozen=True, slots=True)
class StateGroundingEvidence:
    """Retain one World State record without merging or changing its attribution."""

    evidence_id: str
    object_type: str
    object_id: str
    semantic: str
    source: str
    channel_id: str
    payload_schema: str
    value: JSONValue
    source_observed_at_ms: int | None
    received_at_ms: int
    valid_for_ms: int
    freshness: GroundingFreshness
    confidence_millionths: int | None
    source_epoch: str | None
    sequence: int

    def __post_init__(self) -> None:
        """Reject evidence that cannot preserve the existing State envelope semantics."""
        for field, value in (
            ("evidence_id", self.evidence_id),
            ("object_type", self.object_type),
            ("object_id", self.object_id),
            ("semantic", self.semantic),
            ("source", self.source),
            ("channel_id", self.channel_id),
            ("payload_schema", self.payload_schema),
        ):
            _require_text(value, field)
        if self.semantic not in {"reported", "observed", "derived", "belief"}:
            raise GroundingContextError("State grounding evidence has a forbidden semantic")
        if not isinstance(self.freshness, GroundingFreshness):
            raise GroundingContextError("State grounding freshness must be explicit")
        _require_nonnegative(self.received_at_ms, "received_at_ms")
        _require_positive(self.valid_for_ms, "valid_for_ms")
        _require_nonnegative(self.sequence, "sequence")
        if self.source_observed_at_ms is not None:
            _require_nonnegative(self.source_observed_at_ms, "source_observed_at_ms")
        if self.confidence_millionths is not None:
            if (
                isinstance(self.confidence_millionths, bool)
                or not isinstance(self.confidence_millionths, int)
                or not 0 <= self.confidence_millionths <= 1_000_000
            ):
                raise GroundingContextError("confidence_millionths must be between 0 and 1000000")
        if self.source_epoch is not None:
            _require_text(self.source_epoch, "source_epoch")
        object.__setattr__(self, "value", _clone_json(self.value, "state evidence value"))

    def __getattribute__(self, name: str) -> object:
        """Return defensive JSON copies so frozen evidence cannot be mutated through containers."""
        value = object.__getattribute__(self, name)
        if name == "value":
            return _clone_json(cast(JSONValue, value), "state evidence value")
        return value

    def to_json(self) -> JSONObject:
        """Serialize one exact attributed World State record for model input and persistence."""
        return {
            "evidence_id": self.evidence_id,
            "object": {
                "class": "world",
                "object_type": self.object_type,
                "object_id": self.object_id,
            },
            "semantic": self.semantic,
            "source": self.source,
            "channel_id": self.channel_id,
            "payload_schema": self.payload_schema,
            "value": _clone_json(self.value, "state evidence value"),
            "source_observed_at_ms": self.source_observed_at_ms,
            "received_at_ms": self.received_at_ms,
            "valid_for_ms": self.valid_for_ms,
            "freshness": self.freshness.value,
            "confidence_millionths": self.confidence_millionths,
            "source_epoch": self.source_epoch,
            "sequence": self.sequence,
        }

    @classmethod
    def from_json(cls, value: object) -> StateGroundingEvidence:
        """Restore one State item and reject deployment or Control records at the boundary."""
        item = _object(value, "state evidence")
        expected = {
            "evidence_id",
            "object",
            "semantic",
            "source",
            "channel_id",
            "payload_schema",
            "value",
            "source_observed_at_ms",
            "received_at_ms",
            "valid_for_ms",
            "freshness",
            "confidence_millionths",
            "source_epoch",
            "sequence",
        }
        _require_fields(item, expected, "state evidence")
        object_ref = _object(item["object"], "state evidence.object")
        _require_fields(object_ref, {"class", "object_type", "object_id"}, "state evidence.object")
        if object_ref["class"] != "world":
            raise GroundingContextError("grounding accepts only World State records")
        try:
            freshness = GroundingFreshness(_text(item, "freshness"))
        except ValueError as error:
            raise GroundingContextError("state evidence has unknown freshness") from error
        return cls(
            evidence_id=_text(item, "evidence_id"),
            object_type=_text(object_ref, "object_type"),
            object_id=_text(object_ref, "object_id"),
            semantic=_text(item, "semantic"),
            source=_text(item, "source"),
            channel_id=_text(item, "channel_id"),
            payload_schema=_text(item, "payload_schema"),
            value=item["value"],
            source_observed_at_ms=_optional_integer(item, "source_observed_at_ms"),
            received_at_ms=_integer(item, "received_at_ms"),
            valid_for_ms=_integer(item, "valid_for_ms"),
            freshness=freshness,
            confidence_millionths=_optional_integer(item, "confidence_millionths"),
            source_epoch=_optional_text(item, "source_epoch"),
            sequence=_integer(item, "sequence"),
        )


def fresh_passage_statuses(evidence: tuple[StateGroundingEvidence, ...]) -> dict[str, set[str]]:
    """Collect every currently supported status per passage across attributed World channels."""
    statuses: dict[str, set[str]] = {}
    for item in evidence:
        if (
            item.payload_schema == PASSAGE_STATE_SCHEMA
            and item.freshness is GroundingFreshness.FRESH
        ):
            value = item.value
            if isinstance(value, dict) and isinstance(value.get("status"), str):
                statuses.setdefault(item.object_id, set()).add(cast(str, value["status"]))
    return statuses


@dataclass(frozen=True, slots=True)
class MemoryGroundingEvidence:
    """Expose one admissible immutable Memory manifest without claiming content consumption."""

    evidence_id: str
    memory_id: str
    revision_id: str
    kind: str
    provider_id: str
    owner: JSONObject
    scope: str
    visibility: str
    payload_schema: str
    media_type: str
    artifact: JSONObject | None
    source_mission_id: str | None
    source_execution_id: str | None
    source_task_ref: JSONObject | None
    created_at_ms: int
    content_status: MemoryContentStatus = MemoryContentStatus.METADATA_ONLY
    content: JSONObject | None = None

    def __post_init__(self) -> None:
        """Enforce Global scope and exact provenance for explicitly verified origin content."""
        for field, value in (
            ("evidence_id", self.evidence_id),
            ("memory_id", self.memory_id),
            ("revision_id", self.revision_id),
            ("provider_id", self.provider_id),
            ("payload_schema", self.payload_schema),
            ("media_type", self.media_type),
        ):
            _require_text(value, field)
        if self.kind not in {"semantic", "experience", "spatial"}:
            raise GroundingContextError("Memory kind is outside the grounding allowlist")
        if self.scope != "global":
            raise GroundingContextError("Mission grounding accepts only Global Memory")
        if self.visibility not in {"discoverable", "exchangeable"}:
            raise GroundingContextError("Memory visibility is unsupported")
        if not isinstance(self.content_status, MemoryContentStatus):
            raise GroundingContextError("Memory grounding content status must be explicit")
        if self.content_status == MemoryContentStatus.METADATA_ONLY:
            if self.content is not None:
                raise GroundingContextError("metadata-only Memory cannot embed content")
        elif self.content_status == MemoryContentStatus.VERIFIED_ORIGIN:
            if (
                self.payload_schema != ORIGIN_SCHEMA
                or self.kind != "experience"
                or self.provider_id != "reported-origins"
                or self.media_type != "application/json"
                or self.visibility != "exchangeable"
                or self.content is None
            ):
                raise GroundingContextError("only qualified reported origins admit bytes")
            try:
                validate_origin(
                    self.content,
                    memory_id=self.memory_id,
                    owner=self.owner,
                    artifact=self.artifact,
                    source_mission_id=self.source_mission_id,
                    source_execution_id=self.source_execution_id,
                    source_task_ref=self.source_task_ref,
                )
            except (ValueError, OverflowError) as error:
                raise GroundingContextError(str(error)) from error
            object.__setattr__(self, "content", _clone_object(self.content, "origin content"))
        else:
            if (
                self.payload_schema not in EMBODIED_MEMORY_CONTENT_SCHEMAS
                or self.media_type != "application/json"
                or self.visibility != "exchangeable"
                or self.content is None
            ):
                raise GroundingContextError(
                    "only admitted exchangeable JSON schemas qualify for VerifiedMemoryContent"
                )
            try:
                if self.payload_schema == FAILURE_EPISODE_V2_SCHEMA:
                    artifact = self.artifact or {}
                    if not any(
                        artifact.get("byte_size") == len(raw)
                        and artifact.get("content_digest")
                        == "sha256:" + hashlib.sha256(raw).hexdigest()
                        for raw in (
                            canonical_embodied_bytes(self.content),
                            canonical_embodied_bytes(self.content, ensure_ascii=False),
                        )
                    ):
                        raise GroundingContextError(
                            "conditional content differs from original Artifact"
                        )
                    task = self.source_task_ref or {}
                    task_id = task.get("task_id")
                    if (
                        not self.source_mission_id
                        or not self.source_execution_id
                        or task.get("mission_id") != self.source_mission_id
                        or not isinstance(task_id, str)
                    ):
                        raise GroundingContextError("missing original manifest provenance")
                    validate_failure_episode_v2(
                        self.content,
                        memory_id=self.memory_id,
                        manifest_mission_id=self.source_mission_id,
                        manifest_task_id=task_id,
                        manifest_execution_id=self.source_execution_id,
                    )
                validate_embodied_memory_content(
                    self.payload_schema,
                    self.kind,
                    self.content,
                    memory_id=self.memory_id,
                )
            except (EmbodiedEvidenceError, ValueError, OverflowError) as error:
                raise GroundingContextError(str(error)) from error
            object.__setattr__(self, "content", _clone_object(self.content, "memory content"))
        _require_nonnegative(self.created_at_ms, "created_at_ms")
        if self.source_mission_id is not None:
            _require_text(self.source_mission_id, "source_mission_id")
        if self.source_execution_id is not None:
            _require_text(self.source_execution_id, "source_execution_id")
        object.__setattr__(self, "owner", _clone_object(self.owner, "memory owner"))
        if self.artifact is not None:
            object.__setattr__(
                self, "artifact", _clone_object(self.artifact, "memory artifact reference")
            )
        if self.source_task_ref is not None:
            object.__setattr__(
                self,
                "source_task_ref",
                _clone_object(self.source_task_ref, "memory source TaskRef"),
            )

    def __getattribute__(self, name: str) -> object:
        """Return defensive copies of nested Memory metadata owned by this frozen value."""
        value = object.__getattribute__(self, name)
        if name in {"owner", "artifact", "source_task_ref", "content"} and value is not None:
            return _clone_object(cast(JSONObject, value), f"memory {name}")
        return value

    def to_json(self) -> JSONObject:
        """Serialize metadata with an explicit content status and optional verified origin."""
        return {
            "evidence_id": self.evidence_id,
            "selector": {"memory_id": self.memory_id, "revision_id": self.revision_id},
            "kind": self.kind,
            "provider_id": self.provider_id,
            "owner": _clone_object(self.owner, "memory owner"),
            "scope": self.scope,
            "visibility": self.visibility,
            "payload_schema": self.payload_schema,
            "media_type": self.media_type,
            "artifact": (
                None
                if self.artifact is None
                else _clone_object(self.artifact, "memory artifact reference")
            ),
            "source_mission_id": self.source_mission_id,
            "source_execution_id": self.source_execution_id,
            "source_task_ref": (
                None
                if self.source_task_ref is None
                else _clone_object(self.source_task_ref, "memory source TaskRef")
            ),
            "created_at_ms": self.created_at_ms,
            "content_status": self.content_status.value,
            **({"content": self.content} if self.content is not None else {}),
        }

    @classmethod
    def from_json(cls, value: object) -> MemoryGroundingEvidence:
        """Restore metadata or revalidate the admitted historical-origin content decoder."""
        item = _object(value, "memory evidence")
        expected = {
            "evidence_id",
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
            "created_at_ms",
            "content_status",
        }
        if item.get("content_status") in {
            MemoryContentStatus.VERIFIED_ORIGIN.value,
            MemoryContentStatus.VERIFIED_CONTENT.value,
        }:
            expected.add("content")
        _require_fields(item, expected, "memory evidence")
        selector = _object(item["selector"], "memory evidence.selector")
        _require_fields(selector, {"memory_id", "revision_id"}, "memory evidence.selector")
        try:
            content_status = MemoryContentStatus(_text(item, "content_status"))
        except ValueError as error:
            raise GroundingContextError("memory evidence has unknown content status") from error
        artifact = item["artifact"]
        source_task_ref = item["source_task_ref"]
        return cls(
            evidence_id=_text(item, "evidence_id"),
            memory_id=_text(selector, "memory_id"),
            revision_id=_text(selector, "revision_id"),
            kind=_text(item, "kind"),
            provider_id=_text(item, "provider_id"),
            owner=_object(item["owner"], "memory evidence.owner"),
            scope=_text(item, "scope"),
            visibility=_text(item, "visibility"),
            payload_schema=_text(item, "payload_schema"),
            media_type=_text(item, "media_type"),
            artifact=None if artifact is None else _object(artifact, "memory evidence.artifact"),
            source_mission_id=_optional_text(item, "source_mission_id"),
            source_execution_id=_optional_text(item, "source_execution_id"),
            source_task_ref=(
                None
                if source_task_ref is None
                else _object(source_task_ref, "memory evidence.source_task_ref")
            ),
            created_at_ms=_integer(item, "created_at_ms"),
            content_status=content_status,
            content=_object(item["content"], "origin content") if "content" in item else None,
        )


@dataclass(frozen=True, slots=True)
class GroundingGap:
    """Record unavailable or deliberately unsupported context without inventing facts."""

    code: str
    source: str
    detail: str

    def __post_init__(self) -> None:
        """Reject empty diagnostics before they enter durable deliberation evidence."""
        _require_text(self.code, "gap.code")
        _require_text(self.source, "gap.source")
        _require_text(self.detail, "gap.detail")

    def to_json(self) -> JSONObject:
        """Serialize one fail-soft context acquisition result."""
        return {"code": self.code, "source": self.source, "detail": self.detail}

    @classmethod
    def from_json(cls, value: object) -> GroundingGap:
        """Restore one exact acquisition diagnostic."""
        item = _object(value, "grounding gap")
        _require_fields(item, {"code", "source", "detail"}, "grounding gap")
        return cls(_text(item, "code"), _text(item, "source"), _text(item, "detail"))


@dataclass(frozen=True, slots=True)
class GroundingContextSnapshot:
    """Freeze the bounded evidence shared by one complete Mission deliberation cycle."""

    context_digest: str
    request_id: str
    dialogue_digest: str
    captured_at_ms: int
    selection_policy_ref: str
    state_evidence: tuple[StateGroundingEvidence, ...]
    memory_evidence: tuple[MemoryGroundingEvidence, ...]
    gaps: tuple[GroundingGap, ...]
    semantic_evidence: AuthoritativeSemanticEvidence | None = None
    planning_world_evidence: AuthoritativePlanningWorldEvidence | None = None
    schema_version: str = GROUNDING_CONTEXT_SCHEMA
    entity_planning: EntityPlanningEvidence | None = None
    scene_topology: SceneTopologyEvidence | None = None

    @classmethod
    def create(
        cls,
        request_id: str,
        dialogue_digest: str,
        captured_at_ms: int,
        state_evidence: tuple[StateGroundingEvidence, ...] = (),
        memory_evidence: tuple[MemoryGroundingEvidence, ...] = (),
        gaps: tuple[GroundingGap, ...] = (),
        selection_policy_ref: str = EMPTY_GROUNDING_SELECTION_POLICY_REF,
        semantic_evidence: AuthoritativeSemanticEvidence | None = None,
        planning_world_evidence: AuthoritativePlanningWorldEvidence | None = None,
        entity_planning: EntityPlanningEvidence | None = None,
        scene_topology: SceneTopologyEvidence | None = None,
    ) -> GroundingContextSnapshot:
        """Create a deterministic snapshot and bind its digest to all included evidence."""
        state_evidence = tuple(sorted(state_evidence, key=lambda item: item.evidence_id))
        memory_evidence = tuple(sorted(memory_evidence, key=lambda item: item.evidence_id))
        gaps = tuple(sorted(gaps, key=lambda item: (item.source, item.code, item.detail)))
        has_embodied_v06 = scene_topology is not None or any(
            item.content_status == MemoryContentStatus.VERIFIED_CONTENT for item in memory_evidence
        )
        schema_version = (
            SCOPED_GROUNDING_SCHEMA
            if any(
                item.payload_schema == FAILURE_EPISODE_V2_SCHEMA and item.content is not None
                for item in memory_evidence
            )
            else EMBODIED_GROUNDING_SCHEMA
            if has_embodied_v06
            else ENTITY_GROUNDING_SCHEMA
            if entity_planning is not None
            else GROUNDING_CONTEXT_CONTENT_SCHEMA
            if any(item.content is not None for item in memory_evidence)
            else GROUNDING_CONTEXT_PLANNING_WORLD_SCHEMA
            if planning_world_evidence is not None
            else GROUNDING_CONTEXT_SCHEMA
        )
        payload = _snapshot_payload(
            request_id,
            dialogue_digest,
            captured_at_ms,
            selection_policy_ref,
            state_evidence,
            memory_evidence,
            gaps,
            semantic_evidence,
            planning_world_evidence,
            schema_version,
            entity_planning,
            scene_topology,
        )
        return cls(
            context_digest=_digest(payload),
            request_id=request_id,
            dialogue_digest=dialogue_digest,
            captured_at_ms=captured_at_ms,
            selection_policy_ref=selection_policy_ref,
            state_evidence=state_evidence,
            memory_evidence=memory_evidence,
            gaps=gaps,
            semantic_evidence=semantic_evidence,
            planning_world_evidence=planning_world_evidence,
            entity_planning=entity_planning,
            scene_topology=scene_topology,
            schema_version=schema_version,
        )

    def __post_init__(self) -> None:
        """Reject duplicate evidence, malformed identities, and mismatched snapshot digests."""
        for field, value in (
            ("context_digest", self.context_digest),
            ("request_id", self.request_id),
            ("dialogue_digest", self.dialogue_digest),
            ("selection_policy_ref", self.selection_policy_ref),
        ):
            _require_text(value, field)
        if (
            _DIGEST.fullmatch(self.context_digest) is None
            or _DIGEST.fullmatch(self.dialogue_digest) is None
        ):
            raise GroundingContextError("grounding digests must be canonical SHA-256 identities")
        _require_nonnegative(self.captured_at_ms, "captured_at_ms")
        ids = [item.evidence_id for item in self.state_evidence]
        ids.extend(item.evidence_id for item in self.memory_evidence)
        if len(ids) != len(set(ids)):
            raise GroundingContextError("grounding evidence identities must be unique")
        if self.state_evidence != tuple(
            sorted(self.state_evidence, key=lambda item: item.evidence_id)
        ):
            raise GroundingContextError("State grounding evidence must use canonical order")
        if self.memory_evidence != tuple(
            sorted(self.memory_evidence, key=lambda item: item.evidence_id)
        ):
            raise GroundingContextError("Memory grounding evidence must use canonical order")
        if self.gaps != tuple(
            sorted(self.gaps, key=lambda item: (item.source, item.code, item.detail))
        ):
            raise GroundingContextError("grounding gaps must use canonical order")
        if self.schema_version not in {
            LEGACY_GROUNDING_CONTEXT_SCHEMA,
            GROUNDING_CONTEXT_SCHEMA,
            GROUNDING_CONTEXT_PLANNING_WORLD_SCHEMA,
            GROUNDING_CONTEXT_CONTENT_SCHEMA,
            ENTITY_GROUNDING_SCHEMA,
            EMBODIED_GROUNDING_SCHEMA,
            SCOPED_GROUNDING_SCHEMA,
        }:
            raise GroundingContextError("unsupported grounding context schema")
        if self.schema_version == LEGACY_GROUNDING_CONTEXT_SCHEMA and (
            self.semantic_evidence is not None or self.planning_world_evidence is not None
        ):
            raise GroundingContextError("legacy grounding context cannot carry semantic evidence")
        if (
            self.schema_version
            not in {
                GROUNDING_CONTEXT_PLANNING_WORLD_SCHEMA,
                GROUNDING_CONTEXT_CONTENT_SCHEMA,
                ENTITY_GROUNDING_SCHEMA,
                EMBODIED_GROUNDING_SCHEMA,
                SCOPED_GROUNDING_SCHEMA,
            }
            and self.planning_world_evidence is not None
        ):
            raise GroundingContextError("planning world evidence requires grounding context v0.3")
        if (
            self.schema_version == GROUNDING_CONTEXT_PLANNING_WORLD_SCHEMA
            and self.planning_world_evidence is None
        ):
            raise GroundingContextError("grounding context v0.3 requires planning world evidence")
        if self.schema_version == ENTITY_GROUNDING_SCHEMA and self.entity_planning is None:
            raise GroundingContextError("entity planning evidence requires grounding context v0.5")
        if self.entity_planning is not None and self.schema_version not in {
            ENTITY_GROUNDING_SCHEMA,
            EMBODIED_GROUNDING_SCHEMA,
            SCOPED_GROUNDING_SCHEMA,
        }:
            raise GroundingContextError("entity planning evidence requires grounding context v0.5")
        if any(
            item.payload_schema == FAILURE_EPISODE_V2_SCHEMA and item.content is not None
            for item in self.memory_evidence
        ) != (self.schema_version == SCOPED_GROUNDING_SCHEMA):
            raise GroundingContextError("conditional content requires grounding v0.7")
        if self.scene_topology is not None and self.schema_version not in EMBODIED_GENERATIONS:
            raise GroundingContextError("scene topology evidence requires grounding context v0.6")
        if (
            any(
                item.content_status == MemoryContentStatus.VERIFIED_CONTENT
                for item in self.memory_evidence
            )
            and self.schema_version not in EMBODIED_GENERATIONS
        ):
            raise GroundingContextError("VerifiedMemoryContent requires grounding context v0.6")
        if self.schema_version not in {
            GROUNDING_CONTEXT_CONTENT_SCHEMA,
            ENTITY_GROUNDING_SCHEMA,
            EMBODIED_GROUNDING_SCHEMA,
            SCOPED_GROUNDING_SCHEMA,
        } and any(item.content is not None for item in self.memory_evidence):
            raise GroundingContextError("Memory content requires grounding context v0.4")
        if self.semantic_evidence is not None and self.planning_world_evidence is not None:
            _require_matching_world_identity(
                self.semantic_evidence,
                self.planning_world_evidence,
            )
        expected = _digest(
            _snapshot_payload(
                self.request_id,
                self.dialogue_digest,
                self.captured_at_ms,
                self.selection_policy_ref,
                self.state_evidence,
                self.memory_evidence,
                self.gaps,
                self.semantic_evidence,
                self.planning_world_evidence,
                self.schema_version,
                self.entity_planning,
                self.scene_topology,
            )
        )
        if self.context_digest != expected:
            raise GroundingContextError("grounding context digest does not match its evidence")
        if len(_canonical_json_bytes(self.to_json())) > MAX_GROUNDING_CONTEXT_BYTES:
            raise GroundingContextSizeError("grounding context exceeds the local byte limit")

    def to_json(self) -> JSONObject:
        """Serialize the immutable snapshot for provider input and request persistence."""
        return {
            "schema_version": self.schema_version,
            "context_digest": self.context_digest,
            **_snapshot_payload(
                self.request_id,
                self.dialogue_digest,
                self.captured_at_ms,
                self.selection_policy_ref,
                self.state_evidence,
                self.memory_evidence,
                self.gaps,
                self.semantic_evidence,
                self.planning_world_evidence,
                self.schema_version,
                self.entity_planning,
                self.scene_topology,
            ),
        }

    @classmethod
    def from_json(cls, value: object) -> GroundingContextSnapshot:
        """Restore and revalidate one complete snapshot without refreshing its evidence."""
        item = _object(value, "grounding context")
        schema_version = _text(item, "schema_version")
        if schema_version == LEGACY_GROUNDING_CONTEXT_SCHEMA:
            expected = {
                "schema_version",
                "context_digest",
                "request_id",
                "dialogue_digest",
                "captured_at_ms",
                "selection_policy_ref",
                "state_evidence",
                "memory_evidence",
                "gaps",
            }
        elif schema_version == GROUNDING_CONTEXT_SCHEMA:
            expected = {
                "schema_version",
                "context_digest",
                "request_id",
                "dialogue_digest",
                "captured_at_ms",
                "selection_policy_ref",
                "state_evidence",
                "memory_evidence",
                "gaps",
                "semantic_evidence",
            }
        elif schema_version in {
            GROUNDING_CONTEXT_PLANNING_WORLD_SCHEMA,
            GROUNDING_CONTEXT_CONTENT_SCHEMA,
            ENTITY_GROUNDING_SCHEMA,
            EMBODIED_GROUNDING_SCHEMA,
            SCOPED_GROUNDING_SCHEMA,
        }:
            expected = {
                "schema_version",
                "context_digest",
                "request_id",
                "dialogue_digest",
                "captured_at_ms",
                "selection_policy_ref",
                "state_evidence",
                "memory_evidence",
                "gaps",
                "semantic_evidence",
                "planning_world_evidence",
            }
        else:
            raise GroundingContextError("unsupported grounding context schema")
        if schema_version == ENTITY_GROUNDING_SCHEMA:
            expected.add("entity_planning")
        elif schema_version in EMBODIED_GENERATIONS:
            expected.update({"entity_planning", "scene_topology"})
        _require_fields(item, expected, "grounding context")
        state = _array(item, "state_evidence")
        memory = _array(item, "memory_evidence")
        gaps = _array(item, "gaps")
        return cls(
            context_digest=_text(item, "context_digest"),
            request_id=_text(item, "request_id"),
            dialogue_digest=_text(item, "dialogue_digest"),
            captured_at_ms=_integer(item, "captured_at_ms"),
            selection_policy_ref=_text(item, "selection_policy_ref"),
            entity_planning=(
                EntityPlanningEvidence.from_json(item["entity_planning"])
                if schema_version in {ENTITY_GROUNDING_SCHEMA, *EMBODIED_GENERATIONS}
                and item["entity_planning"] is not None
                else None
            ),
            scene_topology=(
                _scene_topology_evidence(item["scene_topology"])
                if schema_version in EMBODIED_GENERATIONS and item["scene_topology"] is not None
                else None
            ),
            state_evidence=tuple(StateGroundingEvidence.from_json(value) for value in state),
            memory_evidence=tuple(MemoryGroundingEvidence.from_json(value) for value in memory),
            gaps=tuple(GroundingGap.from_json(value) for value in gaps),
            semantic_evidence=(
                _semantic_evidence(item["semantic_evidence"])
                if schema_version
                in {
                    GROUNDING_CONTEXT_SCHEMA,
                    GROUNDING_CONTEXT_PLANNING_WORLD_SCHEMA,
                    GROUNDING_CONTEXT_CONTENT_SCHEMA,
                    ENTITY_GROUNDING_SCHEMA,
                    EMBODIED_GROUNDING_SCHEMA,
                    SCOPED_GROUNDING_SCHEMA,
                }
                and item["semantic_evidence"] is not None
                else None
            ),
            planning_world_evidence=(
                _planning_world_evidence(item["planning_world_evidence"])
                if schema_version
                in {
                    GROUNDING_CONTEXT_PLANNING_WORLD_SCHEMA,
                    GROUNDING_CONTEXT_CONTENT_SCHEMA,
                    ENTITY_GROUNDING_SCHEMA,
                    EMBODIED_GROUNDING_SCHEMA,
                    SCOPED_GROUNDING_SCHEMA,
                }
                and item["planning_world_evidence"] is not None
                else None
            ),
            schema_version=schema_version,
        )


def admitted_physical_entity_ids(snapshot: GroundingContextSnapshot) -> frozenset[str]:
    """Return exact fresh physical entity references admitted into one immutable snapshot.

    Arbitrary World payloads and stale observations never grant deployment identity authority.
    The source/provenance envelope remains available in the snapshot for audit.
    """
    admitted: set[str] = set()
    for evidence in snapshot.state_evidence:
        if (
            evidence.payload_schema != PHYSICAL_ENTITY_REFERENCE_SCHEMA
            or evidence.freshness is not GroundingFreshness.FRESH
        ):
            continue
        value = evidence.value
        if not isinstance(value, dict) or set(value) != {"entity_id"}:
            continue
        entity_id = value["entity_id"]
        if isinstance(entity_id, str) and entity_id.strip():
            admitted.add(entity_id)
    return frozenset(admitted)


def dialogue_digest(dialogue: tuple[JSONObject, ...]) -> str:
    """Bind context selection to one exact normalized user-facing dialogue revision."""
    return _digest(list(dialogue))


def evidence_id(prefix: str, value: JSONValue) -> str:
    """Create a stable evidence identity from sanitized content rather than list position."""
    return f"{prefix}:{_digest(value).removeprefix('sha256:')}"


def grounding_selection_policy_ref(admitted_world_payload_schemas: frozenset[str]) -> str:
    """Bind one policy reference to the exact deployment-approved World schema set."""
    schema_digest = _digest(cast(JSONValue, sorted(admitted_world_payload_schemas)))
    return f"{GROUNDING_SELECTION_POLICY}#world-payload-schemas={schema_digest}"


def _snapshot_payload(
    request_id: str,
    dialogue_digest_value: str,
    captured_at_ms: int,
    selection_policy_ref: str,
    state_evidence: tuple[StateGroundingEvidence, ...],
    memory_evidence: tuple[MemoryGroundingEvidence, ...],
    gaps: tuple[GroundingGap, ...],
    semantic_evidence: AuthoritativeSemanticEvidence | None,
    planning_world_evidence: AuthoritativePlanningWorldEvidence | None,
    schema_version: str,
    entity_planning: EntityPlanningEvidence | None,
    scene_topology: SceneTopologyEvidence | None = None,
) -> JSONObject:
    """Return the canonical digest body without its self-referential identity."""
    payload: JSONObject = {
        "request_id": request_id,
        "dialogue_digest": dialogue_digest_value,
        "captured_at_ms": captured_at_ms,
        "selection_policy_ref": selection_policy_ref,
        "state_evidence": [item.to_json() for item in state_evidence],
        "memory_evidence": [item.to_json() for item in memory_evidence],
        "gaps": [item.to_json() for item in gaps],
    }
    if schema_version == GROUNDING_CONTEXT_SCHEMA:
        payload["semantic_evidence"] = (
            semantic_evidence.to_json() if semantic_evidence is not None else None
        )
    elif schema_version in {
        GROUNDING_CONTEXT_PLANNING_WORLD_SCHEMA,
        GROUNDING_CONTEXT_CONTENT_SCHEMA,
        ENTITY_GROUNDING_SCHEMA,
        EMBODIED_GROUNDING_SCHEMA,
        SCOPED_GROUNDING_SCHEMA,
    }:
        payload["semantic_evidence"] = (
            semantic_evidence.to_json() if semantic_evidence is not None else None
        )
        payload["planning_world_evidence"] = (
            planning_world_evidence.to_json() if planning_world_evidence is not None else None
        )
    if schema_version in EMBODIED_GENERATIONS:
        payload["entity_planning"] = (
            entity_planning.to_json() if entity_planning is not None else None
        )
        payload["scene_topology"] = scene_topology.to_json() if scene_topology is not None else None
    elif entity_planning is not None:
        payload["entity_planning"] = entity_planning.to_json()
    return payload


def _scene_topology_evidence(value: object) -> SceneTopologyEvidence:
    """Restore scene topology evidence and surface a grounding-domain error."""
    try:
        return SceneTopologyEvidence.from_json(value)
    except EmbodiedEvidenceError as error:
        raise GroundingContextError(str(error)) from error


def _semantic_evidence(value: object) -> AuthoritativeSemanticEvidence:
    """Restore semantic evidence and convert its adapter error into grounding failure."""
    try:
        return AuthoritativeSemanticEvidence.from_json(value)
    except SemanticEvidenceError as error:
        raise GroundingContextError(str(error)) from error


def _planning_world_evidence(value: object) -> AuthoritativePlanningWorldEvidence:
    """Restore planning-world evidence and expose a grounding-domain error."""
    try:
        return AuthoritativePlanningWorldEvidence.from_json(value)
    except PlanningWorldEvidenceError as error:
        raise GroundingContextError(str(error)) from error


def _require_matching_world_identity(
    semantic_evidence: AuthoritativeSemanticEvidence,
    planning_world_evidence: AuthoritativePlanningWorldEvidence,
) -> None:
    """Keep spatial facts bound to the exact objective and dataset snapshot."""
    if semantic_evidence.run_id != planning_world_evidence.run_id:
        raise GroundingContextError("planning world run identity does not match semantic evidence")
    semantic_scene = semantic_evidence.world_context.get("scene_id")
    if not isinstance(semantic_scene, str) or semantic_scene != planning_world_evidence.scene_id:
        raise GroundingContextError(
            "planning world scene identity does not match semantic evidence"
        )
    if semantic_evidence.episode_id != planning_world_evidence.episode_id:
        raise GroundingContextError(
            "planning world episode identity does not match semantic evidence"
        )
    if semantic_evidence.dataset_revision != planning_world_evidence.dataset_revision:
        raise GroundingContextError(
            "planning world dataset revision does not match semantic evidence"
        )
    if semantic_evidence.dataset_sha256 != planning_world_evidence.dataset_sha256:
        raise GroundingContextError(
            "planning world dataset digest does not match semantic evidence"
        )
    if planning_world_evidence.object_sources:
        catalog = semantic_evidence.world_context.get("entity_catalog")
        if not isinstance(catalog, list) or any(
            source.object_entity_id not in catalog or source.source_entity_id in catalog
            for source in planning_world_evidence.object_sources
        ):
            raise GroundingContextError(
                "planning object source is not bound to the semantic entity catalog"
            )
    if planning_world_evidence.goal_witnesses:
        goal = semantic_evidence.goal
        catalog = semantic_evidence.world_context.get("entity_catalog")
        if goal.kind != "logical" or goal.operator != "and" or goal.quantifier is not None:
            raise GroundingContextError(
                "planning goal witness requires a direct terminal conjunction"
            )
        expected_paths = tuple(
            sorted(f"/goal/operands/{index}" for index in range(len(goal.operands)))
        )
        for witness in planning_world_evidence.goal_witnesses:
            if (
                witness.predicate_paths != expected_paths
                or any(operand.kind != "predicate" for operand in goal.operands)
                or not isinstance(catalog, list)
                or witness.destination_entity_id not in catalog
                or not any(
                    witness.destination_entity_id in operand.arguments for operand in goal.operands
                )
            ):
                raise GroundingContextError(
                    "planning goal witness is not bound to the semantic goal"
                )


def _digest(value: JSONValue) -> str:
    """Hash one JSON value in stable key and separator order."""
    return f"sha256:{hashlib.sha256(_canonical_json_bytes(value)).hexdigest()}"


def _canonical_json_bytes(value: JSONValue) -> bytes:
    """Encode one finite JSON value with the ordering used for identity and size limits."""
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
    except (TypeError, ValueError) as error:
        raise GroundingContextError("grounding evidence must be canonical JSON") from error


def _clone_json(value: JSONValue, path: str) -> JSONValue:
    """Detach nested JSON containers so callers cannot mutate snapshot-owned evidence."""
    cloned = deepcopy(value)
    try:
        json.dumps(cloned, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise GroundingContextError(f"{path} must be finite JSON") from error
    return cloned


def _clone_object(value: JSONObject, path: str) -> JSONObject:
    """Detach and retain one string-keyed JSON object."""
    return _object(_clone_json(value, path), path)


def _object(value: object, path: str) -> JSONObject:
    """Return one string-keyed JSON object or reject the malformed value."""
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise GroundingContextError(f"{path} must be an object")
    return cast(JSONObject, value)


def _array(value: JSONObject, field: str) -> list[JSONValue]:
    """Return one JSON array from a strict object field."""
    item = value[field]
    if not isinstance(item, list):
        raise GroundingContextError(f"{field} must be an array")
    return item


def _text(value: JSONObject, field: str) -> str:
    """Read one nonblank string field."""
    item = value[field]
    if not isinstance(item, str) or not item.strip():
        raise GroundingContextError(f"{field} must be nonblank text")
    return item


def _optional_text(value: JSONObject, field: str) -> str | None:
    """Read one optional nonblank string field."""
    item = value[field]
    if item is None:
        return None
    if not isinstance(item, str) or not item.strip():
        raise GroundingContextError(f"{field} must be nonblank text or null")
    return item


def _integer(value: JSONObject, field: str) -> int:
    """Read one integer without Boolean coercion."""
    item = value[field]
    if isinstance(item, bool) or not isinstance(item, int):
        raise GroundingContextError(f"{field} must be an integer")
    return item


def _optional_integer(value: JSONObject, field: str) -> int | None:
    """Read one optional integer without Boolean coercion."""
    item = value[field]
    if item is None:
        return None
    if isinstance(item, bool) or not isinstance(item, int):
        raise GroundingContextError(f"{field} must be an integer or null")
    return item


def _require_text(value: str, field: str) -> None:
    """Reject blank text supplied to a dataclass constructor."""
    if not isinstance(value, str) or not value.strip():
        raise GroundingContextError(f"{field} must be nonblank text")


def _require_nonnegative(value: int, field: str) -> None:
    """Reject Boolean and negative integer values."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise GroundingContextError(f"{field} must be a nonnegative integer")


def _require_positive(value: int, field: str) -> None:
    """Reject Boolean and nonpositive integer values."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise GroundingContextError(f"{field} must be a positive integer")


def _require_fields(value: JSONObject, expected: set[str], path: str) -> None:
    """Reject missing or additional fields in a versioned grounding object."""
    if set(value) != expected:
        raise GroundingContextError(f"{path} fields do not match v0.1")
