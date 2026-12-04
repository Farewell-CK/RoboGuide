# Deployment and operations

Declare actual topology before starting services. Zero Nodes is valid; static examples cannot create device inventory.

## Before deployment

- Separate components, process groups, Hosts and control domains. Co-process components share actual binary/host/domain identity.
- Pin binary/config/contracts, SQL/CAS/store ownership and actual TLS leaves. Credentials reference local files, never documentation values.
- Define affected components, conservative fences, RTO/RPO targets and exit evidence for each fault. Targets are not measurements.

```bash
python tools/deployment/deployment_profile.py   --profile /absolute/profile.json   --output /absolute/new-private-receipt.json
```

This inspects declarations and local files. Add `--probe` only for a profile targeting your own services; it performs read-only TLS/GET and never Registers or Executes. See the [inspector](../../tools/deployment/README.md).

## Health, write recovery and alerts

Health, readiness, metrics and semantic satisfaction are separate. After write-disabled, inspect committed views and retain original generation, budget and ownership. A recovery-admin probe validates the original writer; manually clearing SQL fences is not recovery.

Inventory exposes the local receipt times of session liveness evidence (`liveness_observed_at_ms`) and accepted health reports (`received_at_ms`). When health changes, the Controller first accepts the new classification's first heartbeat in FIFO order. It can then use the latest actual receive time in that run. The two timestamps can temporarily differ while a transition is queued.

Each `GET /readyz` checks current write authority and the write failure fence, then probes an actual SQLite write transaction. Readiness and unchanged timer transactions can reuse verification of the same commit. An external SQL commit triggers full checkpoint and journal verification. After restart, the process must make a complete commit before it can elide an unchanged timer transaction.

Prometheus/Alertmanager configuration comes from explicit endpoints/TLS/budgets. Short firing/resolved observations establish software paths, not long-term SLO or human acknowledgement. Follow the [observability contract](reference/observability-v0.1.md) and inspect queue/drop coverage.

Listeners default to 128 concurrent connections, with explicit limits from 1 to 1024. Node streams
default to 16 per connection, bounded from 1 to 128. Mission TOML and Local Provider CLI settings
declare finite transport timeouts. Excess connections fail before TLS or worker creation; permits
return only when actual handlers finish. Socket timeout never cancels committed work. Follow the
[capacity contract](../reference/implementation/listener-capacity-v0.1.md), retain original commands and reconcile readonly.

## Quiescent backup and restore

A closed recovery profile declares original Controller, Node, Request, runtime-MI, four Memory databases, Replica and content stores. All actual writer/inode leases must be acquired before source reads.

```bash
PYTHONPATH=apps/recovery-tool python -m roboguide_recovery backup   --profile /absolute/recovery-profile.json --destination /absolute/new-bundle   --command-id original-backup-id
PYTHONPATH=apps/recovery-tool python -m roboguide_recovery verify   --bundle /absolute/new-bundle --manifest-digest sha256:PINNED_MANIFEST_DIGEST
PYTHONPATH=apps/recovery-tool python -m roboguide_recovery restore   --bundle /absolute/new-bundle --manifest-digest sha256:PINNED_MANIFEST_DIGEST   --destination /absolute/new-root --command-id original-restore-id
```

