# Controller fact writer: five-node comparison

The comparison uses the real Node protocol and NodeFactDriver, a private SQLite database,
and five independent registered loopback peers. Every batch has five facts, one per peer.
Each peer alternates a heartbeat with one StateObservationBatch carrying 256 structured
readings. The receipt clock advances deterministically. All five Acks must arrive before
the next batch. There are eight warmup batches and 64 measured batches.

## Reproduce

Run separately on measurement-only commit `54e041d4` (parent: main `ac60cf5a`) and
implementation commit `be0ebf49` or the tip of this branch, using the same host and disk:

```bash
export CARGO_BUILD_JOBS=6 CARGO_PROFILE_DEV_DEBUG=0
cargo test -p integration-server five_node_writer_benchmark -- --ignored --nocapture --test-threads=1
cargo test --release -p integration-server five_node_writer_benchmark -- --ignored --nocapture --test-threads=1
```

Local WSL2 Ubuntu 24.04, x86_64, rustc/cargo 1.99.1, Linux filesystem.
Debug uses unoptimized test code without debug symbols. Compilation and fixture setup
are excluded. Both revisions reported a final outer checkpoint of 136,075 bytes.

| Profile | Stage | Before P50 / P95 (us) | After P50 / P95 (us) |
| --- | --- | ---: | ---: |
| Debug | Clone | 2119 / 2583 | 212 / 271 |
| Debug | Serialize | 6123 / 7081 | 3800 / 4217 |
| Debug | Clone + Serialize | 8289 / 9415 | 4026 / 4428 |
| Debug | Whole writer batch | 39609 / 45437 | 29985 / 38156 |
| Release | Clone | 1298 / 1463 | 80 / 102 |
| Release | Serialize | 926 / 1038 | 284 / 325 |
| Release | Clone + Serialize | 2220 / 2457 | 367 / 419 |
| Release | Whole writer batch | 12737 / 18708 | 8359 / 14134 |

Clone sums the initial snapshot and all five private input clones. Serialize includes the
existing memory preparation hooks and final checkpoint construction. The combined metric
is calculated per batch before taking quantiles. Whole writer time covers the synchronous
driver call, including digest, SQL, commit, publication and completion; it excludes gRPC
collection and waiting for the remote Ack. This workload measures neither a long-running
fleet nor production queue tails. It cannot establish the cause or removal of a 30 s timeout.

## Implementation and verification

- StateRecordProjection keeps an independent ordered index per candidate. Only immutable
  StateRecord values are shared, including originals pinned by deferred telemetry. Writes
  replace entries; they cannot mutate another candidate's payload.
- The bridge checks the typed checkpoint schema before serialization; the outer writer
  borrows its fields. The command digest streams the original canonical array one fact
  at a time. Neither checkpoint schema, field order, omission rules nor journal identity
  changed. WAL/FULL, writer order, per-input savepoints and post-commit Ack remain unchanged.
- Node registration uses the declared catalog's effective readiness bits on both initial
  registration and subsequent comparisons. Internal probe errors and changing diagnostics
  with identical wire readiness do not cause updates. Real availability changes and
  reconnects remain independent barriers.
- GET `/v1/missions/{id}/recovery` adds `active_or_blocked_task_ids` for the currently
  blocked group. It is not the cause or historical timestamp of a block. The event's
  original group anchor and replay representation remain intact.

Full tests: integration-server 358, node-service 198, orchestration 82, state 221;
859 passed. The ignored microbenchmark was run separately in both profiles above.
Clippy for the four crates and all targets passed with warnings denied; workspace format
check passed. Regressions compare checkpoint bytes and journal digests, exercise mixed
accepted/rejected input and SQL rollback, and check barrier Ack order.

The bilingual overview, state-memory and cooperation figure bindings were reviewed against
`be0ebf49`: module ownership, source/epoch/sequence/TTL semantics and collaboration paths
are unchanged. Only the current evidence file digests changed; the original figure bytes,
prompts and generation revision remain unchanged.
