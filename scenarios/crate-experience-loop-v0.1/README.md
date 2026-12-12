# Cross-carrier crate delivery

Run from the repository root with the current integration-server and roboguide-node binaries in
target/debug, or supply their absolute paths with --controller-bin and --node-bin.

    uv run --frozen python tools/quality/check_crate_experience_loop.py --mode deterministic

The live planner accepts --mode live --live-config PATH with a Responses provider and its declared
credential in the environment. Both modes send the same instruction on every trip. The shift's
resource pool binds the assigned carrier. The deterministic planner reads admitted conditions
and ranks the eligible topology routes by distance. The physics worker uses uv and MuJoCo 3.3.7.

| Case | First dispatch | Required physical or isolation result |
| --- | --- | --- |
| S1 | A, near_door | Four-second measured stop, welded crate, Failed attempt, automatic immutable publication and byte readback |
| S2 | B, far_door | Retrieve A's verified payload refusal before dispatch, release crate at loading |
| S3 | B, near_door | Fresh clearance cites that same immutable failure; old restriction is superseded |
| S4 | B, near_door | Fresh independent catalog with one foreign and one disallowed provider; reject both and fetch only the foreign body |

This gate defines its own MJCF with two sliding carrier axes, a welded free crate, a partition and
two crossing points. After release the carrier withdraws. Success requires an inactive weld, box
speed at most 0.01 m/s and planar distance to loading at most 0.35 m. The historical handoff ZIP
contains videos and measured TIAGo receipts for separate A/B/C controls. Its original simulator
source and MJCF are outside that archive. Each run has a fresh output directory and world digest.

gate-result.json records the first Node Execute, Controller attempt, local terminal evidence, body
URLs, isolation gaps and per-capture metrics. pre_first_execute_ms measures request start to local
Execute entry. pre_first_execute_overhead_ms reports the complete memory retrieval portion (listing, filtering, I/O and validation) of
that interval. A causal timing comparison against a separate control would require paired runs.
The delivery denominator includes the intentionally refused first trip. Each case has one trial.

## Deterministic planning controls

Before S2 the gate reads the same A-carrier Artifact for three independent draft-only Requests.
Separate MuJoCo initializations provide the active and detached weld observations. The third
probe withholds the load observation. The required results in S2's `load_controls` are a far
door draft when loaded, a near door draft when empty and a Blocked Request with no draft when
unknown. The gate checks that no Execute occurred. All four dispatched trips start loaded.

Run the synthetic history controls separately from the process gate.

    uv run --frozen pytest -q mission/tests/test_passage_planning.py

The oldest entry is a local loaded refusal at the near door. Entries after it come from another
scene, another operation or a provider outside the allowlist. The catalog sizes include the
oldest entry. With 32 retained slots, the rules require these outcomes.

| Newer entries | 1 total | 10 total | 100 total | 1,000 total |
| --- | --- | --- | --- | --- |
| Other operation | Far | Far | Blocked after 32 bodies | Blocked after 32 bodies |
| Other scene | Far | Far | Blocked after 64 bodies | Blocked after 64 bodies |
| Unauthorized provider | Far | Far | Far | Far |

Unauthorized records cause zero body requests. The local record requires one. A separate
33-entry case checks that 32 excluded foreign bodies release slots for the local refusal.
Blocked means incomplete coverage and zero dispatch. Count these holds separately from
correct route choices. See [ADR-0264](../../docs/decisions/0264-passage-planning-with-bounded-memory.md).
