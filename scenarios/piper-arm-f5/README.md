# Scenario `piper-arm-f5`: AgileX PiPER 6-DoF Arm for F5 Heterogeneous Case Study

Supports paper evaluation **F5** (`DEAIOS/paper_hub/field_runs/F5_heterogeneous_case/`) by integrating a stationary **AgileX PiPER 6-DoF robotic arm + parallel gripper** into the RoboGuide cluster with **0 LOC changes to RoboGuide Rust Core**.

## Files in This Scenario

- `node.piper.toml` — Validated `roboguide.node-config/v0.13` configuration for local Mock E2E and offline conformance checks (`kind = "transport"`, exact contracts `manipulation.{home,move_joint,gripper,pick_and_place,move_cartesian,pick_object}@v1`, exclusive resource lock `piper-arm-workspace`, `execution-safety/v0.1` with `device-observation`, and `local-execution-recovery/v0.1`).
- `capability-catalog.json` — Scenario-local `roboguide.capability-catalog/v0.3` vocabulary declaring all 6 `manipulation.*@v1` contracts (plus `mobility.navigate@v1` and `task.delegate@v1` for F5 heterogeneous relay plans).
- `node.piper.toml.template` — Deployment template with explicit placeholders for edge-box (Jetson aarch64 / Moore Threads) connection to ThinkPad Controller (`:50051`).
- `mission-piper-smoke.json` — Sequential standalone PiPER validation MissionPlan (`home` -> `move_joint` -> `gripper` -> `pick_and_place`).
- `mission-f5-heterogeneous-relay.json` — Cross-heterogeneous **F5** relay MissionPlan (`mobile-carrier` `mobility.navigate@v1` to workbench -> causal `depends_on` unlock -> `piper-arm` `manipulation.pick_and_place@v1` handover -> `mobile-carrier` delivery).
- `mission-piper-cancel-test.json` — Slow motion plan for exercising mid-motion `Cancel` / `SafetyStop` with hold-only safe-state confirmation.
- `mission-piper-oob-reject.json` — Out-of-bounds tabletop geofence plan for verifying fail-closed rejection end-to-end.
- `run_mock_e2e.py` — Self-contained isolated local Mock E2E harness (isolated ports for `integration-server`, `roboguide-node`, and `piper_arm_adapter --backend mock`).
- `BRINGUP_CHECKLIST.md` — Tomorrow's Stage 0–3 physical hardware bring-up runbook.

## Offline Validation Commands

```bash
roboguide-node --validate scenarios/piper-arm-f5/node.piper.toml
roboguide-node --validate scenarios/piper-arm-f5/node.piper.toml \
  --plan scenarios/piper-arm-f5/mission-piper-smoke.json
roboguide-node --validate scenarios/piper-arm-f5/node.piper.toml \
  --plan scenarios/piper-arm-f5/mission-piper-cancel-test.json
roboguide-node --validate scenarios/piper-arm-f5/node.piper.toml \
  --plan scenarios/piper-arm-f5/mission-piper-oob-reject.json
```

## Isolated Local Mock E2E

```bash
python3 scenarios/piper-arm-f5/run_mock_e2e.py
```

Exercises:
1. Node registration & per-capability readiness (`manipulation.*@v1` = `READY`).
2. Sequential multi-task execution (`mission-piper-smoke.json`).
3. Mid-motion `Cancel` / `SafetyStop` confirming `HOLD` without `DisableArm` (`disable_arm_calls == 0`) and Controller `SafetyStopPhase::StopConfirmed`.
4. Fail-closed tabletop `z_min` rejection (`mission-piper-oob-reject.json`) with zero hardware motion.
5. `roboguide-node` restart & reconnect followed by successful execution recovery.
