"""Bounded lookup of routing facts derived from fully verified failure Artifacts."""

from __future__ import annotations

import json
import re
from collections import OrderedDict
from dataclasses import dataclass
from threading import Lock

from mission.grounding_context import MemoryContentStatus, MemoryGroundingEvidence
from mission.models import JSONObject
from mission.passage_planning import Applicability, PassageScope
from mission.security_context import authenticated_tenant


@dataclass(frozen=True, slots=True)
class FailureDeadline:
    """Operator review deadlines in the Mission clock domain for one immutable receipt."""

    digest: str
    review_at_ms: int
    expires_at_ms: int

    def __post_init__(self) -> None:
        """Reject unbound policies, boolean times and invalid review windows."""
        if (
            not re.fullmatch(r"sha256:[0-9a-f]{64}", self.digest)
            or type(self.review_at_ms) is not int
            or type(self.expires_at_ms) is not int
            or not 0 < self.review_at_ms <= self.expires_at_ms
        ):
            raise ValueError("invalid failure review policy")

    def phase(self, captured_at_ms: int) -> str:
        """Evaluate only the locally assigned deadlines, never a publisher timestamp."""
        if captured_at_ms >= self.expires_at_ms:
            return "expired"
        return "needs_review" if captured_at_ms >= self.review_at_ms else "active"


@dataclass(frozen=True, slots=True)
class IndexedFailure:
    """Keep routing fields only, with no summary, credentials or unverified body data."""

    scene: str
    world: str | None
    passage: str | None
    operation: str
    robot: str
    category: str
    region: str
    conditions: str
    stopped: bool | None

    @classmethod
    def from_verified(cls, item: MemoryGroundingEvidence) -> IndexedFailure:
        """Extract the minimal immutable profile after hash, schema and source checks."""
        doc = item.content
        if not doc or item.content_status is not MemoryContentStatus.VERIFIED_CONTENT:
            raise ValueError("failure indexing requires verified content")
        world, passage, stopped = (
            doc.get("world_digest"),
            doc.get("passage_id"),
            doc.get("physical_stop_verified"),
        )
        return cls(
            str(doc["scene_id"]),
            world if isinstance(world, str) else None,
            passage if isinstance(passage, str) else None,
            str(doc["operation_contract"]),
            str(doc["robot_kind"]),
            str(doc["failure_category"]),
            str(doc["region_id"]),
            json.dumps(doc.get("applicable_conditions", {}), sort_keys=True),
            stopped if isinstance(stopped, bool) else None,
        )

    def task_exclusion(self, scope: PassageScope, passages: set[str]) -> str | None:
        """Exclude proven mismatches while preserving uncertainty for the planner."""
        if self.passage is not None and self.passage not in passages:
            return "passage_mismatch"
        if self.operation != scope.task.operation_contract:
            return "operation_mismatch"
        if self.robot != scope.task.robot_kind:
            return "robot_kind_mismatch"
        fields: JSONObject = dict(
            operation_contract=self.operation,
            robot_kind=self.robot,
            applicable_conditions=json.loads(self.conditions),
        )
        if scope.task.matches(fields) == Applicability.MISMATCH:
            return "conditions_mismatch"
        return None


class VerifiedFailureIndex:
    """Process-local cache keyed by the complete canonical metadata evidence identity."""

    def __init__(self, capacity: int = 2048) -> None:
        """Bound memory use even when publishers rotate identities continuously."""
        if capacity <= 0:
            raise ValueError("index capacity must be positive")
        self._limit = capacity
        self._entries: OrderedDict[tuple[str | None, str], IndexedFailure] = OrderedDict()
        self._lock = Lock()

    def lookup(self, item: MemoryGroundingEvidence) -> IndexedFailure | None:
        """Use only the identity re-derived from this capture's authorized manifest."""
        with self._lock:
            return self._entries.get((authenticated_tenant(), item.evidence_id))

    def remember(self, item: MemoryGroundingEvidence, facts: IndexedFailure) -> None:
        """Insert verified routing facts without extending any evidence clock."""
        with self._lock:
            key = (authenticated_tenant(), item.evidence_id)
            self._entries[key] = facts
            self._entries.move_to_end(key)
            if len(self._entries) > self._limit:
                self._entries.popitem(last=False)
