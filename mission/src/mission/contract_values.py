"""Shared JSON vocabulary and validation primitives for Mission contracts."""

from __future__ import annotations

import re
from typing import Final

type JSONScalar = str | int | float | bool | None
type JSONValue = JSONScalar | list[JSONValue] | dict[str, JSONValue]
type JSONObject = dict[str, JSONValue]

MISSION_PLAN_BINDING_VERSION: Final = "roboguide.mission-plan/v0.8"
MISSION_PLAN_VERSION: Final = MISSION_PLAN_BINDING_VERSION
MISSION_PLAN_MEMORY_VERSION: Final = "roboguide.mission-plan/v0.9"
MISSION_PLAN_CAPACITY_VERSION: Final = "roboguide.mission-plan/v0.10"
MISSION_PLAN_SCOPED_MEMORY_VERSION: Final = "roboguide.mission-plan/v0.11"
MISSION_PLAN_OBSERVATION_VIEW_VERSION: Final = "roboguide.mission-plan/v0.12"
MISSION_PLAN_ACTOR_VERSION: Final = "roboguide.mission-plan/v0.7"
MISSION_PLAN_COMPAT_VERSION: Final = "roboguide.mission-plan/v0.3"
MISSION_PLAN_COUPLING_VERSION: Final = "roboguide.mission-plan/v0.4"
MISSION_PLAN_SCHEDULING_VERSION: Final = "roboguide.mission-plan/v0.5"
MISSION_PLAN_SATISFACTION_VERSION: Final = "roboguide.mission-plan/v0.6"

# Each maintained contract inherits the features of the preceding generation.
MISSION_PLAN_SCOPED_MEMORY_VERSIONS: Final = frozenset(
    {MISSION_PLAN_SCOPED_MEMORY_VERSION, MISSION_PLAN_OBSERVATION_VIEW_VERSION}
)
MISSION_PLAN_CAPACITY_VERSIONS: Final = MISSION_PLAN_SCOPED_MEMORY_VERSIONS | {
    MISSION_PLAN_CAPACITY_VERSION
}
MISSION_PLAN_MEMORY_VERSIONS: Final = MISSION_PLAN_CAPACITY_VERSIONS | {MISSION_PLAN_MEMORY_VERSION}
MISSION_PLAN_BINDING_VERSIONS: Final = MISSION_PLAN_MEMORY_VERSIONS | {MISSION_PLAN_VERSION}
MISSION_PLAN_ACTOR_VERSIONS: Final = MISSION_PLAN_BINDING_VERSIONS | {MISSION_PLAN_ACTOR_VERSION}
MISSION_PLAN_SATISFACTION_VERSIONS: Final = MISSION_PLAN_ACTOR_VERSIONS | {
    MISSION_PLAN_SATISFACTION_VERSION
}
MISSION_PLAN_SCHEDULING_VERSIONS: Final = MISSION_PLAN_SATISFACTION_VERSIONS | {
    MISSION_PLAN_SCHEDULING_VERSION
}
MISSION_PLAN_COUPLING_VERSIONS: Final = MISSION_PLAN_SCHEDULING_VERSIONS | {
    MISSION_PLAN_COUPLING_VERSION
}
SUPPORTED_MISSION_PLAN_VERSIONS: Final = MISSION_PLAN_COUPLING_VERSIONS | {
    MISSION_PLAN_COMPAT_VERSION
}

CAPABILITIES: Final = frozenset({"mobility", "transport", "compute", "observation"})
RESOURCE_KINDS: Final = frozenset({"space", "compute", "time"})
U32_MAX: Final = (1 << 32) - 1
U64_MAX: Final = (1 << 64) - 1
RELATION_KINDS: Final = frozenset(
    {
        "requires-active",
        "group-member-state",
        "shared-spatial-reference",
        "relative-pose",
        "relative-distance",
        "state-requirement",
        "freshness-requirement",
    }
)
# This is an implementation profile, not the MissionPlan schema vocabulary.
EXECUTABLE_RELATION_KINDS: Final = frozenset({"requires-active", "shared-spatial-reference"})
COUPLING_MODES: Final = frozenset(
    {
        "independent",
        "sequential-handoff",
        "concurrent-cooperation",
        "tightly-coupled-cooperation",
    }
)
GROUP_VIEW_FIELDS: Final = frozenset({"pose", "velocity", "observation", "execution"})
MAP_ID_PATTERN: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")


class MissionPlanError(ValueError):
    """Report a Mission Plan contract or graph invariant violation."""


def valid_resource_class(value: object) -> bool:
    """Check the nonblank compute unit class against the Controller's 128-byte UTF-8 limit."""
    if not isinstance(value, str) or len(value) > 128 or not value.strip():
        return False
    try:
        return len(value.encode("utf-8")) <= 128
    except UnicodeEncodeError:
        return False


def _object(value: JSONValue, path: str) -> JSONObject:
    """Return a JSON object or reject the value with its contract path."""
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise MissionPlanError(f"{path} must be an object")
    return value


def _array(value: JSONValue, path: str) -> list[JSONValue]:
    """Return a JSON array or reject the value with its contract path."""
    if not isinstance(value, list):
        raise MissionPlanError(f"{path} must be an array")
    return value


def _text(value: JSONValue, path: str) -> str:
    """Return nonblank text or reject the value with its contract path."""
    if not isinstance(value, str) or not value.strip():
        raise MissionPlanError(f"{path} must be nonblank text")
    return value


def _exact_keys(value: JSONObject, required: set[str], path: str) -> None:
    """Reject missing or unknown keys so contract drift is explicit."""
    actual = set(value)
    if actual != required:
        missing = sorted(required - actual)
        unknown = sorted(actual - required)
        raise MissionPlanError(f"{path} keys mismatch: missing={missing}, unknown={unknown}")


def _bounded_keys(value: JSONObject, required: set[str], optional: set[str], path: str) -> None:
    """Reject missing required keys and keys outside the versioned optional set."""
    actual = set(value)
    missing = sorted(required - actual)
    unknown = sorted(actual - required - optional)
    if missing or unknown:
        raise MissionPlanError(f"{path} keys mismatch: missing={missing}, unknown={unknown}")
