"""Independent plan and adapter controls for opt-in shared-gate scheduling."""

from __future__ import annotations

import json
import sys
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

from space_coordination import Gate, Passage, can_traverse, coordinate

GATE = Gate("site", "map", "anchor", (-500, -500), (500, 500), 350)
A = Passage("A0", "A1", (-2100, 0), (2100, -800))
B = Passage("B0", "B1", (2100, 800), (-2100, 0), priority=10)


def sample() -> dict[str, Any]:
    """Two task-scoped traversal demands, no deployed resource yet."""
    contexts = []
    tasks = []
    for actor in ("A", "B"):
        contexts.append(dict(id=actor, roles=[dict(id="mover", actor=actor)]))
        for i in range(3):
            role = dict(
                resource_scope="task",
                context_role="mover",
                requirements=dict(resources=[dict(kind="slot", units=1)]),
            )
            tasks.append(
                dict(
                    id=actor + str(i),
                    context_id=actor,
                    roles=[role],
                    coupling_mode="independent",
                    depends_on=[actor + str(i - 1)] if i else [],
                )
            )
    return dict(contexts=contexts, tasks=tasks)


def compile_case(*passes: Passage, source: dict[str, Any] | None = None) -> dict[str, Any]:
    """Compile one case without mutating the original input."""
    return coordinate(
        sample() if source is None else source, GATE, passes, separation_mm=1100, enabled=True
    )


def may(**override: Any) -> bool:
    """Run the local veto using known-good defaults."""
    args: dict[str, Any] = dict(
        frame="map",
        anchor="anchor",
        resource="A-door",
        granted=["A-slot", "A-door"],
        peer_status="moving",
        peer_mm=B.wait,
    )
    return can_traverse(GATE, **(args | override))


class GateTests(unittest.TestCase):
    """Disallow imprecise or inconsistent boundaries."""

    def test_deployment(self) -> None:
        """Use explicit SI-derived units and existing topology fields."""
        self.assertEqual(
            GATE.footprint(1400),
            dict(
                conflict_domain="site",
                frame="map",
                anchor_revision="anchor",
                lower_mm=[-500, -500, 0],
                upper_mm=[500, 500, 1400],
                clearance_mm=350,
            ),
        )

    def test_bad_bounds(self) -> None:
        """No coercion, empty signature or collapsed volume."""
        for kw in [
            dict(frame=""),
            dict(domain=" "),
            dict(anchor=" a"),
            dict(margin=True),
            dict(margin=-1),
            dict(lower=(500, 0)),
            dict(upper=(None, 500)),
            dict(upper=(1.25, 500)),
        ]:
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                replace(GATE, **kw)
        with self.assertRaises(ValueError):
            GATE.footprint(0)

    def test_touch_is_not_clear(self) -> None:
        """Touching the security margin cannot certify clearance."""
        self.assertFalse(GATE.outside((850, 0)))
        self.assertFalse(GATE.outside((-850, -850)))
        self.assertTrue(GATE.outside((851, 0)))


