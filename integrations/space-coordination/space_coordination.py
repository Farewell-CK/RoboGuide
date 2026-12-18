"""Opt-in plan-side approach arbitration. The Controller remains the sole space authority."""

from __future__ import annotations

import math
from copy import deepcopy
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from itertools import combinations
from typing import Any

Point = tuple[int, int]


@dataclass(frozen=True)
class Gate:
    """One conflict volume in the existing ADR-0209 topology; coordinates are millimetres."""

    domain: str
    frame: str
    anchor: str
    lower: Point
    upper: Point
    margin: int

    def __post_init__(self) -> None:
        """Reject ambiguous identity and non-integral map geometry."""
        if (
            not all(
                isinstance(v, str) and v and v.strip() == v
                for v in (self.domain, self.frame, self.anchor)
            )
            or type(self.margin) is not int
            or self.margin < 0
            or any(
                len(p) != 2 or any(type(i) is not int for i in p) for p in (self.lower, self.upper)
            )
            or any(a >= b for a, b in zip(self.lower, self.upper, strict=True))
        ):
            raise ValueError("invalid declared gate")

    def footprint(self, height: int) -> dict[str, Any]:
        """Build a conservative deployment declaration, not observed occupancy."""
        if type(height) is not int or height <= 0:
            raise ValueError("invalid height")
        return dict(
            conflict_domain=self.domain,
            frame=self.frame,
            anchor_revision=self.anchor,
            lower_mm=[*self.lower, 0],
            upper_mm=[*self.upper, height],
            clearance_mm=self.margin,
        )

    def outside(self, point: Point) -> bool:
        """Require a finite endpoint clear of the inflated gate; touching is not clear."""
        return (
            len(point) == 2
            and all(type(i) is int for i in point)
            and any(
                p < lo - self.margin or p > hi + self.margin
                for p, lo, hi in zip(point, self.lower, self.upper, strict=True)
            )
        )


@dataclass(frozen=True)
class Passage:
    """A predeclared, single-role approach and traversal by one actor."""

    approach: str
    task: str
    wait: Point
    exit: Point
    priority: int = 0


def _actor(task: dict[str, Any], contexts: dict[str, Any]) -> str:
    """Require a single task-scoped actor; do not guess a Context's owner."""
    roles = task["roles"]
    context = contexts[task["context_id"]]
    mode = task.get("coupling_mode")
    if mode is None:
        mode = context.get("coupling_mode", "independent")
    if len(roles) != 1 or roles[0]["resource_scope"] != "task" or mode != "independent":
        raise ValueError("need one independent task-scoped role")
    role = roles[0]
    matches = [r["actor"] for r in context["roles"] if r["id"] == role["context_role"]]
    if len(matches) != 1:
        raise ValueError("ambiguous actor")
    return matches[0]


def coordinate(
    plan: dict[str, Any],
    gate: Gate,
    passes: tuple[Passage, ...],
    *,
    separation_mm: int,
    enabled: bool = False,
) -> dict[str, Any]:
    """Compile one contention cohort before admission. Never mutate an executing Mission.

    Caller binds tasks to declared named destinations in one fixed map frame. If
    X's exit is occupied by Y's holding footprint then Y must traverse first.
    Otherwise choose a deterministic priority and task ID. Validate the entire DAG
    after adding order constraints. Resource selection, commit, stop and recovery
    remain standard Controller operations. Endpoints alone do not certify paths.
    """
    if enabled is not True:
        return plan
    if type(separation_mm) is not int or separation_mm <= 0 or not passes:
        raise ValueError("positive inter-robot clearance required")
    out = deepcopy(plan)
    tasks = {t["id"]: t for t in out["tasks"]}
    contexts = {ctx["id"]: ctx for ctx in out["contexts"]}
    if len(tasks) != len(out["tasks"]) or len(contexts) != len(out["contexts"]):
        raise ValueError("duplicate id")
    pending = {p.task: p for p in passes}
    if len(pending) != len(passes):
        raise ValueError("duplicate traversal")
    seen = set()
    for p in passes:
        task = tasks[p.task]
        earlier = tasks[p.approach]
        actor = _actor(task, contexts)
        if (
            actor in seen
            or _actor(earlier, contexts) != actor
            or p.approach not in task["depends_on"]
        ):
            raise ValueError("unbound approach or duplicate actor")
        seen.add(actor)
        if type(p.priority) is not int or not gate.outside(p.wait) or not gate.outside(p.exit):
            raise ValueError("holding or release endpoint inside inflated gate")
        resources = task["roles"][0]["requirements"]["resources"]
        if any(r["kind"] == "space" for r in resources):
            raise ValueError("pre-existing ambiguous space demand")
        resources.append(dict(kind="space", units=1))
    for first, second in combinations(passes, 2):
        if (
            math.dist(first.wait, second.wait) <= separation_mm
            or math.dist(first.exit, second.exit) <= separation_mm
        ):
            raise ValueError("overlapping holding points or release endpoints")
    previous = None
    while pending:
        viable = [
            p
            for p in pending.values()
            if all(
                p.task == q.task or math.dist(p.exit, q.wait) > separation_mm
                for q in pending.values()
            )
        ]
        if not viable:
            raise ValueError("no free exit; replan staging before admission")
        pick = min(viable, key=lambda p: (-p.priority, p.task))
        if previous and previous not in tasks[pick.task]["depends_on"]:
            tasks[pick.task]["depends_on"].append(previous)
        previous = pick.task
        del pending[pick.task]
    graph = {k: t["depends_on"] for k, t in tasks.items()}
    if any(tag not in graph for deps in graph.values() for tag in deps):
        raise ValueError("missing predecessor")
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as exc:
        raise ValueError("unsafe dependency cycle") from exc
    return out


def can_traverse(
    gate: Gate,
    *,
    frame: str,
    anchor: str,
    resource: str,
    granted: list[str],
    peer_status: str,
    peer_mm: Point | None,
) -> bool:
    """Veto only; require a trusted resource mapping and fresh same-frame peer evidence.

    A stale, untrusted or missing observation must be supplied as unknown.
    No timeout, peer record or local action can create or release a grant.
    """
    return (
        frame == gate.frame
        and anchor == gate.anchor
        and bool(resource)
        and resource.strip() == resource
        and granted.count(resource) == 1
        and peer_status in {"moving", "stationary"}
        and peer_mm is not None
        and gate.outside(peer_mm)
    )
