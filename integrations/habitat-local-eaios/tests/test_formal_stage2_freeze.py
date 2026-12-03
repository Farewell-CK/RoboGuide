"""Compare both Formal B1 entry points to the pre-remediation software fixture."""

from __future__ import annotations

import hashlib
import json
import sys
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from test_live_world import Actor, Gym, Runtime, invocation, vendor_boundary  # noqa: F401
from test_shared_world import (  # noqa: F401
    RetainedRuntimeHarness,
    _retained_invocations,
    installed_wait_skill,
)
from test_stage2_context import Client


@pytest.mark.parametrize("entry", ["pair", "independent-live"])
def test_formal_entry_matches_frozen_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    """Compare original SDK requests and terminal evidence from both frozen entry points."""
    from habitat_local_eaios.__main__ import _arguments, _stage2_budget

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "bridge",
            "--state-db",
            str(tmp_path / "db"),
            "--habitat-config",
            "cfg",
            "--episode-id",
            "1",
            "--formal-b1-stage2",
        ],
    )
    budget = _stage2_budget(_arguments())
    sent: list[dict[str, Any]] = []
    send = Client.create

    def capture(client: Client, **kwargs: Any) -> Any:
        """Record independent copies at the original outbound boundary."""
        sent.append(deepcopy(kwargs))
        return send(client, **kwargs)

    monkeypatch.setattr(Client, "create", capture)
    runtime: Any
    if entry == "pair":
        runtime = RetainedRuntimeHarness(tmp_path, final_step=3)
        runtime._config = replace(runtime._config, stage2_budget=budget)
        runtime.initialize()
        outcomes, _ = runtime.execute_pair(
            _retained_invocations(), lambda: False, lambda *args: None
        )
        steps = runtime.gym.steps
    else:
        actor, gym = Actor(2), Gym({0: 2, 1: 3})
        runtime = Runtime(tmp_path, 2, gym, actor)
        runtime._config.stage2_budget = budget
        outcomes, _ = runtime.execute_live(
            {i: invocation(i, ("left", "right")) for i in range(2)},
            lambda: {},
            lambda: False,
            lambda *args: None,
            lambda *args: None,
            0.1,
        )
        steps = gym.steps

    def digest(value: Any) -> str:
        """Identify the entire canonical fixture value."""
        return hashlib.sha256(
            json.dumps(value, sort_keys=True, ensure_ascii=True).encode()
        ).hexdigest()

    actual = {
        "local_how": runtime._local_how_profile(
            goal_aware_arrival_enabled=False,
            goal_region_enabled=False,
            spatial_arrival_enabled=False,
            step_aware_enabled=False,
        ),
        "requests": [
            {"messages": digest(req["messages"]), "tools": digest(req.get("tools"))} for req in sent
        ],
        "steps": steps,
        "outcomes": [
            [
                agent,
                outcome.state,
                outcome.terminal_basis,
                outcome.local_skill_completed,
                outcome.as_dict()["skill_sequence"],
            ]
            for agent, outcome in sorted(outcomes.items())
        ],
    }
    expected = json.loads(Path(__file__).with_name("formal_stage2_60131a3b.json").read_bytes())
    assert actual == expected[entry]