class PlanTests(unittest.TestCase):
    """Regression matrix for hand-off and ordinary unconstrained tasks."""

    def test_serialized_plan_inherits_context(self) -> None:
        """Exercise the Mission serializer on both the approach and crossing."""
        root = Path(__file__).resolve().parents[2]
        with patch.object(sys, "path", [str(root / "mission/src"), *sys.path]):
            from mission.models import MissionPlan

        fixture = root / "scenarios/mission-front-half-v0.7/mission-plan.json"
        plan = json.loads(fixture.read_text(encoding="utf-8"))
        approach = plan["tasks"][0]
        approach["id"] = A.approach
        approach.pop("coupling_mode", None)
        approach["roles"][0]["requirements"]["resources"] = [{"kind": "compute", "units": 1}]
        crossing = deepcopy(approach)
        crossing.update(id=A.task, depends_on=[A.approach])
        plan["tasks"].append(crossing)
        draft = MissionPlan.from_json(plan).to_json()
        for task in draft["tasks"]:
            self.assertNotIn("coupling_mode", task)
        ordered = compile_case(A, source=draft)
        MissionPlan.from_json(ordered)
        self.assertEqual(
            [r["kind"] for r in ordered["tasks"][1]["roles"][0]["requirements"]["resources"]],
            ["compute", "space"],
        )

    def test_null_inherits_and_explicit_mode_wins(self) -> None:
        """Check each endpoint against its own effective mode."""
        for index in (0, 1):
            with self.subTest(index=index):
                plan = sample()
                context = plan["contexts"][0]
                task = plan["tasks"][index]
                context["coupling_mode"] = "independent"
                task["coupling_mode"] = None
                compile_case(A, source=plan)
                context["coupling_mode"] = "sequential-handoff"
                with self.assertRaisesRegex(ValueError, "independent"):
                    compile_case(A, source=plan)
                task["coupling_mode"] = "independent"
                compile_case(A, source=plan)

    def test_opt_in(self) -> None:
        """Default-off leaves the exact source plan alone."""
        doc = sample()
        self.assertIs(coordinate(doc, GATE, (), separation_mm=0), doc)

    def test_explicit_enable_only(self) -> None:
        """Never treat a serialized false or integer as explicit opt-in."""
        doc = sample()
        for flag in ("false", "true", 1, None):
            option: Any = flag
            self.assertIs(coordinate(doc, GATE, (), separation_mm=0, enabled=option), doc)

    def test_exit_beats_priority(self) -> None:
        """A must leave first because B lands on A's waiting point."""
        doc = sample()
        old = deepcopy(doc)
        out = compile_case(B, A, source=doc)
        self.assertEqual(out, compile_case(A, B))
        self.assertEqual(doc, old)
        for t, initial in zip(out["tasks"], old["tasks"], strict=True):
            if t["id"].endswith("1"):
                self.assertEqual(
                    t["roles"][0]["requirements"]["resources"],
                    initial["roles"][0]["requirements"]["resources"]
                    + [dict(kind="space", units=1)],
                )
                self.assertEqual(t["depends_on"], ["B0", "A1"] if t["id"] == "B1" else ["A0"])
            else:
                self.assertEqual(t, initial)

    def test_reverse(self) -> None:
        """Swap physical geometry; the winner must reverse."""
        left = replace(A, wait=B.wait, exit=B.exit)
        right = replace(B, wait=A.wait, exit=A.exit, priority=-100)
        self.assertEqual(compile_case(left, right)["tasks"][1]["depends_on"], ["A0", "B1"])

    def test_separation_boundary(self) -> None:
        """A release exactly one diameter away is treated conservatively."""
        turn = replace(B, exit=(-2100, -1100))
        self.assertEqual(compile_case(A, turn)["tasks"][4]["depends_on"], ["B0", "A1"])

    def test_priority_and_tie(self) -> None:
        """Otherwise priority then stable task ID, not input order."""
        free = replace(B, exit=(-2100, -1200))
        self.assertIn("B1", compile_case(A, free)["tasks"][1]["depends_on"])
        self.assertIn("A1", compile_case(replace(free, priority=0), A)["tasks"][4]["depends_on"])

    def test_reject_unsafe_approaches(self) -> None:
        """No order fixes mutual blocking, duplicate poses or in-gate waypoints."""
        for other in (
            A,
            replace(B, wait=A.exit),
            replace(B, wait=A.wait),
            replace(B, exit=A.exit),
            replace(B, wait=(0, 850)),
            replace(B, exit=(0, 0)),
            replace(B, approach="A0"),
        ):
            with self.subTest(other=other), self.assertRaises(ValueError):
                compile_case(A, other)

    def test_cycle_and_unresolved(self) -> None:
        """Existing obligations may make the proposed order impossible."""
        for dep in ("B1", "other"):
            doc = sample()
            doc["tasks"][0]["depends_on"] = [dep]
            with self.assertRaises(ValueError):
                compile_case(A, B, source=doc)

    def test_one_participant(self) -> None:
        """A single declared case still requires the space resource."""
        doc = compile_case(A)
        self.assertEqual(
            doc["tasks"][1]["roles"][0]["requirements"]["resources"][-1],
            dict(kind="space", units=1),
        )

    def test_reject_ambiguous_binding(self) -> None:
        """Preserve unrelated roles and existing space demands by refusing ambiguity."""
        for case in range(5):
            doc = sample()
            t = doc["tasks"][1]
            if case == 0:
                t["roles"][0]["requirements"]["resources"].append(dict(kind="space", units=1))
            if case == 1:
                t["roles"][0]["resource_scope"] = "context"
            if case == 2:
                t["coupling_mode"] = "combined"
            if case == 3:
                t["depends_on"] = []
            if case == 4:
                doc["contexts"][0]["roles"].append(dict(id="mover", actor="other"))
            with self.subTest(case=case), self.assertRaises(ValueError):
                compile_case(A, B, source=doc)


class VetoTests(unittest.TestCase):
    """A local check does not replace a controller grant."""

    def test_positive(self) -> None:
        """Allow clear, observed agents independent of motion status."""
        self.assertTrue(may())
        self.assertTrue(may(peer_status="stationary"))

    def test_occupied(self) -> None:
        """Standing and moving peers inside the gate both veto entry."""
        for status in ["moving", "stationary"]:
            self.assertFalse(may(peer_status=status, peer_mm=(0, 0)))
            self.assertFalse(may(peer_status=status, peer_mm=(850, 0)))

    def test_untrusted(self) -> None:
        """No expiry path clears missing authority, stale evidence or wrong frame."""
        for fields in [
            dict(anchor="previous"),
            dict(frame="odom"),
            dict(granted=[]),
            dict(granted=["A-door", "A-door"]),
            dict(resource="B-door"),
            dict(peer_mm=None),
            dict(peer_status="unknown"),
            dict(peer_status="stale"),
        ]:
            with self.subTest(fields=fields):
                self.assertFalse(may(**fields))


if __name__ == "__main__":
    unittest.main()
