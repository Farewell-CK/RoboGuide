# Hospital supply cart memory gate

From the repository root, use the current integration-server and roboguide-node binaries
in target/debug or provide absolute paths via --controller-bin and --node-bin.

    uv run --frozen python tools/quality/check_hospital_supply_loop.py

The deterministic planner ranks three crossings from stores to the ward. Each trip starts
with a welded tote. The fixture enforces the access rules and integrates the cart and
released tote in MuJoCo 3.3.7. A refusal requires a four-second stop with displacement
at most 0.01 m and final speed at most 0.01 m/s. Delivery requires a detached tote,
planar error at most 0.35 m and speed at most 0.01 m/s.

| Step | Catalog | Expected outcome |
| --- | ---: | --- |
| Initial | 0 | A receives a refusal at the central staff gate and its Node publishes the receipt. |
| Unindexed | 100 | 99 newer synthetic failures from another hospital hide the only local failure. B holds without dispatch. |
| Indexed | 100 | After bounded warm-up B revalidates one body and delivers through the west supply gate. |
| Cleared | 100 | Fresh explicit recovery cites the original digest. B takes the central gate. |
| New refusal | 140 | 40 synthetic local siblings remain active after the earlier clearance. B tries the west gate and encounters its new restriction. |
| Third route | 141 | A retrieves B's newly published refusal and delivers via the east service gate. |

One run has five executions, including two intentional refusals, and one unsubmitted control.
The review and expiry checks use separate, simulated Mission clock inputs without dispatch.
The JSON result separates index construction and incremental costs from per-Request retrieval.
Per-step JSON files also include the snapshot, briefing and integrated cart samples.
The low-level controls use a fixed supplied load and no live model. No physical deployment
or clinical workflow is exercised.

See [ADR-0265](../../docs/decisions/0265-verified-passage-index.md) for index lifetime and limits.
