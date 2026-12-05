"""Coordinate bounded two-episode active exploration over MissionRequestEngine."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from mission.models import JSONObject, MissionPlan
from mission.request_engine import MissionRequestEngine
from mission.request_record import MissionRequestLifecycle, MissionRequestRecord

DEFAULT_INSPECTION_OPERATIONS: frozenset[str] = frozenset(
    {
        "passage.inspect@v1",
        "observation.acquire@v1",
        "observation.verify@v1",
    }
)


def plan_is_readonly_inspection(
    plan: MissionPlan,
    *,
    inspection_operations: frozenset[str] = DEFAULT_INSPECTION_OPERATIONS,
) -> bool:
    """Return True when every role in the MissionPlan executes a read-only inspection."""
    if not plan.tasks:
        return False
    saw_role = False
    for task in plan.tasks:
        for role in task.roles:
            saw_role = True
            op = role.execution.operation
            canonical = f"{op.namespace}.{op.name}@{op.version}"
            if canonical not in inspection_operations:
                return False
    return saw_role


@dataclass(frozen=True, slots=True)
class EpisodicRunResult:
    """Summarize one or at most two sequential deliberation episodes for a user goal."""

    episodes: tuple[MissionRequestRecord, ...]
    exploration_triggered: bool
    final_record: MissionRequestRecord

    def to_json(self) -> JSONObject:
        """Serialize the bounded episodic execution chain with full request provenance."""
        return {
            "exploration_triggered": self.exploration_triggered,
            "episode_count": len(self.episodes),
            "episode_request_ids": [ep.request_id for ep in self.episodes],
            "episode_mission_ids": [ep.mission_id for ep in self.episodes],
            "final_request_id": self.final_record.request_id,
            "final_lifecycle": self.final_record.lifecycle.value,
        }


class EmbodiedEpisodicCoordinator:
    """Drive at most one read-only exploration Mission before replanning the main goal.

    Static MissionPlan DAGs intentionally have no conditional `if/else` edges. When
    grounding priors indicate a Stale volatile shortcut or multi-robot conflict, MI
    emits a read-only inspection Mission first. Once that Mission completes and writes
    its fresh observation back into State/Memory, this coordinator submits a second
    request with freshly captured grounding to plan and dispatch the concrete route.
    """

    def __init__(
        self,
        engine: MissionRequestEngine,
        *,
        await_mission_completed: Callable[[str], JSONObject],
        inspection_operations: frozenset[str] = DEFAULT_INSPECTION_OPERATIONS,
        auto_approve_readonly_inspection: bool = True,
    ) -> None:
        """Bind the request engine and external Mission completion observer."""
        self._engine = engine
        self._await_mission_completed = await_mission_completed
        self._inspection_operations = inspection_operations
        self._auto_approve_readonly = auto_approve_readonly_inspection

    def run_goal(
        self,
        instruction: str,
        *,
        submission_mode: str | None = None,
    ) -> EpisodicRunResult:
        """Execute up to two episodes: optional inspection write-back followed by action plan."""
        ep1 = self._engine.create(instruction, submission_mode=submission_mode)
        if ep1.plan is None or not plan_is_readonly_inspection(
            ep1.plan, inspection_operations=self._inspection_operations
        ):
            return EpisodicRunResult(
                episodes=(ep1,),
                exploration_triggered=False,
                final_record=ep1,
            )

        if (
            ep1.lifecycle is MissionRequestLifecycle.AWAITING_APPROVAL
            and self._auto_approve_readonly
            and ep1.draft_digest is not None
        ):
            ep1 = self._engine.approve(ep1.request_id, ep1.draft_revision, ep1.draft_digest)

        if ep1.lifecycle is not MissionRequestLifecycle.ACCEPTED:
            return EpisodicRunResult(
                episodes=(ep1,),
                exploration_triggered=False,
                final_record=ep1,
            )

        self._await_mission_completed(ep1.mission_id)
        ep2 = self._engine.create(instruction, submission_mode=submission_mode)
        return EpisodicRunResult(
            episodes=(ep1, ep2),
            exploration_triggered=True,
            final_record=ep2,
        )