These are parameter templates, not completed deployment commands. Retain the digest independently and use fresh output roots. Restore preserves Unknown, budgets, history and active-reference/CAS consistency. It starts no services or fresh use permissions. See the [original recovery guide](https://github.com/Farewell-CK/RoboGuide/blob/main/apps/recovery-tool/README.md).

## Replicas and certificates

For explicit replication, check quorum/epoch, actual member leaves and original child spawn/PID/boot/start-tick/wait journal. Leadership transfer fences the source and confirms original Controller-child exit before sending the original V3 intent. Response loss stays Unknown; read-only observation does not repeat elections.

Certificate rotation, binary/profile upgrade, cold recovery and online content recovery are separate procedures. Metadata quorum does not establish CAS or device continuity.

[Application generation upgrades](../reference/implementation/application-generation-upgrade-v0.1.md) explicitly use process v0.8, parent10 and recovery v0.25. Roll infrastructure first, then collect actual all-member support, original child waits and the complete predecessor before a separate activation. A failed application keeps the repair plane available. Observation never resends the original command; abandonment cannot undo activation, and same-schema repair refuses original/retired code. Complete recovery retains original upgrade, abort, budget and exit history without starting services.

## Incident order

Preserve logs/receipts → inspect exact identity/session/attempt → determine current write authority → check original State/Memory budgets → use formal read-only observation/reconciliation → recover after original stop/revoke and policy gates. Repeating work cannot resolve uncertain side effects.

Explicit scoped typed maps use MissionPlan v0.11, Node v0.14/config v0.15, preparation v0.3, Memory SQL v5 and recovery v0.26. Older generations cannot borrow new authority. See the [complete lifecycle](../reference/implementation/scoped-typed-map-lifecycle-v0.1.md).

## Original resource bookings

The recovery-admin view `/v1/resource-topology` separates declarations, original reservations and unavailable physical occupancy. Time expiry enters the existing whole-Group stop/revoke workflow and preserves ownership until original release gates pass. Actual OS exit and Controller stop confirmation are separate. Current wrapper v60 requires explicit recovery v0.29, which retains all previous scoped-map and upgrade requirements; original older receipts keep their versions.

## Reviewed coordination

Use the [coordination contract](../reference/implementation/execution-coordination-v0.1.md) to declare the original complete cohort before candidate output and independent Review. Receipt, terminal status, original process exit and device stopping are separate. Active v0.3 Readiness policies retain original gates through revocation and expiry; inspect plan-revisions and original stop/revoke evidence before resuming.

## Cross-domain transactions

Declare actual peers, CA/leaf/client identity files, domain grants and clock bounds before [coordinated execution](../reference/implementation/federation-coordination-v0.1.md). A lost reply remains Unknown; query the original transaction instead of creating a replacement. Root replacement fences its original dispatch epoch. Cold recovery preserves original goal/clock/intent/decision tables and starts no services. Secrets and real cross-host/physical validation remain explicit deployment responsibilities.

Replicated deployment uses closed `federation` process inputs to pass the original domain,
authorization file and optional root peer profile to the uniquely owned Controller child. Routing
selects an actual target and forwards TLS; a connection never retries a business mutation. Source
drain and a new epoch do not grant old dispatch permission. Complete independent-domain cold recovery
uses explicit v0.31: member IDs are qualified by their original profile, every complete Root map and
active nonce/Prepare/Commit/release reference is checked, and older layouts keep their actual format.
Credentials remain separate explicit mounts; restore installs no credentials and starts no service.
See the [deployment and recovery contract](reference/replicated-federation-deployment-v0.1.md).

## Online coordinated Archive

Explicit process v0.9 retains its original v0.6/v0.7 profile through `coordinated_archive_base`. A global recovery-admin first inspects `/v1/maintenance/coordinated-archive/operations`, then requests an exact cutoff under a fresh original command ID. Duplicate IDs are readonly. Observing Unknown never repeats publication, and abandonment never manufactures completion. Packages are private control metadata; Artifact-admin grants cannot read them. Parent11 and recovery v0.30 require original journals, manifests and actual qualified CAS bytes before publication. Complete restore starts no services. See the [Archive contract](../development/coordinated-content-archive-v0.1.md).

## Runtime switches and operational endpoints (`e4c03a55`)

| Operational scenario | Setting / Endpoint | Scope and evidence boundary |
| --- | --- | --- |
| **Periodic telemetry slimming** | `ROBOGUIDE_TELEMETRY_PERSISTENCE_POLICY=/path/policy.json` | Ignores declared volatile clock fields for approved schemas and persists on change or `max_persist_interval_ms`; Decision/World/SafeState remain exempt (ADR-0258) |
| **Private Node plan preflight** | `ROBOGUIDE_NODE_PREFLIGHT_CONFIGS`, `ROBOGUIDE_NODE_PREFLIGHT_PROFILE=complete-sources/v0.1` | Enables private TOML and external descriptor source digests in `/v1/missions/validate-plan` (ADR-0255/0256) |
| **Online static-Node adoption** | `POST /v1/node-identities/adopt` | Enrolls static Node certificates into lifecycle management while preserving credentials and cold-restore boundaries (ADR-0239 / [`hot-node-enrollment-v0.1.md`](reference/hot-node-enrollment-v0.1.md)) |
| **Relation views and reconciliation** | `GET /v1/missions/{id}/shared-view?context_id=...`, `POST /v1/missions/{id}/relations/{relation_id}/reconcile` | Reads Mode 3/4 shared-view freshness and clears `relation_fences` after recovery (PR #40) |
| **Safety-stop and manual settlement** | `GET /v1/executions/{id}/safety-stop`, `POST /v1/executions/{id}/safety-stop/reconcile` | Inspects independent `SafeStateObservation`; settles `Cancelled`/`Failed`/`Completed` attempts manually under admin identity (PR #17/#33/#40) |


For Mission, Group and Execution HTTP routes, encode the complete UTF-8 object ID as
one URL path segment (including literal slash, percent or question mark within the ID).
The writer checks the tenant of that exact object. Execution cancellation returns
`execution_not_found` (404) for an unknown ID, `execution_superseded` or
`execution_terminal` (409) for a stale or finished attempt, and
`execution_storage_unavailable` (503) on a persistence failure. Repeating a committed
execution cancellation returns its original 202 decision.
