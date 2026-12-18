Selective main integration retains the complete general foundation through 7fd7b2d1 and the
governance/recovery chain through 516dfdf4. Later generic Scene/physical World and Node Unknown
changes are explicitly transplanted; fixed patrol assignments, onsite arrival publishers and
photo-handoff profiles remain on their source branches. ADR-0247 preserves exact Scene definition
bytes, attributed entity/source and original freshness through Connector and Mission; observations
grant no localization, arrival or motion authority. ADR-0250 maps declared local Unknown to the
original reconciliation journal without releasing locks or redispatching Execute. Request v0.5
explicitly accepts verified-origin GroundingContext v0.4 while retaining exact draft grants and
independent approval. CI checks the independent robonix-task adapter separately; its transports are
not chat package dependencies. See selective-main-integration-plan-20261112.md for staged scope.

ADR-0244 introduces opt-in standalone Controller storage v3. Preserve exact original event bytes,
per-observation source time/epoch/sequence/TTL, original external command receipts and protected
decision evidence. Deduplicate immutable State values only; never reintroduce full duplicate State
records in reference indexes. Native SQLite readers must install verified reconstruction functions.
The v3 retention policy starts in evaluate mode (24h hot / 30d archive, 8192 rows / 4MiB per batch).
Incomplete task/Unknown/decision/backup/replica reference coverage blocks deletion; policy acceptance
alone grants no archive completion proof. Actual 24h soak and 30 restart checks precede field release;
do not weaken the authorized <=5% RSS growth gate or the 10s reported-posture observation window.
Recovery profile v0.32 must carry all v3 bodies/references/receipts, and unknown/partial generations
fail closed. The restricted verifier requires mTLS, explicit tenant and operator-authorization v0.3;
it cannot admit/cancel actions or manage registries. No field deployment or robot action is implied.
See docs/development/rg-data-governance-implementation.md for separate implementation/acceptance gates.

ADR-0243 adds explicit standalone Controller storage v2. Its one-time migration validates all
original history atomically; each append maintains Catalog recovery coverage in the same SQL
transaction. Normal v2 recovery validates protected source envelopes and coverage rather than
scrubbing old unrelated telemetry. Full-history audit remains available. Never silently rebuild a
missing v2 projection, strip its version fence, enable unnegotiated replica/export tooling, or delete
original task/Unknown evidence. Legacy streaming still validates unrelated rows. Field deployment
requires separate acceptance; tests must run with bounded resources away from the live Controller.
Controller startup streaming reuses State's original typed validation and Catalog archive
contract. catalog_recovery_events scans one consistent original prefix/tail, discards unrelated
telemetry after validation, preserves the clock floor and exact publication/adoption evidence.
Catalog collects localization evidence in the same pass; main consumes it once. Never bypass
bad unrelated rows to improve timing or claim the legacy O(history) scan has become O(1).
See docs/development/controller-startup-streaming-2026-11-09.md for measured acceptance,
the explicit standalone v2 projection, and separate still-unimplemented telemetry retention.

ADR-0242 adds online physical/feasibility publications in application/deployment_management,
using the original global recovery-admin, FIFO writer, Control digest history and SQL command
journal. New closed RegistryCommandKind values fence old writers; historical wrappers cannot
hide this authority. Physical routing is never restored from checkpoint: cold startup explicitly
supplies the latest current physical file. Feasibility retains original source documents and
startup lineage, and runtime revisions reattach their own original digest, not the current one.
Normal Mission admission/Federation Prepare resolve current publication inside the writer.
Never renew reset/preference/measurement clocks or reinterpret declarations as Node/device facts.
Run affected deployment/runtime/Control tests, workspace all-target/all-feature Clippy and
check_online_deployment_processes.py with actual current Controller/Node and a genuine prior
Controller; also retain identity-adoption and posture-goal process regression boundaries.
ADR-0242 maintenance keeps unchanged Mission/Group retries on original accepted authority,
under current authorization/exact tenant and the original writer, without new dispatch or clocks.
Published profiles share nonserialized immutable caches; cold restore validates all original
documents/receipts/lineage before installing caches. Unrelated HTTP routes never resolve them.
Run hot/completed/cold Mission replay and conflicting-plan process checks plus cache/restore tests.
ADR-0239 adds explicit recovery-admin static Node identity adoption in the existing
application/node_identity writer. Domain node_identity_adoption owns the exact original
map/explicit ownership and required v0.2 receipt. Control also checks pre-Bind reservations;
Integration validates actual current transport and cold original-map reattachment. Never infer
tenants, drop old bindings, relax MI scope or create device facts. Run affected identity/core
tests, workspace Clippy, Ruff/mypy/function docs and check_hot_node_enrollment_processes.py
with actual current Controller/Node and an archived prior Controller. The 2026-11-09 isolated
process gate passed, including hot existing-session/task preservation, new Node execution,
cold original-map restore and actual old-writer refusal; see hot-node-enrollment acceptance.
Field deployment is separate.
ADR-0241 adds a pure reported-posture goal assessor, not a deployed verifier service.
Use the existing generic Task satisfaction ingress with exact source/tenant/plan/current
attempt bindings. Capture the anchor only after local Completed/AwaitingSatisfaction;
require newer native identity and same source epoch. Unknown/stale/offline cannot satisfy
a goal. Respect the shortest native stale_ms, RG ceiling and Controller TTL; a publisher
must additionally budget publication delay. No action/retry or stop authority is created.
The private posture_goal_process_gate.py validates software only; preserve historical field
execution-report lifecycles and do not claim physical or production goal verification.
The maintenance merge of d247e03c reserves 0241 for that goal profile and keeps posture State
at 0240 and identity adoption at 0239. Its merged 86 tests/54 subtests and 17 actual private
process checks passed with the current hot-adoption Controller/Node. No field deployment.
The 2026-11-09 field issue/branch audit is docs/development/rg-experiment-maintenance.md.
ThinkPad main was clean; deployed lab sources are separate from that Git checkout. Preserve
the primary Windows worktree's uncommitted phone probe. The three hot-enrollment gaps in
that ledger have independent statuses; all three are software-accepted, field deployment separate.
The maintenance branch merges delegation@89dca456's five historical mobile documentation
commits, with a current-contract note. It does not include the primary checkout's phone probe
or constitute Android acceptance; main and field deployments have not been changed.
The same maintenance line also integrates dog2-origin-memory-grounding@1cec0b46,
retaining both parent histories. Resolve the duplicate posture ADR as 0240 while identity
adoption keeps 0239. Merge acceptance is docs/development/branch-merge-acceptance-20261109.md.
Planner/Reviewer/Repairer tests compare original UTF-8 bytes just like the frozen production
asset reader; do not normalize production Prompt bytes or weaken provider identity checks.
ADR-0240 adds opt-in --chassis-state in the existing combined Connector. It samples only the
fixed Robonix chassis/state tool through Atlas/MCP, closes its own session/channel and adds
cached chassis evidence to the existing robot-state export. Central posture inspection GETs
only authenticated Controller State/inventory and refuses expired/unknown/foreign evidence.
The combined Connector's robonix_task/observation_workers.py isolates chassis sampling from
slow sensor probes in the same process: chassis waits 1s after each sample, sensors retain 3s.
Join both serial source workers before closing their transports; never extend TTL to hide delays.
Retain the source's shorter stale_ms through Controller retention; evidence output uses a
new file and unavailable exits 2. Merge review regression reproduces both original failures.
Do not replace Robonix posture logic with joint-angle inference or infer damping/remote state.
63 integration tests, strict package mypy, Ruff and function docs pass. The dog2 field check
read standing via an earlier readonly Task, then down via the new State source; do not infer
who changed its posture. Real Connector-stop expiry/refusal/recovery passed with 33 runs/569
events unchanged; no extra Node, adapter process or Pilot task was needed for state polling.
The reader is diagnostic; no universal Controller posture admission rule or MI World schema
is added. For this experiment the operator approval flow explicitly calls the RG reader.
The new real MI stand Mission mission-eb543d2500dd4bfb900fa15ddc9f271a completed through
Pilot with state/one stand/state, fresh standing and user-confirmed stable standing. A separately
authorized structured down Mission dog2-down-after-mi-stand-20261109T031448Z called down once,
returned down/unknown then fresh standing; the user saw one in-place stepping motion and no
lie-down. Pilot marked the stop/report branch done and RG Completed under execution-report.
Preserve that lifecycle but report the down physical goal as not achieved. State reads alone
do not install a Controller goal verifier. No down retry is authorized by this observation.
Final ownership/Unknown are zero; native history is 36 runs/641 events with original 32/555 intact.
ADR-0238 keeps RG selection, identity/tenant authorization, approval and dispatch out of
Local EAIOS execution objectives. Planner/Reviewer/Repairer and experiment catalog metadata
retain all local goals/action limits, without making Pilot prove cluster uniqueness or match
its local name to an RG alias. Never strip generated text in the adapter or weaken participant
scope. Run catalog, Requests, Planner and Review regressions and a new real MI Request.
Real MI initially met a pre-admission 503: the operator profile was scoped but Nodes used static
certificate mapping. The original Request remains fenced, with no Mission/admission/attempt.
The existing field certificate bindings were software-gated against a copied actual Controller,
then bootstrapped into rg-field-thinkpad-20261109, tenant local. Existing 41 Missions already had
local ownership; zero migrations were needed. Original attempts and leafs remain; no Node or
Robonix restart was issued. This is lifecycle software authority, not hardware attestation.
The next MI Task was Failed because Pilot could not prove RG identity/uniqueness; its original
native record contains no plan. Retain both failures; only a new Request may test the boundary fix.
The final actual MI Request request-0a6d8da23fa74c05a8e411b4e62aaf27 passed Review/approval
after a new dialogue fixed Interpreter participant scope. Its Mission bb7896922a4f4fdebb478c6a682cf17d
dispatched only to dog2, with one native stand. Native returned standing/unknown, then fresh down
at 82 percent; the user confirmed no stand-up. Pilot and RG correctly Failed, allocations and
Unknown are zero, no motion retry. Full MI transport is exercised, physical standing failed.
Do not relabel an earlier conditional Completed/read-only branch as standing success. User's
confirmed onsite facts belong to this one stand experiment; do not invent future confirmations.
ADR-0237 separates host enrollment from Local EAIOS and chassis readiness. The optional
host GET in the existing combined Connector uses a normal two-role Task and typed Compute
pools; no new adapter process or Pilot submission is involved. Use unique Node leaf keys,
IDs and fresh storage when recovering a copied deployment. Static mTLS trust is not the
dynamic identity lifecycle or a physical attestation. Run host/adapter unittests, strict
package mypy, Ruff, function docs and the isolated two-Node host_process_gate.py.
The 2026-11-09 field host Task completed on distinct dog1/dog2 Nodes, with fresh State,
zero Unknown/allocations and unchanged original native journals. Both RG services are
enabled with linger; dog1 Node restart/rejoin is separately checked. Chassis were off by
operator report; no motion, MI planning or two-robot physical collaboration was tested.
After chassis power-on, the separate dog2-poweron-read-20261109T014552Z Mission completed
through RG and Robonix Pilot with one chassis/state call: down, 97 percent, fresh source.
Original 28/492 journal rows were preserved; one new run and 13 events were added. Slot and
Unknown are zero. MI/static World and movement were not validated. User excluded dog1
repair; do not investigate, modify or restart dog1 without later explicit authorization.
ADR-0231 defines opt-in Local EAIOS task delegation and device-provider integration.
ADR-0235 adds an opt-in reported-origin capture operation in the existing combined Connector.
Normal Task/resource admission owns capture; original attempts freeze immutable local evidence.
Only explicitly global records enter existing Node provider/Artifact publication. MI defaults to
metadata; admitted origins require exact bytes/hash/size and original Task provenance, frozen in
grounding v0.4. Older snapshot readers refuse this generation. Never claim current localization,
typed map publication, private request-Memory support or motion permission from an origin.
Run origin/adapter tests, Mission grounding/requests, strict Linux mypy, Ruff and function docs.
Initial field scope is capture/publication/grounding and approved-plan holding, with zero motion.
The origin gate passes with real isolated Controller/Node/CAS and a synthetic readonly source.
76 related Mission and 56 integration tests pass; full Mission retains one baseline-reproduced
certificate-rotation 404. Thor2 went offline before deployment: no field origin capture, real
model planning or movement was performed. Keep this explicit in the origin acceptance note.
ADR-0234 adds Mapping response-age metadata in the existing combined Connector and a Controller-only
reported-position reader in robonix_task.position. It uses only authenticated State/inventory GETs,
retains nested/source freshness gaps and grants no motion, localization, Memory or MI authority.
Run integration unittests, Ruff, strict package mypy and function-doc checks. Field checks create
zero new native tasks; unavailable or mismatched data must never become an invented current pose.
The 2026-11-06 field check passed live Controller-only inspection, wrong-map refusal and actual
Node-stop expiry/recovery. Native history stayed 28 runs/492 events. The current World query is
empty; MI world/schema admission and origin Memory remain unimplemented for this deployment.
Reported Mapping response freshness never proves original localization quality or a shared frame.
ADR-0232 adds cancel-only task settlement in application/safety_stop/settlement and the existing
Robonix facade. Explicit no-effects State v0.4 and execution-safety v0.2 never grant physical stop,
resume or handoff authority. Administrator reconciliation retains original history and clocks.
Manual reconciliation accepts the cancelling Mission's current Cancelled or Failed attempt;
retain the original Failed status through settlement and cold restore. Automatic no-effects
settlement still requires Cancelled; a terminal failure alone never releases a safety hold.
New nested closed settlement fields fence prior writers; historical wrapper downgrades refuse.
Run task-settlement/Node/Domain tests, workspace Clippy and the real-process gate with a frozen
prior Controller. The gate owns only isolated loopback software processes and private test SQL.
The 2026-11-05 field trial deployed 8fd00c4d, formally settled the original no-effects hold,
and passed three native planning cancellations, a read-only task and service restart retention.
See its acceptance note. Motion cancellation and physical stopping remain unverified.
The same-day authorized stand recheck failed: the user observed stand then down; native stand
returned standing/unknown and Pilot left its task in progress. RG retains the original Unknown,
ManualEscalation and resource ownership. See the separate stand acceptance; never replay or erase it.
ADR-0233 adds explicit offline Local EAIOS administrator cancellation closure under the journal OS
lock, exact original row/event digest and actual local principal. Keep native bytes and old state;
v2 fences old writers and validates all receipts on restore. Never export no-effects or device-stop
proof from this decision. Controller cancellation settlement remains independent and authenticated.
On the afternoon dog2 boot, both exact attempts were formally settled with this local tool and
the existing Controller mTLS administrator route. Original events/clocks remain; allocations and
Unknown are zero. The one new stand retry produced zero plans because native VLM returned HTTP
401 API_KEY_DISABLED. User then restored credentials: one RG read completed and one authorized
stand failed with fresh down posture; the user saw no stand-up. Native Task failed, RG received
Failed and released resources normally, without cancellation or manual settlement. No actuator
retry is implicit. See the separate model-restored stand acceptance; device cause is unconfirmed.
The separately authorized 15:07 stand recheck completed: one native stand, fresh standing state,
original Task done, RG Completed and zero allocations/Unknown. No RG code changed for that recheck.
The user subsequently confirmed stable standing onsite. Keep the earlier failures and a transient
readiness 503; the exact device cause remains unprovided. See the stand-recheck-success acceptance.
The next P1 field batch passed one stand/down pair with onsite confirmation, readonly hold-down,
Mission duplicate/conflict and two readonly Missions serialized on the original task slot. This
does not revalidate Node attempt transport replay. See the P1 acceptance and motion-stop gap.
Readiness now waits in the original FIFO application writer before inspecting committed authority;
keep real storage/quorum/epoch and write-failure refusal. Its real HTTP batch regression reproduces
the old false 503, while disabled authority stays unavailable. No protocol or physical scope changes.
The readiness release 2d6a043c is deployed with exact selected-history retention. One explicitly
authorized supervised company-entrance arrival completed through RG and Robonix, with onsite
confirmation. This does not establish motion cancellation, link-loss recovery or handoff. RG sends
task goals and tracks results; local navigation and safety remain Robonix owned.
The subsequent return was interrupted by battery loss. Its exact cancelled Unknown was formally
closed after the user reported battery replacement and separately authorized a new return. That
new Mission dog2-return-after-battery-20261105T090824Z timed out while native planning; its scoped
abort only reported stop requested. That hold was retained until the next explicit stand/return
authorization and formal exact cancellation closure after an actual zero-active-plans observation.
The new stand, return and separately authorized down Missions completed, with onsite return
confirmation, fresh standing/down and zero remaining allocations/Unknown. Preserve the return's
three native navigation calls and its done-versus-arrival result discrepancy: Native Task done and
RG Completed do not independently prove the delegated physical goal. See the stand-then-return
acceptance. Never replay or relabel the earlier failed/cancelled returns as successes.
The real-task pipeline note traces 17 original Controller events and exact Node/native identities.
This field batch used the structured MissionPlan HTTP entry, not Mission Intelligence. Its three
single-Task independent Missions were externally sequenced; do not claim an RG multi-Task DAG,
SequentialHandoff, spatial route reservation or automatic arrival verification was exercised.
Late cancellation terminals retain their original ingress time and stop deadline. Expire only the
affected purpose to manual handling; ordinary late results must not disable the shared writer.
Physical trials validate RG's task, resource, execution and recovery behavior. Both integration
forms use the existing Node authority boundaries; local primitives remain Local EAIOS owned.
`integrations/robonix-task` owns the Robonix-side protocol facade and its durable native identities.
An opt-in deployment catalog and ordinary Node workflow completed one real dog2 stand task.
Keep local motion/result decisions in Robonix and preserve unknown execution ownership.
Motion cancellation, native restart lookup and multi-participant acceptance remain pending.
The P0-P3 dog2 trial found missing operation-owned safety exports: native cancellation can be
terminal while Controller retains ManualEscalation. Preserve unresolved holds and original clocks;
declaration updates cannot retroactively prove stopping. Formal settlement retains original history.
Known-handle status reads continue with bounded backoff after the Unknown fence, never Execute.
Run its real-loopback unittest suite, Ruff and function-doc checks; run Catalog tests on Linux.
The rejected-dispatch maintenance example uses the existing locked journal and exact operator
attestation after independently established no-dispatch evidence. Run its Rust tests and Clippy.

ADR-0255 adds opt-in `mission.provider_plan_profile = "host-objective-v1"`.
The Provider draft must carry its exact profile and omit mission.objective; MI assembles that
field only from this invocation's frozen GroundedIntent. All model writers share the same
boundary and full canonical/Catalog/goal/Review/Control gates. Legacy echo remains default;
model-supplied goals are never overwritten. Bounded raw/assembled/intent provenance retains
explicit truncation. The versioned profile Prompt is `mission/prompts/v0/host-objective.md`;
`tools/e2-generic/mission-dag-host-objective-gpt-6.1-sol.toml` is the opt-in example.
See `docs/development/mi-host-objective-v0.1.md` for branch validation.

ADR-0221 verifies retired local Controller projections against exact completed private Archive
packages in the same uniquely paired parent/member Root when protected/tail coverage has moved.
Original authority, qualified owner/hash/size, complete package checks, conflicting-prefix refusal
and original event/byte scan bounds remain. Missing, corrupt, other-member or pending evidence
never grants coverage. The maintained recovery-only continuation requires actual online success
and drained original supervisors, preserves failed source receipts and creates zero Nodes/workers;
new backup/verify/restore and actual restored leaders independently establish cold software facts.
No schema, original outcome/budget or physical authority changes. See ADR-0221.

Archive retirement/reclamation receives the selected recovery profile schema through every
readonly source/archive/Artifact lease and storage validation. It does not reinterpret a current
Federation v0.29+ store as v0.14; an explicitly downgraded old profile still refuses before any
writer or CAS effect. The maintained private-recipient gate projects only genuinely old inputs and
retains current writer/application schema evidence.

The replica cold checker selects the active application generation from fully validated original
upgrade authority receipts, never a nonexistent top-level target or the selected executable. Current
genuine v55-to-v60 rolling upgrade and original v0.29 three-leader cold recovery pass with parent10/
Root8 preserved. Producer compaction observes actual leader changes: an already current target
compacts directly, while only a distinct target receives a transfer; no receipt is invented.

ADR-0220 adds optional actual unchanged reported-health data to Integration's exact current-session
receive evidence. Each health transition must be consumed in FIFO order before its new run can refresh health. Control separately
checks accepted liveness, identity/session/lease, sequence and actual receive time under the original
writer; liveness-only input and replay never refresh health. Only same-class older FIFO heartbeats
within the accepted original health interval retain ACK/events without regressing State. Other old or
changed data keeps original refusal. Fact ingestion, Timer and Federation use the existing authority and durable
Commit; no Node/checkpoint/event format or physical proof changes. See ADR-0220.

ADR-0219 adds explicit peer profile v0.3 and original stop-only GET observation. Root admission
freezes the profile/declaration and mandatory complete origins; older transactions retain unavailable
origin and acquire no new scope. First stopping anchors independent GET and unchanged 30-second
cleanup to the same actual kernel start. After cleanup expiry only observe-stop GET runs, bounded
by its original scope and sixteen observations, never POST replay or renewed effect authority.
Exact original peer stop/resource proofs may close progress while original abort Unknown remains.
Recovery validates origins, profile, clocks and child bounds; genuine v0.2 must refuse v0.3 before
any Node. Current Node/wrapper/physical authority is unchanged. See ADR-0219 and its actual gate.

ADR-0218 keeps original Federation receive clocks/budgets immutable and samples Control decision
time only after acquiring the original writer and current candidate. A queued request cannot authorize
using a stale receive-time sample after current evidence or leases expire. Prepare, current Commit/release bindings
and stop/abort retain normal Control gates. Actual original command 4xx enters stop-only
reconciliation, never absence-of-effects proof, invented stopped/decision or POST replay.
Readonly scheduling hints skip empty barrier/backoff/expired-cleanup SQL turns only; actual
work, source/permission changes and first expiry retain the original writer and all final checks.
No persisted format changes. Actual independent-domain HA acceptance remains mandatory.

ADR-0217 adds explicit Federation peer profile v0.2 with mandatory
`budget_scope=intent-publication-and-peer-io` and an original 100–30,000 ms request bound.
Legacy v0.1 retains 100–10,000 ms and cannot carry the new field. SQL intent publication consumes
the same original kernel budget as actual peer I/O; upgrade never renews existing intents,
transaction clocks or Unknown. Profile downgrade refuses. The closed required field fences old
application decoders; the genuine prior supervisor must reject actual new deployment inputs with
unchanged original storage before any Node starts. Recovery validates both exact nested generations.
No wrapper, Node or physical authority changes. See `0217-explicit-federation-request-budget.md`.

ADR-0216 reuses only a successful `read_view` data frame on the same private SQLite connection.
Actual total_changes/data_version/schema_version/user_version/journal mode are sampled before and
after reuse; transactions, rollback, foreign writes, DDL and errors invalidate it. Fresh reads use
an actual SQL snapshot. Original source initialization checks and all live TLS/PID/membership/
epoch/quorum/byte/budget checks remain independent. No format, authority or persisted proof changes.

ADR-0215 keeps the same application writer/Commit/authorization boundaries with FIFO original
arrival tickets, so repeated timer/Node producers cannot overtake queued commands. A panic poisons
all later arrivals; ticket exhaustion refuses, and guards remain non-Send. Tickets are process-local
ordering only, never checkpointed permission. Replica/Federation TCP_NODELAY changes packet timing,
not original quorum, frame, TLS, hash, deadline or Unknown rules. Federation outgoing work retains its
SQL-admitted kernel budget through intent publication and refuses expired work before peer I/O.
See `docs/decisions/0215-fair-application-writer.md`; actual software acceptance remains required.

ADR-0214 wires original Federation into replicated children through closed process `federation`
inputs, owned by supervisor `federation_inputs`. Initial actual JSON bytes enter the common policy;
raw inherited variables cannot bypass it. Application v60 retains all original business authority.
Explicit recovery v0.31 qualifies member IDs by original profile, requires every exact committed
Root map, and joins active original domain/nonce/Prepare/Commit/release evidence in one bundle.
Application generation and declared physical layout remain independent; no implicit Root upgrade
or credential deployment follows. `check_federation_ha_processes.py` and
`federation_ha_recovery_processes.py` own the actual independent-domain process acceptance. See
`docs/development/replicated-federation-deployment-v0.1.md`. HA16 passed its actual complete
two-domain chain; software, single-host, devices and long-term SLO remain distinct. Current full
CI and exact main/source SHA are independent delivery gates in the nonrelease acceptance matrix.

ADR-0213 owns explicit listener capacity in Integration `listener_capacity`, Mission HTTP and
the independently deployable Memory/Spatial/Robonix local adapters. Actual permits precede TLS or
worker creation and remain until handling ends; transport timeout never cancels committed work.
Fixed metrics and native monitoring rules confer no business authority. Defaults remain 128,
explicit ranges are 1–1024, and Node streams have a separate 1–128 bound. Maintained real-process
gates are `check_listener_capacity_processes.py`, `check_spatial_capacity_processes.py` and
`check_default_listener_processes.py`; no device or Node inventory is synthesized. See
`docs/development/listener-capacity-v0.1.md` and the 2026-10-26 acceptance. These internal transport
changes do not change application, Node, Memory, Plan or recovery generations.

ADR-0212 owns coordinated original-content Archive in State `coordinated_archive`, Replica
`content_archive`/`archive_parent` and the application CAS/Operator adapters. Explicit process v0.9
retains its original v0.6/v0.7 base; parent11 fences old writers even before the first operation.
Pending intent commits before actual CAS publication; complete-content v4 alone may advance the
exact floor while preserving checkpoint, commands, origins, protected Catalog and Unknown.
Journal v0.3/projection v0.2/recovery v0.30 retain original clocks and exact qualified package bytes.
Packages are private control metadata, never normal Artifact/Memory content. Duplicate originals
remain readonly across source-owner changes; explicit abandonment never converts Unknown to success.
The actual zero-Node runnable gate gains `--coordinated-archive --archive-sql-fault`; online,
SQL/Unknown, actual producer GC, purged Snapshot/learner/joint and final three-leader cold acceptance
pass under retained original evidence. Node/Plan/Memory/event contracts retain their original meaning. No storage or
process proof establishes devices, physical stopping, cross-host continuity or long-term SLO.

ADR-0211 owns resource-bearing Federation in application `federation/execution`, root `coordinator`
and bounded pinned-mTLS `transport`. Normal Control Prepare retains the complete initial local cohort;
all original Commit proofs precede release, and actual writer epochs/kernel budgets fence restart.
Outgoing SQL intent precedes I/O; response loss reconciles readonly without replacing Unknown.
Independent local/global goal progress uses the common original-goal ingress without inventing a
revision policy. Wrapper v60/recovery v0.29 retain mandatory probe, clock, goal and decision tables.
New execution identities encode JSON types and exact float bits; legacy participant v0.2 keeps its
original identity. `check_federation_execution_processes.py` owns actual CPU/TLS/SQL acceptance.
No software service, certificate or wait establishes devices, physical safety or cross-host evidence.

ADR-0210 owns reviewed execution coordination in Domain `execution_coordination`, Control's exact
preemption conflict view, application `plan_revision/coordination` and `hazards`. Explicit revision
v0.6 freezes the original complete cohort and purpose before output/claim/Review. Running preemption
requires actual normal beneficiary admission in the same switch transaction; otherwise rollback
retains original stopped ownership. Device coordination requires original reviewed Memory context;
handoff/regrasp additionally requires actual device assurance. Registry v0.3 active Readiness gates
retain original source/session/TTL/conflict checks and complete stop/revoke. Wrapper v59/recovery
v0.28 fence new authority; Node/Plan/Memory/event contracts retain their meaning. The maintained real
CPU/cohort/file-integrity and cold-recovery gate is `check_execution_coordination_processes.py`.
Hardware and cross-host evidence remain separate; no software process wait proves device stopping.

ADR-0209 owns explicit resource-topology v0.1 in Domain/Control `resource_topology`, the original
reservation and immutable scheduling snapshot. Actual Node/resource IDs are deployment inputs;
integer geometry, exact frame/anchor, clearance and local Controller openings create no inventory
or physical observation. Complete normal/Group/recovery batches recheck cross-ID intersections
before quota/events. Original declaration/window and policy history persist in wrapper v58 and
explicit recovery v0.27. Canonical MissionPlan remains unchanged; explicit deployment booking
budgets use the existing duration port, anchored to original Mission acceptance without renewal.
Bind/Rebind/outbox and the application timer preserve stop/revoke/release boundaries. The maintained
actual software CPU gate is `check_state_verifier_processes.py --resource-calendar`; it includes
active/cold recovery and genuine old-writer refusal. Local software acceptance passed;
software declarations/waits never prove devices, physical space exclusion or hard realtime.

ADR-0208 implements the scoped typed-map lifecycle across Domain/Control, application
`scoped_maps`, Memory preparation v0.3, Group handoff v0.3 and runtime revision v0.5.
MissionPlan v0.11 requests semantic `source_contract=scoped_typed_map`; actual Node Contract
v0.14/config v0.15/wire catalog v0.17 and provider availability v0.2 are explicitly negotiated.
Original typed production, frame, anchor and bytes remain distinct from receiving scope and use.
Controller v57, Node journal v15, opted-in Memory SQL v5 and explicit recovery v0.26 retain
previous histories while fencing older writers. SQL v5 includes the original Snapshot authority;
`--enable-scoped-typed-maps` opts into it. Complete retained ancestry and original Catalog roots
are checked without demanding deleted released bytes. Maintained whole-module gates add
`check_spatial_node_processes.py --typed-revision scoped-lifecycle` and
`check_scoped_map_recovery_processes.py`. Manual and automatic-MI retained-storage cases, complete v0.26 SQL/CAS recovery, genuine
old-writer refusal and original local GC pass actual acceptance. Software workers/maps never establish device stopping, localization or physical continuity.

ADR-0207 implements explicit original-profile application generation upgrade under process v0.8,
parent storage v10 and recovery v0.25. `upgrades.rs` owns immutable authority/local original clocks
and process-prefix/wait joins; `upgrade_network.rs` collects actual all-member TLS/binary support
and original drains before quorum activation. Finite v53-v56 reading grants no old/new write
permission. Supervisor verifies bounded actual retained binaries, preserves original base policy,
and keeps infrastructure available after one unexpected application failure per epoch/generation.
Same-schema repair forbids original/retired code; exact activated bytes and frozen predecessor gate
startup migration. Snapshot never imports/erases local stop authority. Native upgrade, actual failed
source patch with SQL failure/explicit abandonment, Unknown restart and full v0.25 three-leader cold
recovery passed with zero embodied Nodes/devices/models/simulators. Maintained gates are
`check_application_upgrade_processes.py`, `check_application_patch_processes.py --abort-before-patch`,
`check_application_upgrade_reconciliation_processes.py` and existing complete-content recovery.
Global Archive/reference, typed lifecycle and remaining B-F requirements still apply; no software
process wait establishes device stopping, cross-host continuity or SoftwareComplete.

ADR-0206's quantitative Compute module is implemented and actual process acceptance passed.
Typed allocation is owned by Domain resource grants, Control's `resource_allocations`
and `capacity_calendar`, and Node Engine admission. Context envelopes come from the original
MissionPlan v0.10. Node config v0.14 / Contract v0.13 and wire v0.16 negotiate the new fields;
Controller v56, Node journal v14 and explicit recovery v0.24 fence older writers. Original live and
Unknown borrowers retain capacity. The maintained `check_state_verifier_processes.py
--quantitative-resources` runs one actual software Node, three owned CPU computations and independent
verifiers, exact Controller/Node restart, active-grant recovery and optional old-binary refusal.
Recovery v0.24 explicitly accepts standalone v56 only after checking actual non-Replica authority;
declared Replica deployments retain every original paired Root. No device or physical facts follow.
Complete time/space commitments, other supported local enforcement and remaining stages still apply.

# Repository Guidelines

ADR-0205 adds explicit decision-policy registry v0.2 current-session State scheduling costs,
shared by normal and recovery selection. Original source/units/unknown/policy audit survives
restart; costs never grant eligibility, allocation or device facts. The local provider exposes
actual host load and null unsupported metrics. The actual maintained file gate gains
`--scheduling-costs`; divisible allocation and complete time/space work remain required.
Control also rechecks exact selected resource capacity at Bind/Rebind/readiness and original
retained demand on Node registration/update. Alternative adequate IDs cannot lend capacity;
rejection retains ownership and original quotas. No public/checkpoint generation changes apply.

ADR-0204 changes only the default advertised Node heartbeat/health sampling interval to 1,000 ms.
The independent five-second Control status TTL and fifteen-second lease remain unchanged; explicit
deployment overrides retain their meaning. Old stale/Unknown/import budgets are never renewed.

ADR-0203 adds explicit runtime revision v0.4 complete typed-map declarations. Actual Catalog and
source-Group preparation must agree; original typed source policy, target Read/Import and full Review
precede the unchanged original stop/revoke/CAS/Control gates. Production and consuming Missions
remain separate immutable provenance. Wrapper v55 fences older writers, retaining original v54
Federation and v0.3 receipts. The scoped child is generic Spatial Memory, not a new map/localization
or device fact. The native entry is `check_spatial_node_processes.py --typed-revision` with the actual
mTLS/map consumer; complete lifecycle/recovery and other non-release work remain mandatory.

ADR-0198 is accepted and implemented. Before Raft startup, inspect actual committed-but-unapplied
Log inputs under original parent/Root ownership and refuse promptly when original receipts/bytes
are missing. Closed local inspection/repair opens existing parent9/Root8 only, binds exact original
Log/input/entry digest and actual Artifact owner, and delegates to the original copy journal.
Stable repair IDs exclude retry/current epoch; original Unknown and clocks stay. This grants
placement only, never semantic use or device stopping; no implicit source/parent creation.

ADR-0199 preserves complete `MapArtifactManifest` provenance through Group handoff. Typed-map
handoff requests use schema v0.2, retain the original frame/anchor/provider/lineage beside the
generic child projection, and recheck the typed policy on retry and restore. Generic v0.1 handoffs
remain unchanged; a projection cannot relabel a typed map. This preserves metadata authority only,
not active-map selection, localization, device stopping or physical continuity.

ADR-0200 binds new generic and typed-map replica evidence to the exact consumer `TaskRef` and
physical `execution_id` from the canonical Memory import. Controller admission rejects missing or
changed provenance for prepared imports; event codec v33 and State/Catalog snapshots retain it.
Legacy events decode with unavailable provenance and never infer ownership from Node/provider.
This improves reference/recovery auditability only and grants no new import, stop or physical
continuity authority.

ADR-0197 passes actual producer/GC/restart and three-leader cold acceptance. Compose actual retired-upload Log/View/Snapshot/stream/reader
retention with final member-local Root CAS GC using original mTLS parents, actual publication/purge
and original scope/process observations. The closed OS-admin maintenance path may delegate only an
exact original reader ID to existing actual process-end retirement; it never accepts an asserted
stop or expiry as proof. Explicit restore bindings remain mandatory. Preserve all original rows,
Unknown, clocks and current required bytes; local unlink grants no global erasure or device fact.
Raft prefix deletion/pointer Commit ACK precedes bounded coalesced owned Root cleanup. Only original
Log sources below the monotonically durable cut may retire from that frozen actual parent proof;
the parent mutex is released before Root writes. Other kinds/truncation retain their original path.
Maintenance waits for actual cleanup under its first budget; errors keep pins and Unknown. A real
Root-exclusive SQL regression proves metadata ACK independence and retained failure evidence.

ADR-0196 is implemented and actual process/cold recovery acceptance passed. Only exact original-connection managed reader
transactions may extend the prior complete Root validation witness: original SQL headers, exact
write delta and actual complete reader/pin/head rows must agree through Commit and readonly
verification. Failures/external writes/DDL/reopen cannot borrow it. All fresh byte/identity/current
permission/original-budget/GC checks and durable Unknown remain; no new contract or device fact.
Actual old-history/trigger/SQL-failure regressions, complete runnable takeover/release and three
restored leaders pass. Independent original SQL/anchor and current required CAS hashes agree.

ADR-0195 implements explicit original archived-source initialization and actual process acceptance.
Only an empty application may admit the complete original source, hot tail, Archive/Catalog and
command evidence through application-initialization/v0.1 / application-snapshot/v0.1. Generic
incremental validation stays strict. Parent9/explicit startup/recovery v0.23 must fence old entry
points before new authority; all original local histories, clocks and Unknown remain. No fabricated
prefix events, imaginary predecessor, Node inventory or physical facts are permitted.
Original listener TLS/profile file bytes remain policy-bound. Complete recovery declares original
Archive/source stores and validates exact repeated projections only within one actual Replica profile.
Network consensus reads use fresh original-inode committed WAL snapshots; identical durable vote/
committed saves avoid the application mutex, while changed values retain FULL writer ordering.
Candidate/read/supervisor work retains original leases/capacity off async network workers. Native
SIGKILL/Unknown/Log/Snapshot, runnable TLS/recovery/release and three-leader cold reads pass; remaining
global producer/Archive coverage, upgrade and non-release requirements are not waived.

ADR-0194 defines explicit Root8 private staging reclamation beside unchanged Root7 CAS tombstones.
Only typed original copy/stream IDs with exact released completion/end or retained retirement can
admit cleanup. Frozen original source/release digests and actual current file identity precede
payload open/unlink; normalized item outcomes preserve partial progress and Unknown without replay.
Only the retired private name is removed. Owners are content_store/staging_gc.rs, copy/streams and
the explicit maintenance/recovery gates. Process v0.6 and recovery v0.22 explicitly select it; new
bundles retain only the empty private staging directory. Correctly hashed declared private payloads
refuse verify/restore before publication. The maintained staging/recovery process gates preserve
original SQL/Unknown and observe all three actual restored leaders with zero embodied Nodes. No
Node/checkpoint/wire generation or device/global-erasure authority is implied.

ADR-0193 retains normal original-vote/committed-Snapshot-cut Append heartbeats through actual
content preparation and metadata delivery. Actual higher votes return upstream without claiming
Snapshot completion; prefix conflict grants no catch-up. Explicit Root6/Root7 source chunks have
a bounded 10-second wait under the original 15-second transfer clock. Old generations retain their
original metadata behavior; actual blocking work/Unknown stay after cancellation. The maintained
Snapshot process gate uses a real kernel file lease and durable vote observations beyond election
timeout, creating zero Node/device facts.

ADR-0192 admits network-content voter changes only after the actual old complete quorum and every
new voter's exact mTLS/Root/metadata/bytes satisfy the frozen accepted target and proposed majority.
Content Commit and member transitions share an owned local gate through actual Raft completion;
caller cancellation/expiry never releases pending effects. Original clocks, source/trust checks and
Unknown remain. Empty application bootstrap and metadata-only profiles retain their meaning.
Original caller epoch, actual member writer and captured TLS witness follow queued owned work;
stale epochs refuse before effects, and original chain/leaf permission is rechecked under current trust.
Owners are network_membership.rs and network_content_membership_processes.py; the native gate is
check_network_content_processes.py --learner-joint. No Node/device or physical fact follows.

ADR-0191 returns actual durable metadata Append ACK before the separate retained-content task.
One original Root admission guard follows the owned task and every actual blocking job through
cancellation. Original sender/Log/clock/current checks and Unknown stay; complete byte/apply/
application/readiness gates remain. The actual counterexample/fixed recovery use the same pinned
bundle and new roots, with no Node/device or physical-continuity facts.

ADR-0190 introduces explicit Root7 GC intent/tombstone SQL and mandatory inventories before unlink.
Exact original stream-retirement rows/heads atomically retain actual worker close or original
process-end observations before releasing only that pin. Original receipt/Unknown and budgets stay.
Only completely inactive original references permit admission; live and Unknown pins remain blockers.
Irreversible qualified-key tombstones fence future copy/stream/producer/read acquisition. Original
Unknown and budgets survive errors/restarts; same-ID calls observe only. Explicit process v0.5 and
recovery v0.21 select the new generation. Actual CLI, interrupted effects, drained upgrades and
same-bundle three-leader cold recovery passed; original GC/retirement rows stay exact. No Node,
device, global GC or SoftwareComplete evidence follows from local unlink.

# ADR-0188 adds explicit Root6 Snapshot receive prerequisites under an independent content journal.
# A real source/receiver mTLS path records the original SnapshotMeta, payload digest, qualified
# inputs, receiver budget and independent pins before byte work. Same-Root CAS bytes are verified
# before `ready`; parent Snapshot publication and `retirement` are separate. Root6 may retain an
# initially empty learner's content prerequisite without granting application or voter authority.
# Recovery v0.20 preserves Root6 rows, heads, pins, Unknown and explicit original/restored backing;
# older Root4/Root5 entry points refuse Root6. The native gate is
# `check_network_content_processes.py --snapshot-catchup`. This remains software content
# continuity only: it creates zero Nodes/devices/models/simulators and proves no physical continuity.

# ADR-0189 adds the readonly `ReplicaReadiness` projection. It separates actual OpenRaft role,
# metadata quorum/positions and same-voter content readiness; a live process, follower or learner
# never becomes content-ready by label. Producer retirement still uses its original reconciliation
# intent/pin authority and keeps Unknown until actual source/process/reference evidence permits it.
# The projection creates no authority, Node/device fact or physical readiness claim.

ADR-0187 adds separate retained-Log describe/request/push commands, not a widening of ordinary
committed routing. Actual source Commit/Log/original producer and receiver durable Log/producer
precede Ready/source reads. Historical target revision is the frozen source observation; its
candidate fields describe that exact retained Log. Per-chunk Log/epoch/membership/Root/TLS and
original clocks remain live; callbacks never reacquire their own held Root mutex. Bounded Root
work capacity follows actual blocking tasks through cancellation. Original IDs exclude retry and
epoch, so old Unknown cannot be replaced. Actual consensus-only prefixes are committed before
following content waits, retaining each original command's atomicity and original queue budget.
This slice requires identical applied membership; learner/joint, Snapshot, GC/upgrade and full
non-release work remain mandatory. Gate: check_network_content_processes.py --historical-log-catchup.

ADR-0184 adds explicit complete parent8/Root4 recovery v0.19 and restored Root5 backing history.
All paired original writers/inodes, current membership owners, mandatory operation/reference heads,
exact qualified bytes and original recovery closes are checked before publication. Source logical
identities, operation rows, Unknown and clocks remain unchanged. Explicit process v0.3 pins the new
binding; old open refuses. Historical parent producer provenance maps only through the complete
pinned chain to the actual current parent descriptor. New stream workers freeze actual restored
backing, separately from original receiver provenance. Restore never starts services or renews old
permissions. Owners are content_store/restore.rs, recovery replica_content{,_bundle}.py and
check_replica_content_recovery_processes.py. Actual second restore/three-leader acceptance passed; no Node/device,
online catchup, physical continuity, SLO or SoftwareComplete claim follows from a bundle.

ADR-0185 separates actual live incarnation from unavailable or negative process evidence. Producer
reconciliation leaves the complete original Unknown unchanged while its actual process is still
live and no publication/scope close exists. No observation, release, receipt or renewed budget is
written. Actual scope Drop still gates subsequent parent-based cleanup. Explicit reader/copy end
APIs retain their live-process refusal. The held-permit regression uses real SQL and kernel evidence;
ADR-0186 separately waits for actual receipt/bytes under the original apply budget before the
parent writer. Delayed publication, expiry, corruption and the actual cold-restart matrix pass. No persistent/Node generation or device authority is added.

ADR-0183 adds exact readonly recovery /assessment, joining original acceptance with current source
and replacement under the same writer. Complete original immutable fields are checked; absent
replacement is unavailable and independent Completed never fills original Unknown. Current grant,
tenant/epoch/quorum and restart checkpoint fences remain. Repeats stay forbidden, budgets/history
unchanged. Original observation and literal command ID assessment stay compatible. This is local
committed evidence, not a Root reader binding, physical result or full recovery authority.

ADR-0182 resolves an exact current unretired Completed upload and original qualified owner through
the actual complete-quorum content view. A real internal Root integrity reader verifies complete
bytes/close before retirement; original writer admission rechecks source and current permissions.
The source receipt keeps A while the actual current writer remains B. Only that upload input is
released; original completion, other consumers and Root pins/bytes remain. Standalone retains its
actual CAS check. Owners are content_uploads.rs and artifact_http/upload_retirement.rs; no Node or
persistent contract changes are implied. Synthetic metadata checks do not prove actual quorum.

ADR-0177's explicit standalone recovery v0.18 also threads the actual selected profile through
source GC, original Snapshot retirement, Controller inspection and writer inventory. v0.16 keeps
its old wrapper boundary; v0.18 still refuses recovery events and parent8/Root4. The maintained
recovery_profile_selection.py observes actual wrapper/storage headers for declarations; the CLI
independently validates complete SQL, bytes, leases and bounds. It grants no recovery/Node authority.

ADR-0181 allows only an exact committed Prepared-to-Abandoned successor to inherit its original
qualified origin across owners. Complete immutable source/byte/budget evidence and bounded original
history are checked independently by constructor and receiver. Current source_writer still names
the actual writer; foreign completion stays refused. DELETE releases only that upload's input;
original history, Root Log/Snapshot/reader pins, Unknown and bytes remain independent. Owners are
content_uploads.rs and the existing upload authority. The runnable gate adds --release-after-recovery
after the actual failed child is reaped/restarted. No persistent/Node contract or device fact is added.

ADR-0177 adds explicit original-uploader Prepared recovery under event codec v32 / wrapper v53.
The durable one-shot intent freezes the unchanged source upload/qualified owner, actual new CAS
writer inode, current original Controller, original kernel budget, actual grant and one reader ID
before any copy. PreparedRecovery reads require that committed intent and the exact original
process/source/reader/budget per chunk. Normal replacement Started/Prepared/actual CAS/Completed and
independently matched original Root SQL close precede recovery completion. Both qualified owners
remain retained; original Prepared and Unknown never change. Duplicate commands observe only.
Owners are domain/artifact_upload_recovery.rs, state/upload_recovery.rs,
controller_ingress/recovery.rs and artifact_http/upload_recovery.rs. Explicit cold recovery v0.18
preserves declared v0.17 storage contracts and admits wrapper v53; it refuses new recovery events
until complete parent8/Root4 recovery support exists. The maintained zero-Node runnable checker adds
--prepared-recovery; no recovery record establishes device stopping or overall SoftwareComplete.

ADR-0178 reuses full Root structural validation only on the same actual private connection with
unchanged total_changes/data_version/schema_version/user_version/journal mode and current bounded
footprint. Original own writes/rollback, external commits, DDL/format changes, transactions and
reopen invalidate it. Failed scans never publish a witness; validation-time changes refuse. The
witness is process-local under ContentInner and cannot cache current permissions, bytes, epoch,
quorum, budgets, PID or reader/worker lifetime. Owners are content_store/validation.rs and layout;
there is no new persistent or Node contract. Actual SQL corruption and readonly reuse are separate
from complete process acceptance; no cache or short timing observation proves SoftwareComplete.

ADR-0179 advances an unchanged timer witness only across one actually committed audit INSERT:
exact prior total/data/schema/user/journal witness, one affected row, exactly one total change and
unchanged external/header evidence. Trigger effects, prior own writes, DDL and foreign commits
cannot borrow it. The audit stays durable; no authority journal or failure latch is skipped.
ADR-0180 adds an exact original-uploader GET recovery observation. Actual current grant/TLS,
principal/tenant/epoch/quorum and the original committed caches still gate it. Only this metadata
route may report audit_persisted=false under known local SQL write-disabled failure, with local
write status and committed_local=true. Restart/Catalog uncertainty additionally requires a fresh
complete quorum view matching the exact local committed checkpoint; absent/mismatched proof refuses
until startup replay. The restart requirement stays. It returns metadata only and cannot copy,
clear failure or renew a budget. Writable POST/other Artifact paths stay fenced. Owners are State timer_transaction/event_log
and artifact_http/upload_recovery. No persistent/Node contract or physical claim is added.

ADR-0176 adds ReadContentV1 on the original PID/mTLS owned-child channel. Published reads require
unambiguous current published/Completed qualified origins; Prepared-only inputs remain private.
RetainedIntegrity verifies exact current dependencies without publishing CAS or granting semantic
use. Actual reader intent/pin precedes payload; process/leaf/target/purpose/context digest bind the
original reader authority. Current epoch/membership, original budget and actual retained/published
origin are checked per bounded chunk; unrelated application commits do not renew or abort the read.
Original FD/worker/Root/capacity survive waiter cancellation, and missing close proof remains Unknown.
Artifact HTTP keeps its real per-chunk ACL/scope/import/use checks and only falls back on missing local
CAS, preserving both owners; Catalog startup verifies foreign dependencies through integrity scope.
Owners are controller_ingress/content_read.rs/read_client.rs and artifact_http. The actual zero-Node
runnable gate opts into --owner-failover; this is content read continuity, not Prepared finalization,
device continuity or complete HA/P1-P7.

ADR-0175 preserves original leader-only proposal PushContent and adds explicit
PushCommittedContentV1/route_committed_content_to for current voters. Source and receiver each
check exact committed SQL revision/checkpoint/candidate digest/inputs before Ready and each chunk,
alongside original epoch/membership/TLS/budgets. The receipt's exact source member/Root/actual leaf
must match its original stream origin. Old peers refuse the new command. This does not transfer
Artifact ownership or publish Prepared bytes. The maintained native network checker now actually
routes follower to leader, hides source bytes for exact original replay and rejects uncommitted targets.

ADR-0173 allows only an actually unchanged internal timer batch to roll back without a new journal
command. Original BEGIN authority/writer checks stay. Actual SQLite total_changes must match both
the original BEGIN and last complete checkpoint Commit, with the original transaction's data_version;
before-BEGIN auxiliary writes, external connection commits, rolled-back writes, missing/restarted
witnesses, events, pending commands and different raw checkpoints retain normal Commit. Actual SQL
checkpoint/cache equality is independently checked. Committed outboxes still use original current
permission/full delivery fences and fresh clocks. Ownership is state/timer_transaction.rs and
application/timer.rs; the zero-Node runnable gate explicitly opts into --idle-timer-check. This changes
no persistent schema or Node/Memory contract and does not close cross-owner takeover or other P1-P7.

ADR-0174 permits any current/joint committed Replica voter to route a qualified Root byte to another
voter over the original mTLS/content target. Stream origin records actual source member and its
replica-content Root owner; this never rewrites the original Artifact `source_owner`, creates an
Artifact owner/use grant, or lets metadata-only members satisfy content quorum. The old leader-source
path remains compatible. This closes only member-local Root routing; Prepared upload takeover,
Artifact publication and remaining P1-P7 remain mandatory.

ADR-0172 connects explicit process v0.2 to actual parent8/Root4 and the runnable Controller's shared
Artifact writer. New contracts and original child/quorum observation budgets are policy-bound;
legacy process v0.1 keeps its original fence. ProcessFence checks actual PID/TLS/current epoch and
infrastructure quorum without claiming complete content readiness. Complete Commit/delivery checks
retain exact metadata/full-byte majorities. Original registration waits are readonly and bounded.
Consensus SQL and serialized supervisor status use owned blocking scopes; sixteen small consensus
jobs remain independent of eight heavy producer jobs, and cancelled waits retain actual leases and
capacity. The actual zero-Node gate is check_runnable_content_processes.py: current-owner HTTP upload,
all-three original bytes and SIGKILL/reap/same-inode child restart. Cross-owner routing, Prepared
takeover, full readiness/HA/upgrade/recovery/GC and all other P1-P7 requirements remain mandatory;
neither an infrastructure observation window nor software OS wait proves device stopping.

ADR-0171 adds explicit core parent8 and original owned-child Unix/mTLS content ingress. Kernel peer
PID, original spawn/boot/start ticks, captured current TLS and original budget gate actual source
Ready/streams/Commit; every first operation, including empty inputs, has a mandatory local journal.
Original retries only observe, and exact complete-candidate/current full-quorum reconciliation never
rewrites Unknown. Independent members stream/observe within original capacities; network TLS reads
committed trust from original-inode WAL snapshots so application SQL cannot block heartbeat lookup.
Private stale sockets require original writer/history and actual ConnectionRefused before same-inode
cleanup; active listeners and unreaped/spawning history refuse replacement. Ownership is
controller_ingress/{store,wire,client}.rs and owned_content_source_processes.py. The real owned file
contract uses State SQL/Prepared CAS and actual OS waits; it is explicitly not a complete Controller
kernel or embodied Node. ADR-0172 supplies runnable composition; content routing/readiness, full recovery/upgrade/GC,
cross-host/physical evidence and every remaining P1-P7 requirement continue separately.

ADR-0170 adds scoped actual Prepared Artifact sources before finalized CAS publication. The original
writer owns at most 128 unended source scopes; a unique nonserialized guard freezes exact upload,
actual readonly FD identity/hash/size and append. Independent bounded readers retain the writer and
freeze after revoke until their actual scopes end. SDK finalization must match that frozen source;
HTTP holds the guard through Prepared Commit and finalization, and SQL failure preserves the original
upload without leaking a live grant. Public CAS, Memory use, checkpoints and Node contracts retain
their meaning. Owners are artifact-store/prepared_source.rs, artifact_http/upload_authority.rs and
check_prepared_source_processes.py. Actual files/HTTP/SQL and SIGKILL/reopen checks create zero Nodes,
devices/models/simulators. This is a local source capability, not the still-required original child
ingress, routing/readiness, full online HA or the remaining P1-P7 completion matrix.

ADR-0169 connects explicit core Replica v0.4/parent7 to actual Root4 and consensus-bound owners.
Actual mTLS/current committed membership and original clocks guard Ready, bounded chunks, unique
blocking workers and complete original observations. Real source Artifact writer staging precedes
metadata Commit; full ACK independently requires the same complete-byte/metadata voters in every
current/joint group. Parent7 has a mandatory empty-generation marker and refuses implicit upgrades.
Readonly authority uses an actual original-inode-checked WAL snapshot, avoiding parent/root mutex
inversion. Actual same-process services and separate native processes exercise full bytes, original
Controller/CAS capture, SIGKILL failover and exact inode/candidate reopen with zero embodied Nodes,
devices/models/simulators. Owners are store_network.rs, network_content.rs, content_transport.rs,
content_network_probe and check_network_content_processes.py. Runnable v0.4 requires explicit ADR-0172
process v0.2; routing/readiness and recovery/upgrade contracts remain separate required work.
Native current-majority proof does not close the full joint/fault/catchup/GC matrix, production HA,
cross-host/physical continuity or any remaining P1-P7 requirement.

ADR-0168 adds explicit content SQL v4/layout v0.4 original bounded stream reception. Actual complete
intent and independent pins precede staging/source reads; one non-Clone worker retains real FD/root
leases and eight-slot capacity through 64 KiB chunks, full hash/size/fsync/publication and SQL receipt.
Live permission and original kernel budget are rechecked, including final existing-file verification.
Failures preserve original Unknown/partial files/pins; same-ID retries only observe, even without the
source file. Actual worker closure never invents publication. Explicit drained v3 upgrade preserves
old Log/View/Snapshot/reader rows and actual inode; old binaries refuse v4. Owners are streams.rs,
stream_writer.rs, content_stream_probe and check_content_stream_processes.py. Native file lease/SIGIO,
SIGSTOP/SIGKILL/wait, actual SQL failure and historical producer upgrade gates use zero Nodes/devices/
models/simulators. This backend does not yet connect network Ready/mTLS, original child Prepared
sources, Root7, same-voter metadata+bytes ACK, stream retirement/GC or recovery. Production v0.4 and
all remaining P1-P7 remain mandatory.

ADR-0167 replaces address-only member data with ReplicaMember, preserving identical absent-owner
Node/membership/SnapshotMeta JSON. Complete content targets require each voter owner to match its
exact committed member data. Existing metadata/direct v4-v6 profiles refuse hidden new bindings
before log/apply/Snapshot effects. Production v0.4 remains disabled. Owners are member.rs, content.rs
and check_replica_member_compatibility_processes.py. Actual mixed mTLS binaries roll forward/back
over nine native process waits with original SQL inode/identity/member rows retained; full frozen
Snapshot/producer/adoption/Archive gates preserve old digests. Optional Archive checker binary paths
freeze every actual dependency. Missing historical binaries remain unavailable. These are zero-Node
software compatibility proofs, never online content ACK, full HA/upgrade or physical continuity.
The original parent committed-kill gate now uses an actual Linux CAS file lease/SIGIO and original
SIGSTOP wait before blocking the root receipt SQL, avoiding the short parent busy-timeout race.
It retains original CAS mode/bytes and every Unknown/native wait; no product test mode or deadline
changes. CI retains original failure observations from runner.temp as well as /tmp/rg-ci scopes.

ADR-0166 adds explicit local `controller-replica --content-maintenance` Root2 upgrade and original
parent v4 adoption. Actual root/parent writers, native SQL drain and original child wait precede
admission. A pending format marker and complete first-intent inventory commit before producer/byte
effects; parent v6 requires the exact adoption Commit/history and actual root producer originals.
New retention receipts belong only to this adoption. Original business rows, legacy pins, absent
historical budgets and Unknown remain; same-ID retries only observe. A distinct repair may precede
v6 Commit but never rewrites the original result. Owners are store_adoption.rs, content_maintenance.rs
and replica_parent_adoption_processes.py. The actual CLI gate creates zero Nodes/devices/models/
simulators. Legacy pin retirement, full deployment v3 upgrades, production v0.4, online same-voter
bytes+metadata ACK, routing/recovery and all remaining N1-N7 still require their own closure.

ADR-0165 moves actual Tokio Snapshot retention-reader closure into one bounded blocking drainer
per original content root. Unique jobs retain actual root/SQL leases and immutable original intents;
the existing 4096 retained reader-row bound also bounds pending readers. Queue/Drop/wait completion
does not release a pin: only the original durable receipt does. SQL failure/lost work stays Unknown;
ordinary synchronous callers retain their original close contract. snapshot_close_status and the
bounded wait are observations, never read/GC/quorum authority. Original schema, budget, process and
retention-only/zero-byte receipt semantics stay. Actual single-worker TCP/SQL contention, cancelled
wait/root lifetime, independent-root failure and sync compatibility tests cover the path. The real
Root3 Snapshot/producer/Archive/cold gates use the updated probe and independently check SQL/pins.
Online same-voter bytes+metadata ACK, production v0.4, upgrades/routing and full N1-N7 remain.

ADR-0164 installs inactive Controller projections on their original SQL inode through the actual
managed writer and native drain; no SQL rename or WAL/SHM deletion remains. View/schema/profile
and mandatory complete recovery precede writer admission. The actual installation transaction
retains original command prefixes and recovery.follows history, including unresolved copy/abort
intents. Empty views cannot erase existing authority; v1 stays explicit. Raft view capture and
installation run in one owned blocking task, then the original epoch is rechecked before spawning.
projection_probe exercises the actual composition; check_controller_projection_processes.py uses
real authenticated quota commands, SQL/hardlink holders, native rollback and Controller restarts
with zero Nodes/devices. The content Archive gate can opt into --controller-projection-probe for
actual nonempty original history/CAS checks. This does not enable production v0.4, online content
ACK, old-child migration or SoftwareComplete. CI/docs build the same development branch on push;
the documentation workflow produces only its existing preview artifact, with no deployment.

Quality processes own SQLite connections with contextlib.closing plus the original Connection
transaction context: __exit__ commits/rolls back but does not close. All 71 previously bare scopes
in 23 maintained quality modules now close before Controller restart/drain. The actual handoff CI
failure reproduced locally; under disabled cyclic GC the original helper retained 25 SQL FDs after
12 reads, the fixed helper zero with identical checkpoint digest. Original handoff/revision-mi
process gates pass without weakening writer/stop/revoke/goal/budget assertions. The evidence is
2026-10-23-checker-sql-lifetimes.md; no product schema, authority or device facts change.

ADR-0163 bounds actual replica inbound handlers before TLS and shares local asynchronous exchange
and separate small/large encoded-frame capacities across the original member's clients. Permits
precede allocation and retain real handler/frame lifetimes; listener-owned JoinSet drops network
waits without denying committed effects or ending independent storage workers. Explicit local
transport_limits and readonly sampled metrics change no cluster/application policy identity,
wrapper or Node contract. The actual replica_transport_probe/check_replica_transport_processes.py
gate uses three infrastructure members, real mTLS and one async worker, with zero Controllers,
Nodes/devices/models/simulators. Limits do not prove RSS/physical enforcement, complete DoS
resistance or online HA. Full supervisor adoption, content ACK and all original P1-P7 remain.

ADR-0162 adds local OS-admin `recover-artifact-journal` and readonly observation under explicit
recovery v0.17. Exact original SQL/journal bytes, complete actual writers and known Controller
consumers precede immutable intent/forensics and native SQLite rollback. HeldWriters retains real
descriptors; only the selected actual target can defer its GC read, with full validation afterward.
Same evidence-directory retries only observe; new repair has a fresh original ID/budget and retains
old Unknown. Forensic files grant no application/content/GC authority and may be explicitly bundled
as existing files components. Missing history is never rebuilt. Owners are recovery/profile.py,
artifact_sql_recovery.py and the actual zero-Node artifact_sql_recovery_processes.py /
check_artifact_sql_recovery_processes.py gates. Artifact v5/GC SQL v0.1/wrapper/Node contracts stay.
Online content, remaining producers, supervisor adoption and all original P1-P7 remain mandatory.

ADR-0161 binds every runnable Controller's canonical sibling and actual SQL inode leases to the
last actual managed connection. Native DELETE/exclusive draining separately excludes older live
connections. Explicit `ROBOGUIDE_CONTROLLER_STORAGE_SCHEMA=1` preserves raw events behind an exact
read-only legacy view, with mandatory generation/table validation and an old-startup index fence;
default legacy retains only the dual-lease/drain contract. Recovery v0.17 declares Controller and
Artifact formats and holds the actual Controller SQL inode. Wrapper v52/Node contracts stay.
Owners are core/state/controller_storage.rs, the managed EventLog, application/persistence.rs and
recovery/controller_storage.py. check_controller_storage_processes.py uses actual owned TLS/SQL/
old binary/clone/empty/cold Archive cases, never devices or online quorum. All remaining P1-P7,
legacy deployment adoption, other N7 I/O and hot-journal maintenance remain required.

ADR-0160 adds explicit content SQL v3/layout v0.3 and parent Raft storage v5/schema v0.5.
Actual Log/View/Snapshot intent and complete pins precede effects; original SQL inode/process/budget,
publication, actual scope close, independent observation and process absence remain separate.
Mandatory local heads commit with parent metadata; missing heads/rows refuse before retirement.
Original IDs never repeat uncertain effects, and Snapshot never imports member-local authority.
Opted-in heavy asynchronous work owns the real leases/queue budget inside bounded blocking workers;
wait cancellation cannot close them. The 39-process gate is check_content_archive_processes.py
--original-producer-journal with its explicit Snapshot probe. Owners are content_store/producers.rs,
store_producers.rs, store_apply.rs, store_snapshot.rs, store_work.rs and replica_producer_processes.py.
Actual legacy v2 upgrade preserves raw rows and unavailable original budget/source; parent v4 is not
implicitly upgraded. Full original deployment adoption/migration, network same-voter ACK, reader Drop
and other N7 paths remain mandatory. No device/physical/online completion is implied.

ADR-0159's private application v3 and explicit direct-storage v4 retain the complete original candidate,
recomputable batch digest, original bare-event owner bindings and original State recovery projection.
Metadata-only commands/opens refuse it; automatic v0.3 upgrades and independent prefix compaction are
refused. Log append, current view, Snapshot publication/install and each actual SnapshotData reader
have separate pins. Missing actual target bytes refuse Snapshot build/install; stale Snapshot cannot
regress accepted commands, originals or floors. `content_snapshot_probe` plus the zero-Node Archive
gate's `--replica-snapshot-probe` exercise real original Controller uploads and direct storage/owned
processes, never an actual network quorum or leader authority. Content layout v0.2/SQL v2 adds explicit
retention-only scopes; actual v1 producer upgrade preserves raw rows/owner/budgets and fences old
binaries. Identity v0.1 remains original. Owners include content_application.rs, store_content.rs,
snapshot_data.rs and content_store/pins.rs. Production ReplicaConfig v0.3 still rejects v0.4. Real
mTLS byte transfer/same-voter ACK, storage producer interruption reconciliation, complete online
Archive/GC/recovery/upgrade and Node/Mission routing remain mandatory; N1/N3 are not complete.

ADR-0159 is implementing original-owner content durability for the future explicit Replica v0.4.
State's `replica_recovery.rs` now exports original auxiliary recovery under the actual original
writer and atomically imports it beside complete events/commands/checkpoint. It retains raw original
Archive ID, zero-operation journals, pending copy/abort, Catalog prefix and manifest/floor evidence;
modern metadata-only materialization refuses before writes. Explicit new ports receive this complete
projection; old v2 ports never acquire it implicitly. The actual original v0.3 zero-Node certificate
process gate reproduced a missing Archive marker after peer restart at the 5e1d307 baseline. The
full State API's SQL tests do not close its transport/Replica storage/Snapshot/content wiring.
`core/state/examples/replica_state_probe.rs` and the owned zero-Node Archive check's optional
`--replica-state-probe` retain actual capture/import PID/wait, original metadata identities and
Controller/CAS reopen evidence. The helper is `tools/quality/replica_state_materialization_processes.py`;
it uses the actual same original CAS and does not prove online replication or fix the product's
separate hardlink/writer-generation gap. See the complete-original-State acceptance.
`core/controller-replication/content.rs` validates same-member complete metadata/byte majorities
including joint configurations; DTOs alone are never transport or storage evidence. The new
member-local `content_store/` retains actual root/database-inode leases, mandatory bounded SQL
heads, qualified original owners, copy intent/receive pins and managed reader pins before I/O.
Actual file closure and separate original-process absence release only their own pins; interruption
keeps Unknown and never invents a byte/OS-wait/device receipt. Current production v0.3 still
replicates metadata only. Real mTLS/admission, full Catalog/Archive/Snapshot, old-profile upgrades,
configured Node/Mission routing and all remaining P1-P7 requirements are not closed by this backend.

ADR-0158 adds `retire-provider-snapshot` for the original unpublished provider copy after relocation
or profile change. Complete original/current profiles and all actual root/use/four-SQL-inode writers
precede exact original instance/request/pin checks. Only the current provider's original v0.1 abort
receipt and generation-1 pins change atomically; the separate historical source, partial files and
original budgets stay. Released/published copies require original publication proof. SQL failure,
missing/changed source or occupied writers retain pins. Memory SQL v4/writer v0.2, wrapper v52 and
Node contracts stay; this reuses ADR-0147 authority. Recovery directory validation accepts only
explicit SQL/tree structural ancestors, refusing added siblings after manifest repinning. Owners are
recovery/provider_snapshot_retirement.py and the native
check_snapshot_reference_processes.py --relocated-abort gate. It uses actual provider/copy/wait/
cold restore and creates zero Nodes/devices/models/simulators. Raft/online producer, hot-journal
maintenance and all remaining P1-P7 requirements still apply.

ADR-0157 adds explicit source upload retirement under wrapper v52/event v31 and offline source
reclamation under Artifact storage v5/recovery v0.16. Original Completed uploads and Catalog/lineage
are independent claims. All actual original writers and every known Controller authority precede
the bounded complete reference check, original GC intent and irreversible tombstone, before unlink.
Same-command retry only observes; a new explicit command may handle remaining bytes without
rewriting earlier Unknown. SQL DELETE-header/mandatory heads/rows and actual read/finalize fences
survive cold recovery; released history needs no deleted bytes. Current v0.16 artifact components
declare actual storage v3 or v5; v4 stays terminal private Archive. Runtime MI declarations require
explicit original-policy revocation, terminal Mission, closed switches and independent original-goal/
kernel completion evidence before Catalog retirement. Old-profile Snapshot retirement retains both
complete original/current profiles and actual writer evidence without copying or rewriting source
history. Owners are artifact_http/upload_retirement.rs, core/state/upload_retention.rs, Artifact
layout/reclamation.rs and recovery's artifact_* reclamation/reference modules. The native gate is
check_artifact_reclamation_processes.py with actual adoption or completed MI inputs; it creates no
new Nodes/devices/models/simulators. Replica/online authority is refused. Raft/online producers,
legacy provider Snapshot closure, hot-journal maintenance and complete P1-P7 remain required.

ADR-0156 adds explicit tenant Artifact-admin adoption of an existing unaccounted publication under
wrapper v51 / codec v30 / recovery v0.15. Actual original raw envelope/metadata and same-owner CAS
are verified; typed parents require their own original references. Complete current stable admin,
TLS/grant/command and immutable original publication commit atomically with Catalog/lineage pins.
Historical publisher/tenant remain unavailable, never filled from current identity. No read/use/import
permission is added. Original retries retain time/evidence; missing same-transaction adoption receipt
or changed raw source refuses replay/recovery. Archive preserves complete envelopes. The actual old
v50 file producer plus current mTLS/SQL/rollback/restart/cold gate is check_catalog_adoption_processes.py;
CI separately uses the explicit legacy storage profile without claiming an older binary. Node/Memory
contracts stay. Source Artifact full-reference GC, Raft/online and all P1-P7 requirements still apply.

ADR-0155 adds offline private Archive-recipient retirement and explicit GC under recovery v0.14.
All original writers and the actual recipient descriptor precede a sole-producer/empty-consumer
check, complete original compact/publication proof and nonrenewable OS-admin retention intent.
Durable tombstone and terminal storage v4 seal precede unlink; v4 is not an ordinary writable CAS.
Independent original GC intents retain their own actual writer/process/inode evidence. Failed
publication or partial unlink remains Unknown; retries only observe, new explicit GC may handle
remaining bytes without rewriting earlier results. Mandatory command heads prevent lost rows from
becoming empty authority. v0.14 cold recovery requires original terminal metadata but no already
deleted bytes; older profiles/binaries refuse. Actual native retirement/GC/cold acceptance passes in
check_archive_recipient_processes.py; no Nodes/devices/models/simulators are created. Source Artifact
full-reference GC, other producer release, legacy Catalog, Raft/online and all N2-N7 remain required.

ADR-0154 adds explicit original unpublished-Archive cleanup under wrapper v50 / operations v0.2
and recovery v0.13. Migration validates v49 history without changing its original embedded
checkpoints, bytes or budgets. Cleanup has its own nonrenewable intent; actual held source/Archive
writer descriptors, current kernel/PID/start ticks precede durable tombstone, which precedes the
exact source SQL receipt. Expired cleanup remains Unknown; a distinct explicitly admitted cleanup
cannot renew or repeat a copy. Original aborted copy IDs never execute again. Final publication
refuses abort; partial files and receiving Archive references stay. Missing mandatory journals or
tombstones refuse recovery. Recent wrappers v45-v49 share the original v45 isolation semantics,
while their independent storage authorities remain strictly validated. Actual gate is
check_content_archive_processes.py --abort-unpublished, optionally --upgrade-original with a pinned
prior Controller binary. Actual upgrade/abort/file/Catalog recovery acceptance passes; see
acceptance/2026-10-22-original-archive-abort.md. Receiving Archive retirement/GC,
Raft/online producers and the full remaining P1-P7 requirements still apply. Software writer
fences do not establish a child exit, Node/device stopping or physical continuity.

ADR-0152/0153 introduce original content Archive command v0.2, shared wrapper v49 and explicit
Artifact storage v3. Original State-store identity/journal are mandatory even at zero operations;
accepted loss refuses replacement. CAS v3 retains every known Controller reference authority.
State's actual Archive intent/pins precede content effects; publication verification precedes the
atomic Catalog recovery/history-floor/exact-command compact receipt. Original retries inspect only;
receiving Archive references retain bytes independently. Recovery v0.12 / bundle v0.4 freezes all
original Controller/CAS/Archive writers, includes all known consumers, and preserves mandatory
nested empty directories. Old formats refuse actual v3 owners. Owners are State's archive modules,
application/archive_content.rs, Artifact layout/authorities.rs and recovery/archive_references.py.
The actual zero-Node gate is check_content_archive_processes.py. Actual file Catalog replay and
original cold recovery gates also pass; see acceptance/2026-10-22-original-content-archive.md.
Archive GC, Raft Snapshot/online producers and all remaining P1-P7 requirements remain mandatory.
No software root, process or backup identity establishes devices or physical continuity.

ADR-0151 adds explicit Artifact storage v2 with the same original owner/inode identity, a persistent
upgrade intent and mandatory member-local maintenance journal. Old v1 formats refuse it. Recovery
profile v0.11 / bundle v0.3 produces immutable original-owner Snapshot intents before actual copy,
retains kernel/UID/nonrenewable budgets, and verifies every active journal input against same-owner
bundle CAS. Original IDs cannot repeat uncertain copy; readonly reconcile copies no files, exact
verified publication retires pins, and all-original-writer abort retains partial evidence. Restored
history keeps the original active intent. Native gates are `check_artifact_snapshot_processes.py`
and `check_artifact_owner_processes.py --reference-journal`; the latter uses actual mTLS/Controller/
old-binary/cold restore with zero Nodes. Archive/Raft Snapshot/online producers, GC and full P1-P7
remain required until separately implemented and validated; no process proof establishes devices.

ADR-0150 connects the existing validated Node reader to the bounded application batch with at most
eight in-flight facts per actual session. Submission and ACK preserve original order; every ACK
still requires actual application Commit. Original receive time and the first enqueue completion
deadline survive subsequent polling. First rejection/unavailability/timeout ends the route; pending
facts remain uncertain rather than being declared unexecuted. Registration and topology barriers,
source TTL, Memory budgets, Node contract and independent stop proofs retain their meaning.

ADR-0149 connects actual retained-owner Catalog publication and application handoff/MI child
publication to original content references in the same writer/SQL authority transaction. Shared
wrapper v48 / event codec v29 retain tenant/principal/authority/generation/time, separate actual
CAS owner/provider/manifest/content identity, and each child's independent parent lineage. Spatial
dependencies keep complete canonical original metadata rather than only its discovery projection.
Explicit tenant-admin retirement requires exact original record and original application context/
provider revoke proof; Unknown retains ownership. Retry never renews acquisition or retirement;
retired selectors cannot publish or prepare/import anew, and historical cache replay never revives
them. Recovery v0.10 checks complete original reference/publication history and every active owner/
CAS dependency in one quiescent bundle; released history requires no deleted content. Native gates
extend the actual file-process profile with `--artifact-retention` and
`check_catalog_reference_recovery_processes.py`. These are software/file/process proofs only;
complete Archive/Raft Snapshot/online producers and P1-P7 remain mandatory.

ADR-0148 adds explicit Artifact storage v1 via `ROBOGUIDE_ARTIFACT_STORAGE_SCHEMA` or
`FileSystemArtifactStore::new_with_retention`. The original root writer precedes OS-random backend
identity/actual directory-inode intent, atomic `blobs` to `objects-v1` migration, regular-file old
path fence and original owner publication. Missing/conflicting identity refuses replacement; default
legacy remains explicit. Operator-bound `GET /v1/artifact-store` reports loaded software owner only;
it grants no content/tenant/device authority. Recovery v0.9 preserves exact owner/fence/CAS and
v0.8 Memory Snapshot/v3 Replica semantics; old binaries/tools refuse the fenced old path. Native
`core/artifact-store/examples/layout_probe.rs` and
`tools/quality/check_artifact_owner_processes.py` exercise actual bytes/Controller/mTLS/old binary/
old CLI/cold restore with zero Nodes. This supplies the actual owner boundary for later Catalog/
lineage/Archive/online references; it does not itself close those producers or P1-P7.

ADR-0147 adds opt-in provider `--enable-snapshot-references` (Memory SQL v4 / writer v0.2)
and explicit recovery v0.8. Actual all-root/inode leases precede a unique original command,
provider-instance/content set and kernel-budget intent plus snapshot pins, before any copy.
Verified original publication precedes exact retirement; interrupted copy cannot repeat or renew
its budget. Reconciliation verifies original bundle bytes and never copies. Explicit abort takes
all original leases, durably fences the synchronous copy and preserves partial evidence; it is
not a distributed transaction abort or physical proof. Restored SQL retains its original active
intent until explicit proof-based reconciliation. Default v3 stays unchanged; old writers/profiles
refuse v4. Owners are `apps/recovery-tool/roboguide_recovery/snapshot_references.py` and the actual
zero-Node gate `tools/quality/check_snapshot_reference_processes.py`. Artifact/Raft Snapshot,
Archive/Catalog/lineage, online replication and the rest of P1-P7 remain separate required work.

ADR-0146 makes the actual original import journal produce a provider-local Replica reference in
the same transaction as intent, before opening the source file. The reserved owner hashes the full
original command/provider instance/preparation; its one immutable import has generation 1. Restart
rebuilds missing projections without reactivating released rows. ContentReclamation consumes exact
irreversible original-provider revoke before retirement; workers/maps/other refs remain independent
gates. This is an existing-v3-authority projection, not a new read grant or cross-owner completeness
claim. See `integrations/memory-provider/roboguide_memory_provider/replica_references.py`.

ADR-0201 exposes Federation participant endpoints; ADR-0202 requires wrapper v54/service v0.2
original stage receipts, durable consecutive domain policy, current actual TLS/stable principal/
tenant/pair/expected-epoch checks and original same-kernel budgets. Replays return immutable
receipts without another journal mutation. Revocation/rollback and missing policy refuse;
legacy sessions preserve raw unavailable history. GET distinguishes local commitment from
`global_dispatch_ready=false`. The two-service checker is an external client, not a durable
Controller coordinator. Actual peer requests, resource/epoch proofs, cross-host clock translation
and full recovery remain N6 work; no Node/device or physical continuity is created.

ADR-0145 verifies stored active Memory references, Active Map refs/heads and pending handoff
source/target against exact CAS bytes in the same quiescent recovery bundle. Missing content,
tombstone conflicts and absent mandatory reference tables refuse backup/verify before publication;
released history needs no deleted content. Scans retain original operation bounds. The actual
provider/CLI/restart gate creates zero Nodes/devices and does not establish global reference
coverage, cross-host content replication or physical continuity.

ADR-0140 connects Control's durable tenant/category quota ledger to normal resource Commit, Mission
Group Commit, recovery Commit and exact Task/Context/Group/recovery release. Claims use original
Role requirement units and immutable Mission tenant. Recovery-admin configures the revisioned policy
through `/v1/resource-quotas`; wrapper v47 checkpoints it with a fail-closed legacy-unaccounted
reservation fence. Over-limit Commit changes neither reservation nor event evidence. This remains
logical accounting over exclusive Control reservations; it does not divide Node resources or assert
GPU, OS, physical, realtime or device enforcement.

ADR-0141 advances the quota read-only view to v0.2: it reports both configured limits and every
existing tenant/category claim, with absent limits and remaining capacity represented as `null`.

ADR-0138 adds the member-local original Controller process journal under Replica storage v3 and
explicit recovery v0.7. Real supervisor spawn intent precedes the actual Child PID/boot/start-tick
registration; only that incarnation's actual wait result becomes exit proof. Transfer fences source
application authority, waits for original durable exit, rechecks original quorum/budget, then sends
TransferLeadershipV3 with exact proof and a receive-relative target budget frozen before queuing.
Unreaped/spawning history survives restart and blocks replacement; old v2 operation values remain
legacy evidence and do not invent drain authority. No application checkpoint/Node contract changes
are implied. This proves infrastructure process exit only, never device or Local EAIOS stopping.

ADR-0139 binds deployment CPU/address-space declarations to each original Local EAIOS worker row.
The actual child must report exact `getrlimit` values and PID; the parent persists that receipt
before the first read permit. Health reports configuration scope; `/v1/file-jobs/quota` is the
read-only per-execution declaration/proof view. File process SQL v2 migrates prior v1 rows with
quota evidence unavailable and rejects old thread writers. The maintained actual-process checker
independently reads SQLite; no device, Node, hard-realtime, GPU or Control quota facts are created.

ADR-0137 preserves the exact relation target when admitting safety stop. Existing admit already
covers all current live Group peers plus that target, including locally Completed without relation
proof. Ordinary Group stop selects one live entry and delegates once. Synthetic contract tests
cover live/all-terminal source cases, original ownership/result and nonrenewing replay; these never
create deployment facts or prove device stopping. No checkpoint/Node contract changes are implied.

ADR-0136 retains bounded member-local transfer history under Replica storage v2 and explicit
recovery v0.6, preserving original IDs and fencing v1 binaries. Raft snapshots never import or erase
this operational authority. TransferLeadershipV2 rejects old target commands; loss/cancellation
remains Unknown and duplicate original IDs never send another election. Completed retains the
target's actual newer linearizable epoch; the source obtains the exact proof over authenticated
readonly observation. Current source application fence/commit is refused while pending. Legacy
weak completion migrates to Unknown with raw evidence preserved. This still requires independent
source-child stop/wait, online content and cross-domain recovery evidence before full HA completion.

ADR-0130/0135 bind Replica storage v1 to the actual database inode plus sibling writer lease.
Migration first validates original cluster/schema and drains legacy SQLite connections using native
DELETE-journal/exclusive locking. Complete tables, exact readonly legacy views, marker and absence
of writer triggers are checked; missing identity never bootstraps replacement authority. Explicit
recovery v0.5 retains the full v0.4 Memory contract and revalidates Replica fences during immutable
bundle verification/restore. The maintained storage_lease_probe and process checker create zero
Nodes/devices. ADR-0131 transfer intent tests do not prove source-child drain, response-loss recovery
or full HA; these remain required alongside online content and cross-domain recovery.

ADR-0129 adds the closed deployment-profile v0.1 and readonly inspector under tools/deployment.
It accepts arbitrary declared components/process groups/hosts/domains, pinned inputs and contract
support, unique store owners, actual TLS leaf pins, fault targets and explicit criteria. Zero Node
is valid; no device or capability inventory is built in. Actual TLS/GET probes do not Register or
Execute, and raw loopback HTTP stays in the same declared host/domain. Receipt file integrity,
declarations, local observations and pending hardware remain separate; neither a JSON passed flag
nor an RTO/RPO target grants authority or announces SoftwareComplete. The actual zero-Node gate is
check_deployment_profile_processes.py. CI now includes it, maintained Python scopes and real Python
3.9 standard-library bridge compatibility, without starting Habitat or a model.

ADR-0128 explicitly supports canonical MissionPlan v0.9 in the provider DTO while preserving the
default v0.8 and its v0.7 output compatibility. A v0.9 output requires the exact selected v0.9
schema; Memory prerequisites cannot disappear through compatibility normalization. Canonical,
Catalog, satisfaction policy and Controller gates still apply. The actual `revision-mi` process
case composes original Request before execution, a native failed-child wait, nonempty original
Memory declarations, actual interrupted SQL workers, independent Review, normal Control/import/use
and independent Task/original-goal proofs. The local Responses endpoint is an explicit protocol
fixture; external models and devices remain zero. This does not close all F0/F4-F10 requirements.

ADR-0127 gives the reference Memory provider one root/use/four-database-inode writer lease,
retained until every actual managed SQLite connection closes. Native journal transitions drain
legacy connections before upgrade. Memory SQL v3 preserves original instance/history/budgets;
old writers refuse it. Explicit recovery-profile v0.4 validates its marker and freezes all these
leases, preserving all four SQL stores and declared content. Missing v3 managed files refuse
without implicit repair. No service starts during restore; software storage facts confer no Node,
current-use, device-stop or global HA authority. See the 2026-10-21 writer/recovery acceptance.

ADR-0126 adds explicit runtime-plan-revision v0.3 original-owner Memory declarations before
candidate output/provider claim/Review. The complete child and source membership/policy/principal
are immutable; Review includes their digest. Original complete stop/revoke and actual CAS verification
precede publication and normal Control creation of the new Group. Staging grants no resource or
availability fact. Per-chunk parent-reference exceptions require the actual child import; each later
Task retains its own preparation/import. At ADR-0138, shared wrapper v45 fenced the prior writer
generation and v0.3 receipts, including zero-event declarations; v44 generation history migrated
unchanged. Node Contract v0.12,
config v0.13/catalog v0.15, Node journal v13, Bridge v23 and event codec v28 retain their meaning.
`tools/quality/memory_revision_processes.py` extends the real file checker with revision, SQL rollback,
confirmed-stop restart, policy and expiry cases. `check_revision_memory_schemas.py` validates their
actual retained commands offline. These are software-process/file proofs, never device stopping.

## Project Structure & Module Organization

ADR-0256 makes the default Chat a native task agent. task_tools.py reuses actual MissionActions
and original dialogue, scope, unknown receipts, one mutation per turn and acknowledged-plan gates;
device_context.py provides advisory actual-contract/alias context. Default model tools start/answer/
inspect/execute/approve/cancel tasks and observe original operations without a /choose detour.
Server approval, Catalog/Review, Control and device authority are unchanged. streaming.py owns
bounded public SSE previews; complete responses alone authorize tools and final display ACK.
State source choices and historical raw_query retain original display scope and freshness.
test_workbench_live_agent.py and test_workbench_streaming.py own actual HTTP/MI/SQL regressions;
the installed chat process gate separately checks native fixture Requests, editable queues and
operation without CPR. Preserve field report versus local software evidence. See
docs/development/chat-real-use-remediation-20261116.md and ADR-0256.
Its task_context.py retains complete pending user originals before Provider I/O and acknowledged
assistant context across history bounds/resume; model source hints cannot erase limits. Local
clarify_task consumes no HTTP slot. Same-turn validated identities permit explicit edits/cancellation,
never new display ACK. Logical task correction preserves independent failures and original Unknown.
test_workbench_task_flow.py owns continuous actual-MI/HTTP software cases; real-model evidence is separate.
plan_view.py shows complete canonical parameters on new/revised/resumed plans; compact progress
requires the same ephemeral acknowledged Request/revision/digest/plan. Failed display never grants
reuse. show_plan expands locally without refreshing status. Terminal help/status during work are
local controls; waiting notices never renew deadlines or reissue operations. Regressions live in
test_workbench_terminal_ux.py and the installed PTY gate.

mission_diagnosis.py joins the exact current Mission Group and Task to its original execution
attempt and stop evidence, using at most three existing GETs for one diagnosis. Ambiguous
attempts, mismatched identities and unavailable evidence remain unresolved. The host renders the
diagnosis and keeps its original responses in scoped /raw. The new read grants no task mutation
authority. The focused gate is test_workbench_mission_diagnosis.py.

ADR-0254 adds installed chat v0.4 global and explicitly selected project model profiles, first-run setup, local status and
scope-bound session navigation. Existing displayed-reference confirmation and original pending
command fences remain. Exact-plan `/check` reuses only assessment ports. Explicit two-stage cancel
keeps Request and Controller authority independent; one original POST/Unknown survives loss, and
only exact Mission/Group Cancelled or Completed observation may resolve the local fence without inventing its
HTTP receipt. `/feedback` packs bounded redacted current-session diagnostics locally, without
remote logs or external sending. No core/Node/physical authority or persisted schema is implied.
Implicit current-directory files cannot change Provider credentials or destination. New commands
invalidate earlier action proposals before any early return. Initialization retains explicit inputs
and handles publication failure by exact inode ownership; nested JSON/log credential forms are
redacted only in bounded feedback copies, retaining original evidence.

ADR-0253 adds bounded evidence conversation and a lightweight asynchronous terminal. Natural
language selects closed read tools only; generated explanations cite current evidence beside host
facts. One foreground owner persists session/commands; independent background watchers never change
selection or grant authority. v0.2 sessions copy into v0.3, retaining original pending command IDs.
Stopping display drains original work and does not cancel a Mission. See workbench v0.3 and its
evidence/budget/migration/async tests; actual Provider and software-Node evidence remain separate.
Each query batch freezes ordinal IDs and comparison cohorts. Composite diagnostic availability
remains explicit; one-shot partial/failed answers return nonzero. Only fully flushed foreground
output enables local draft/suggestion confirmation; hidden work drains before revoking selection.
HTTP phases consume one original monotonic deadline without POST replay.
Both terminal modes acknowledge complete flushed output before adopting local selections and
checkpointed visible references; hidden results cannot change ordinal targets. Typed Mission
queries retain literal IDs after resolution. Strict response framing and bounded address fallback
preserve unavailable outcomes. Generated v0.3 migration-copy names remain explicitly resumable.
Original dialogue is audited before output; each local reply begins without a display ACK.
Only the exact foreground DisplayTurn may persist its displayed marker after complete flush.
Muted, failed, interrupted and legacy unmarked replies remain audit data and cannot enter ordinary
Assistant history, including queued and resumed turns. Native proposals select a host-owned original
user-turn source and freeze the complete dialogue suffix, preserving limits and clarifications.
Show that exact text before /choose; clipped or missing originals refuse rather than borrow a summary.
These local context annotations grant no Mission, Controller or physical authority.
The generic State read extension is owned by workbench state_queries.py/state_profiles.py and
test_workbench_state{,_chat}.py. Exact tenant-visible export declarations bind source/object/schema;
versioned decoders retain original outer/native validity and recheck expiry after model latency.
Unknown formats, ambiguous sources and stale values never become physical facts. Keep Node health,
World physical reports and action authority separate; no arbitrary plugin/schema download or new
Mission follows from a read. State object references share the original display ACK/queue/resume
rules. The installed chat process gate covers declared physical State and actual stale refusal.
See conversation-workbench-state-v0.1.md; device and live Provider acceptance remain independent.

ADR-0252 adds explicit opt-in Mission Request v0.5 submission intent. Plan-only requests remain
AwaitingExecution across edits/restarts; execute grants only the displayed exact revision/digest
and never grants risk approval. Original mode is immutable and old decoders refuse v0.5. Legacy
v0.4 remains unchanged. Every actual submit rechecks original intent. Workbench v0.2 preserves
scope-bound private sessions and original idempotency keys before I/O; response loss uses original
observation/reconciliation, never command replay. Watch interruption is local observation only.
Tests: test_submission_intent.py and test_workbench_v2.py plus original Mission/HTTP regressions.

ADR-0251 adds the read-only `roboguide` conversation workbench in the independent
`mission/src/roboguide_workbench` namespace. Model routing selects only closed queries;
host-rendered inventory/Mission facts remain scoped to one configured Controller and authenticated
identity. Displayed-ID follow-ups perform fresh GETs; health/liveness reports never become Control
eligibility. No Mission admission, shell, arbitrary URL, Node effect or persisted authority is added.
`mission/tests/test_workbench*.py` owns isolated HTTP/CLI and fake-Provider checks; real models and
deployed device evidence remain separate. See `docs/development/conversation-workbench-v0.1.md`.

ADR-0124 adds explicit Local Memory `ProcessFileJobs`: real owned CPU children, original kernel/use
budgets, PID-before-read, expiring read permits and durable actual OS wait evidence. The process SQL
marker/readonly old view fences thread writers; history gains no process proof. Restarted uncertain
readers retain capacity/GC fences; observations rotate below the State payload limit. Existing
Node v0.12/config v0.13 and safe-state v0.3 are explicitly negotiated; this never proves device safety.
ADR-0125 binds imports to the exact original Task/attempt preparation. Another Task's Completed
import is placement history, not a new use grant. Full requests must match before receipt reuse.
Actual gates are `check_file_process_workers.py` and
`check_memory_preparation_processes.py --process-workers`; both create zero device facts.

ADR-0123 adds bounded read-only runtime MI discovery from committed current Generating tickets,
filtered by actual TLS stable principal and exact tenant. Mission's unique-index/tenant JOIN resolves
the original Request without deliberation. Worker v0.2 explicitly opts into paging; v0.1 retains
static IDs. Listing never creates permission, renews budgets or bypasses original source/claim/nonce/
Review/stop/revoke/Control gates. No authority checkpoint or Node contract changes are implied.

RoboGuide has a current V2 architecture baseline plus development and MVP documents.
The first core bootstrap has started; the full runtime and MVP are not complete.

ADR-0122 adds explicit recovery-profile v0.3 `runtime-mi` stores, taking both the actual worker
sidecar and database inode leases and checking original instance/nonce storage markers. Actual active
and hardlink-alias workers refuse backup. Complete Controller/Node/Request/MI SQL survives cold
restore without renewing budgets or changing uncertain outcomes; restore never starts a service.
v0.1/v0.2 keep their original semantics, and old tools refuse v0.3. See
`tools/quality/check_runtime_mi_recovery_processes.py`; this is declared-data recovery, not online HA
or physical continuity. Full F0/F4-F10 requirements remain mandatory.

ADR-0121 adds explicit runtime-plan-revision v0.2 generation delegation, immutable SQL worker claims and
one original provider nonce per phase under shared wrapper v44. Actual fault/hold/complete stop/revoke
precedes MI work; SQL intent precedes provider/HTTP I/O. Replaced or regressed worker stores cannot
repeat original provider phases. Original code/config/Catalog/Prompt/dependencies, raw responses and
kernel budgets remain durable; interrupted HTTP outcomes stay uncertain beside independent readonly
observations. Models offer candidates/advice only; separate actual Review and original Control/goal
gates remain mandatory. The worker has explicit mTLS peers and bounded configured Request IDs, with
no fabricated devices. Legacy Controller nullable export conversion preserves raw source and authority
digests. `tools/quality/check_plan_revision_processes.py --automatic-generation` uses an explicitly
labelled protocol fixture and actual Request/SQL/TLS/Node/CPU processes, never external model inference
or physical evidence. See `docs/development/runtime-mission-intelligence-v0.2.md`; automatic discovery,
scoped Memory transfer and the complete F0/F4-F10 matrix remain required.

ADR-0120 originally added Orchestration plan history under wrapper v43/inner v23/event codec v28. Runtime revision
requires an independently frozen original Mission goal/source; all Task completion alone cannot
complete that Mission. Source Group retirement preserves completed facts and Runtime history, and
permanently fences its Execute outbox. Actual original stop/revoke/current ownership and nonrenewable
same-kernel budgets precede a fresh Control Group and normal Match/Commit/Bind. Pending revisions
independently fence resume, dispatch and recovery; explicit Mission cancellation closes their retained
history in the same authority transaction. New policy/work/Review checks the actual peer leaf under
the original writer; stable-principal rotation cannot lend another leaf's permission. Original grant,
leaf, goal receipts and decision clocks survive restore. Software-process proofs never establish
device safety. See `docs/development/runtime-plan-revision-v0.1.md`; current wrapper v44 retains actual
v43 history without renewing original permissions or budgets. Scoped Memory transfer and complete
cross-stage conformance remain required alongside the other F0/F4–F10 work.

ADR-0119 bounds Operator transports before TLS (default 128, explicit 1–1024), returns the network
worker before each complete request poll, and bounds response I/O without cancelling committed work.
Unchanged complete committed grants have a read fast path; actual mutation witnesses still recheck
current authority under the original writer through Commit/rollback. Registry/identity/attestation,
verifier, Memory and Mission candidates release live Controller mutex during work and SQL; metrics
query storage after a short committed snapshot. Replica child connection environment remains
policy-bound. Sampled active/limit and actual rejection counter are observation-only. See
`docs/development/operator-network-bounds-v0.1.md`; other listener budgets, long-term SLO and all
remaining F0/F4–F10 requirements remain mandatory. No Node or physical facts are created.

ADR-0118 returns the Tokio network worker before complete timer/Node-fact/Artifact synchronous
authority, audit, SQL and content work. Original writer/TLS witness/Commit/ACK/outbox ordering and
budgets stay. Explicit replica child TOKIO_WORKER_THREADS is limited to 1–64 and remains policy-bound.
Leader transfer now serializes each source and restores automatic heartbeat/election through Drop
on success, error, deadline and future cancellation, including after becoming follower. Cancelling
the wait never proves a previously sent target request had no effect. Old-source timer/round-trip/
eight-second cancellation counterexamples fail; current actual single-worker file/monitoring and
three-replica certificate/full cold recovery paths pass. See
`docs/development/acceptance/2026-10-20-worker-and-transfer-liveness.md`. Other Operator blocking paths,
full upgrade/durable transfer/online content and complete F0/F4–F10 remain required; no physical proof.

ADR-0117 requires recovery profile v0.2 for replica components, acquiring original supervisor plus
Raft writer leases; old v0.1 replica profiles refuse. Explicit complete same-cluster Artifact sets
verify actual locked cluster/schema/bootstrap and copy only finalized manifest-verified CAS blobs
to declared new roots. SQL/ACL/budgets and original placements remain; staging is not propagated.
Restore receipt v0.2 records original source/target/hash/size and retry only inspects. Actual cold
recovery preserves 6 SQL databases/39 tables/10 certificate receipts and independently reads real
bytes from all three restored leaders, with zero Nodes/devices/models/simulators. See
`tools/quality/check_replica_recovery_processes.py`. Observed intermittent HTTP interruptions remain
F10 work; online cross-host recovery and profile/binary upgrades remain mandatory F5 requirements.

ADR-0116 adds explicit replica v0.3 same-member certificate authority in Raft transactions/snapshots.
Stage/Retire/Abort retain immutable actual callers, original revisions and irreversible retired leaves;
retirement requires all configured members' independent actual target mTLS proofs. Lost-key Abort
only reduces permission. Atomic local PEM bundles and CA overlap/removal reload on real connections;
exact pins, current chain validity and actual TLS witnesses are rechecked under the member writer.
Application checkpoint/revision/budgets do not change from these commands. The current root/leaf
observation never grants authority or claims quorum. Legacy v0.1/v0.2 cannot acquire this authority;
do not relabel their SQL/profile as v0.3. The actual three-replica, zero-Node gate is
`tools/quality/check_replica_certificate_processes.py`. Binary upgrade and full HA/CAS recovery remain
mandatory F5 work; no infrastructure certificate establishes device identity or physical continuity.

ADR-0115 adds default bounded observation aggregation, fixed-label histograms, explicit queue/drop
coverage and opt-in private replica metrics. Prometheus/Alertmanager native config is generated by
`tools/observability/observability_profile.py` from closed explicit deployment endpoints/TLS/budgets.
Controller Operator authorization v0.2 adds `metrics-reader` with only health/readiness/metrics;
accepted v0.2 cannot downgrade to v0.1 even at higher revision. Shared wrapper v42 fences
older writers; v41 standalone migration preserves all process/Memory/verifier evidence and rejects
new metrics authority hidden in old wrappers. Node Contract/config/catalog and journal v13 stay.
Mission metrics formats share authentication, current revocation and metrics-only global access;
authorization v0.2 preserves original v0.1 grants but cannot downgrade after acceptance. The actual
Prometheus/Alertmanager/owned-loopback notification gate extends the two-Node file profile with
`--authority-recovery --monitoring-tools <explicit-tools-root>` and sends no messages to people.
See `docs/development/observability-v0.1.md`; short software observations never establish long-term
SLO, operator acknowledgement, device stopping or overall SoftwareComplete.

ADR-0114 adds opt-in shared EventLog write isolation, enabled by the runnable Controller with a
random actual process identity. Persistence failures latch the original generation before the
writer releases; timers/facts remain available while mutations/ACK/outbox are fenced. Operator
status reads committed memory; global recovery-admin rechecks the actual witness under the same
writer before an unchanged-checkpoint/journal-head zero-event probe can clear the latch. Original
timestamps/budgets/ownership remain. Replica uncertainty and catalog fences require startup replay;
protected replica reads still require current epoch/quorum. Artifact admission/chunks retain the
same fence and original audit. See `docs/development/controller-write-recovery-v0.1.md` and the actual
two-Node `check_memory_preparation_processes.py --authority-recovery` gate. This does not close all
F10 alerting/SLO or remaining F4-F9 requirements.

ADR-0112 replaces caller-asserted GC permission with original-provider reclamation over actual
imports, irreversible revoke receipts, workers and map references. Tombstone precedes unlink;
original completed import history is retained while current availability stays false. Active Map
effects bind the complete original typed input/Node/Group/attempt and freeze the handoff target.
ADR-0113 adds `apps/recovery-tool/` for quiescent complete SQLite/content bundles, pinned manifest
verification and restoration to new roots. All actual writer leases precede source reads. Node
journal v13 now owns canonical sibling and inode leases before SQL/recovery, fencing v12 writers;
Engine clones retain the original journal. Controller wrapper v41 and Node contracts are unchanged.
The actual six-store/SQL/CAS/old-binary recovery gate is
`tools/quality/check_recovery_bundle_processes.py`. Local-copy deletion or a recovery receipt never
establishes global content/physical continuity; complete F4/F5 and F6–F10 remain required.

ADR-0111 integrates Memory remediation, published plan validation and independent process-exit
evidence under Node Contract v0.12 / config v0.13 / catalog v0.15. Published Memory tags 8–10
retain their meaning; original attempt generation uses tag 11 and is identical in preparation
and Execute. Safety metadata requires explicit config/contract negotiation; old v0.8 is map-only.
Shared Controller wrapper v41 and Node journal v12 fence old writers. Ambiguous legacy fork
checkpoints containing process-exit authority refuse automatic migration. The fork ADRs are now
ADR-0109/0110; Memory ADR-0106/0107 remain unchanged. Artifact's shared application writer lease
explicitly unlocks after every store clone and upload is dropped, independently of descriptors
inherited by nonwriter children. No process evidence establishes device safety. See
`docs/development/roboguide-integration-status-2026-10-20.md`; full F4 and F5–F10 remain required.

- `docs/architecture/v2/` contains the current V2 source of truth and summary.
- `README.md` and `docs/project-goals-and-mvp.md` define project scope.
- `docs/implementation-backlog.md` tracks deferred decisions.
- `docs/mvp-definition.md` records the Draft MVP and its freeze gate.
- `docs/development/` proposes module layout and defines engineering rules.
- `docs/decisions/` stores numbered Architecture Decision Records (ADRs).
- `docs/extensions/` contains executable developer paths and offline extension-conformance evidence.
- `docs/images/` stores diagrams.
- `core/` contains maintained Rust responsibility modules; `apps/` contains runnable
  composition roots.
- `core/state/` implements deterministic Shared Node State, Allocation State v0.1,
  source-aware State records, and generic/Spatial Memory catalog projections behind
  transport-neutral ports. Catalog metadata is rebuildable evidence; Memory blobs never live in
  State, Runtime checkpoints, or the Node Protocol.
- ADR-0102's application stop authority freezes the exact operation-owned State export, current
  attempt generation/session, policy and deadline. Durable Cancel receipt, terminal Cancelled and
  independent fresh safe-state evidence are separate gates. Mission holds and release/resume gates
  retain ownership; timer expiry works without Node input, confirmed evidence is monotonic, and
  legacy unverified stop strings migrate to manual evidence inside a startup transaction.
  SoftwareProcess assurance never establishes device stopping. The shared Controller wrapper
  schema lives in `core/state`; both runnable binaries expose read-only `--application-schema`.
- ADR-0110 adds explicit safe-state v0.3 original-software-worker exit evidence. The Local EAIOS
  reaps the original process and publishes its instance/PID/exit code plus complete Group attempt
  generations; terminal rows and Cancel flags alone never prove exit. Natural Failed/Completed
  reconciliation preserves the original Runtime result and does not invent a Cancel receipt.
  Cancelled retains its durable receipt gate. Unified wrapper v41 fences this authority, retaining original
  frozen coverage across restore; software proof never claims device stopping. The offline actual
  Controller/two-Node/owned-child gate is `tools/quality/check_process_stop_evidence.py`.
- ADR-0103's Mission HTTP command journal atomically links Request saves to the exact authenticated
  caller/tenant/method/path/key and immutable progress evidence. `/v1/http-commands/observe` and
  `/v1/http-commands/reconcile` never re-execute create, model calls or Controller submission.
  Interrupted outcomes remain explicitly uncertain. The local SQLite HTTP profile owns one process
  lock; closing the server waits for its workers before releasing that lock.
- ADR-0081 adds bounded opaque checkpoint deltas in `core/state/src/checkpoint_store.rs`.
  Exact schema/sequence/revision/digests, atomic compaction and transaction-pending cache rollback
  preserve the complete authority snapshot. Chain storage fences old binaries even for zero-event
  revisions. Default storage remains full; incremental is explicit, and readonly inspection
  reconstructs the current result. It does not provide complete event reducers or control replication.
- State is not a Global Truth store. Records distinguish Node/World/RoboGuide objects and
  Desired/Committed/Reported/Observed/Derived/Belief semantics, retain source/channel/time/TTL,
  and never collapse independent sources implicitly. The Controller State API is a read-only
  federation over existing authorities.
- ADR-0103's identity/entry slice introduced Controller wrapper v29; ADR-0104 advances it to v30. Control persists the Node
  registry, stable operator grants, immutable Mission tenants and explicit source-bound migration
  receipts; Integration consumes committed lifecycle projections and captures the actual TLS leaf
  digest/notAfter independently of optional diagnostics. Existing sessions recheck revocation and
  expiry on ingress/commands. Matching/Proposal/Commit/Bind/Recovery/Rebind/continuation check tenant
  ownership; lifecycle Commit requires current State. Attestation verifies real signatures, nonce,
  exact PCR selection/digest and original budgets, retains full evidence and rechecks on restore;
  pinned AK admission never establishes manufacturer/physical origin. Mission Service stores
  revisioned grants with stable principals so certificate rotation does not repeat idempotent
  commands; legacy tenant migration is explicit. Empty identity registration is not device facts.
  `tools/quality/check_identity_processes.py` exercises real Controller mTLS/admin/restart with zero
  registered Nodes. Memory scoped content and Replica rotation/upgrade remain F4/F5 work.
- ADR-0104 adds explicit tenant/source/schema/TTL/conflict/condition consumer policies in Control.
  Match/current-State Commit/Bind/Rebind/continuation/outbox readiness and application satisfaction use
  current evidence; Bind checks Commit's policy identity and legacy State-free APIs cannot bypass it.
  Registry commands retain expected revision, canonical digest, original principal and receive-time receipt
  in the authority transaction. Wrapper v30 and event codec v21 fence earlier binaries.
  Explicit scalar Belief and bounded linear-Gaussian CI preserve raw event evidence and lineage;
  confidence never becomes variance, duplicate derivations never renew TTL, old Node epochs cannot
  authorize restored Belief, and unavailable/conflicting/covariance-free data remains unknown.
  Generic verifier sources freeze per accepted Task, bind complete current attempts/plan/predicate,
  verify optional required CAS bytes, preserve original deadlines and keep local completion distinct.
  Continuous expiry/revocation uses whole-Group stop/hold; late terminal reports remain incidents.
  MI Request SQL atomically retains original code/config/Catalog/Prompt/dependency/provider-call
  provenance, with bounded readonly pages and configuration fences before draft reuse. Legacy original
  absence remains unavailable. The actual POSIX compute/CAS/independent-recompute/restart check in
  `tools/quality/check_state_verifier_processes.py` proves software paths only, never device safety,
  hardware identity, physical continuity or overall SoftwareComplete. F4–F10 remain mandatory.
- Memory is separate from realtime State. Execution, Spatial, Semantic, Experience, and Artifact
  manifests retain local ownership and use shared discovery plus selective CAS-backed exchange;
  discoverable metadata may remain content-local and no full replication is implied.
- Memory Scope, Visibility, and Placement are independent: Scope limits semantic consumers,
  Visibility governs catalog discovery/content exchange, and Placement is provider-qualified replica
  evidence. `Local + Discoverable` is valid; visibility never broadens scope, and an Artifact
  reference never proves node-local placement.
- Configured Memory workflows are the Local Memory Provider integration boundary; a real EAIOS
  retains semantic and backend-storage authority. `FilesystemMemoryLedger` is only the RoboGuide
  Node immutable-manifest ledger, rebuildable JSONL index, and workflow-free reference fallback;
  configured EAIOS imports do not copy payload bytes into that ledger.
- ADR-0105's preparation slice adds MissionPlan v0.9 semantic-only Memory requirements and
  Node Contract v0.9 / config v0.10 (catalog v0.12). Control selects only a current operation-owned
  receiving provider after binding. Application retains the original context, policy/membership,
  source session, imports, probe generations and budgets before outbox delivery. Node Prepare ACK
  precedes import; actual original-backend availability precedes Execute, with a whole-Group pending
  prerequisite barrier and final receiver checks. Node journal v9 / Controller wrapper v35 / inner
  v22 fence old binaries. Receiver Linux boot/monotonic deadlines survive process restart without
  renewal. Revocation persists before ACK, even before Prepare; streamed acquisition rechecks
  current permission and receiver budget per bounded write. Restore fences original outstanding
  grants. Unknown import reconciliation uses bounded read-only original-provider queries with
  backoff and never reimports. `tools/quality/check_memory_preparation_processes.py` uses two real
  software Nodes, actual TLS/files/SQL failure/CPU hashes and independent verifiers; no device facts
  are fabricated. Full Group lifetime/handoff, typed-map consumption, active-map/GC and F5–F10 remain
  required; this slice does not establish hardware continuity or overall SoftwareComplete.
- Typed-map byte imports retain complete original Spatial provenance in
  `MapMemoryReplicaRecorded`, keyed by selector/Node/consumer provider. Artifact writer ordering and
  replay require the exact published source; no generic manifest alias is created. Memory API byte
  `replicas` and map-workflow `map_replicas` are separate evidence. Controller wrapper v36 / event
  codec v25 fence old writers. Byte placement never proves active-map selection or localization.
- ADR-0106's current-use implementation negotiates Node Contract v0.10/config v0.11/catalog v0.13
  with preparation v0.2; original v0.1 never carries hidden use authority. Controller wrapper v37
  and Node journal v10 retain separate renewable use commands, original issue/receive budgets,
  provider proofs and irreversible revocation. Node/backend share an explicitly configured actual
  Linux kernel/time namespace and private same-user Unix endpoint. Backend restart fences old
  grants without replacing their original receipts. File jobs durably admit their original compute
  budgets before bounded owned background workers; duplicate HTTP commands do not start another.
  Current-use receipts are not physical stop proof. Full lifecycle/handoff, active-map/GC and later
  stages remain mandatory until their complete conformance records pass.
- ADR-0106's scoped release slice advances the shared Controller/supervisor wrapper to v38.
  Local completion may record AwaitingSatisfaction while only that Task's original context/provider
  revoke ACKs gate normal release; live peers retain permission. Whole-Group cancellation/failure,
  final negative verifier and recovery retain all original receiver/provider fences, separately from
  physical stop proof. Revoke proofs pin the original backend instance/contract even with empty
  import IDs. Application MemoryDispatchPermit retains the earliest preparation/availability/use
  deadline; each Execute send rechecks all pending Group inputs with a fresh local clock. No-Memory
  Groups do not acquire extra clock reads. Real file conformance uses two enrolled software Nodes,
  mTLS/CAS/independent CPU verifiers and original-budget restart; it creates zero device facts and
  does not close full Group handoff, partial-Unknown reconciliation, F5-F10 or HardwareEvidencePending.
- ADR-0107 adds per-original-provider revoke progress and independent readonly use queries.
  Initial Unknown receipts and effect budgets remain immutable; confirmed backend replies are reused,
  and one failing provider never skips independent peers. One explicit observation session per revoke
  has a frozen five-minute/sixteen-generation bound; original GET intents persist before I/O and never
  create control/import effects. Current owner/session/tenant checks gate evidence consumption; late
  results remain history. Query views are paged and bounded. Config v0.12/Contract v0.11/catalog v0.14,
  Node journal v11, wrapper v39 and codec v26 fence older writers. Content revoke proof remains separate
  from device stop, physical continuity and overall SoftwareComplete.
- ADR-0108's application Group Memory handoff freezes both Control memberships, the complete
  original bound attempts, policy revision, stable principal/tenant and original five-minute deadline.
  Source independent stop confirmations and all original context/provider revoke proofs precede
  immutable scoped-child publication; the original source owner, bytes and production provenance
  remain unchanged with full parent lineage. Original target import/probe/use and current State are
  rechecked at explicit commit before Execute. Pending/manual holds retain ownership; source never
  resumes automatically. CAS parent-reference exceptions require the actual original child import
  per chunk and never authorize ordinary aliases. Node Group exports use bounded live original
  journal contexts, with actual Controller provider/member/session admission. Complete receiver
  proofs survive grant pruning. Later accepted Tasks require complete original receiver retirement,
  fresh Control binding/membership and their own new preparation/use; initial grants never renew.
  A post-commit original-delivery fence retains its original commit receipt and proof. Wrapper
  v40/codec v27 fence older writers. SoftwareProcess worker
  exit remains distinct from device stop, physical handoff and overall SoftwareComplete.
- Generic replica durable identity is exact `(MemorySelector, NodeId, ConsumerProviderId)`; admission,
  event replay, projections, and APIs preserve that provider dimension, and accepted evidence remains
  monotonic after Imported. Explicit application-owned selective-import commands and bounded
  original-provider queries are durable; discovery never authorizes automatic replication.
- ADR-0105's current continuity slice negotiates Node Contract v0.7 / config v0.8 over Protocol
  v0.4 (contract catalog v0.10). Original workflow/connections, actual backend instance, complete
  command and manifest metadata persist before import effects. Typed durable original-provider
  completion is mandatory in this profile. Unknown fences replacement provider/selector IDs;
  queries retain original generations/deadlines/counts and never repeat import or a query ID.
  Node journal v7 uses readonly legacy views to reject actual v6 binary writers; Controller
  wrapper v31 and event codec v22 fence earlier software. Late/changed-ownership query evidence is
  history only. Replica Imported history never grants current availability or Task satisfaction.
  The shipped immutable-file provider and process conformance use actual files/SQL/OS processes,
  zero devices and no model/simulator. Full Group authorization, revocation/GC, active-map and
  distributed Spatial activation/use remain required F4 work; this slice is not overall completion.
- ADR-0105's content gate adds explicit Control policy/history and stable Artifact certificate grants.
  Actual binding changes advance Group membership generation; historical absence stays unavailable.
  Import intents retain original tenant/provider/policy/membership and authenticated submitter.
  Artifact writes recheck actual TLS/grant authority under writer ordering; blob reads recheck per
  bounded chunk. Actual complete staged bytes are hashed/fsynced before a durable upload proof;
  existing CAS hashes and new manifest aliases never establish byte ownership or broaden scope.
  Wrapper v32, inner checkpoint v21 and event codec v23 fence old readers. Upload history remains
  protected from archive deletion. `contracts/memory/authorization-v0.1/` and
  `tools/quality/check_artifact_authority_processes.py` define the software/API slice; no Node or
  device is invented by its certificate/upload check. Node-wide Group grants/revocation ACK,
  pre-Execute Memory readiness, full handoff, active-map/GC and complete Spatial consumption remain required
  F4 work. Do not claim complete distributed Group authorization from these current gates alone.
- Operator HTTP mutation transactions retain an actual-transport witness through the real writer gate.
  Current leaf expiry, committed/deployment grants, principal, role, tenant and Mission ownership are
  rechecked after acquiring that mutex, before candidate/SQL mutation. The same guard spans Commit or
  rollback; no nested/fake mutex grants authority. Registry SQL hands the Tokio worker back; other
  blocking/degraded-read paths remain F10 work. `tools/quality/check_identity_processes.py` uses actual
  HTTPS, SQLite and inotify to observe original grant reads, queue work, revoke the leaf and verify
  that no second registry revision commits. It registers zero Node facts.
- `core/orchestration/` owns complete MissionPlan acceptance, Mission-level Group
  creation, DAG-driven TaskExecution readiness, and explicit Mission completion.
- ADR-0092 fences the reviewed reliability slice: wrapper v26 and failure-window event codec v19
  retain at most three rolling ten-minute failure samples. Same-outcome replay and rejected resumes
  are not new failures; legacy samples remain unavailable, and unreviewed quarantine never expires.
  Operator mutation routes authorize certificate-mapped roles before application mutation; headers
  never grant authority. Raw loopback defaults to operator; a development administrator requires an
  explicit startup flag and cannot be combined with mTLS or remote binding. Replica clients pin the
  exact target leaf before sending frames, and startup verifies the local member identity.
  Local archive uses bounded segments, immutable sidecars, a durable paged manifest index and managed
  SQL transactions. Catalog/Memory/localization replay evidence cannot be deleted until a complete
  snapshot/archive-replay contract exists. Active/Unknown and replicated maintenance are refused.
  Recovery view v0.2 separates current blockers from retained history and exposes actual attempt IDs;
  its sequence is guidance. Software tests do not establish physical continuity or E6 readiness.
- ADR-0082 adds Orchestration-owned durable logical priority/aging and bounded round dispatch.
  Resource deferrals preserve first waiting ordinals; actual new bindings/preparation consume age.
  Due Control windows retain precedence. Defaults are priority 128, aging per 8 logical turns and
  at most 32 Task attempts per input/timer. Deployment admission limits (128 nonterminal Missions,
  4096 declared slots) count holds/cancellation, reject before Group creation and never revoke
  ownership. Operator priority updates persist through the existing application transaction.
- Orchestration scheduling dispositions are typed: deployment shortages remain observable,
  durable deferrals, bound Actor reconciliation remains Control-owned, and invalid contracts
  remain separate from internal failures. Application dispatch never parses diagnostics to
  decide retry policy; one Mission's current entity cardinality shortage cannot stop the timer.
- Control reservations remain the sole commitment authority; Allocation State is
  a whole-view observable projection that may lag and never grants or revokes ownership.
- ADR-0077 adds Orchestration-owned, durable Mission execution isolation for conclusively local
  typed contract failures. Application candidates and event savepoints roll back together; shared,
  Control and persistence errors retain fail-closed behavior. Holds retain physical ownership and
  raw evidence while fencing new Execute and derived work. Explicit generation-bound resume uses
  Control's current eligibility rules and commits before delivery; cancellation retains its stop rules.
- ADR-0079 adds a production exact-Task completion-deadline violation source. Runtime persists the
  first terminal Controller receive time; Orchestration checks accepted timing, and application
  TaskOutcome alone admits the proven Mission-local hold. Queue delay, replay or restore never
  refresh that time. Missing legacy timing remains unavailable. This observation contract neither
  proves physical deadline violation nor authorizes stop, resource release or automatic repetition.
- Resource-bearing Commit requires current State and revalidates every selected ResourceId's
  Node, kind and capacity before any mutation. State-free compatibility Commit accepts only
  zero-resource proposals without independent operation constraints.
- The default MI output uses `roboguide.mission-plan/v0.8` (ADR-0040); explicit v0.9 adds semantic
  Memory prerequisites with the preparation contract above. Mission Actors are declared once,
  ContextRoles reference Actors, and TaskRoles reference ContextRoles while declaring multiple exact
  capability requirements, independent semantic ExecutionIntent, resources, Mission timing
  constraints, expected effect, and satisfaction evidence basis. Runtime/State duration estimates
  are separate source-aware Scheduler evidence. v0.2-v0.7 remain compatibility inputs; their
  `execution-report` basis does not claim independent physical-world verification.
- v0.8 Context executor constraints refer to distinct PhysicalEntityIds, not distinct NodeIds.
  Deployment owns a revisioned entity-to-Node registry; Control validates it at Commit/Bind and
  reacquires it after checkpoint restore. The current one-entity-per-Node routing profile is an
  explicit Node Protocol limitation, never a Mission Actor identity rule. Grounded entity refs
  must come from admitted fresh Mission evidence, not invented provider output.
- Control persists a registry identity/highest-revision/content-digest watermark independently
  of live topology and bind-time provenance. Restore still requires deployment topology;
  historical physical-binding checkpoints without this watermark require trusted migration.
- Runtime successful terminal facts mean local execution completed, not that a Task or Mission is
  semantically satisfied. Control records `AwaitingSatisfaction` and retains bindings;
  positive Mission-declared evidence emits `TaskSatisfied`, then releases Task-scoped ownership,
  advances the DAG, and evaluates Mission completion. A final negative verifier emits
  `TaskSatisfactionRejected` and enters `SatisfactionRejected`; Mission policy may fail/release the
  Group without emitting `TaskExecutionFailed`, which remains reserved for local execution failure.
- Accepted-plan Execution Session v0.1 is immutable Group topology evidence carried with
  Runtime Execute through Node Protocol; it is not Mission semantics, a Node selector, or
  resource authority. The Habitat shared-world deployment admits either two independent
  Actors on two endpoints or one independent Actor whose Tasks reuse one endpoint and one
  reset world after each Control-owned Task release. Other topologies fail closed; benchmark
  success still comes only from Habitat's official metric. In a one-Actor segment, only the
  assigned endpoint calls its original Stage2 model. Unassigned endpoints use a scoped,
  model-free policy selecting the original EMOS wait skill and restore their CrabAgent after
  the segment; two-Actor assignments retain both original model paths. See ADR-0045.
- Execution Relation endpoints are exact logical `(TaskId, RoleId)` slots inside one Context,
  never NodeId or adapter handles. Runtime resolves them to current attempts, persists live
  relation state/fences, and emits evidence; Control retains commitment and recovery decisions.
- The current executable relation profile contains `RequiresActive` and `SharedSpatialReference`.
  Strong localization evidence must match the current attempt, current Node owner, immutable map
  revision, and frame; other typed relation syntax fails implementation preflight before Group
  creation rather than remaining an indefinitely `Unknown` execution.
- Mission Actor is logical metadata, not a physical-node selector. Deployment-owned
  actor placement constraints may narrow first-use Control Matching, but create no
  reservation or ActorBinding before Proposal -> Commit -> Group Bind succeeds.
- Runtime observation ingestion normalizes `NodeGateway.status()` into reported
  health and separately records RoboGuide-observed liveness; it does not trigger
  reconciliation or automatic recovery.
- `core/runtime` owns the transport-neutral live execution registry, stable execution
  identity, logical-slot versus physical-attempt history, durable command intents, ordered fact
  reduction, recovery-required fencing, and its checkpoint.
  `core/orchestration::IntegrationRuntimeBridge` is the Controller composition facade
  and must not keep a second authoritative execution map or directly mutate Task lifecycle.
- Runtime `Unknown` means recovery-pending physical ambiguity, never terminal Task or
  Mission failure. Integration persists the evidence; application orchestration applies
  Runtime lifecycle transitions, while Control retains recovery decisions.
- Observation time semantics preserve source-local `NodeStatus.observed_at` while
  State ordering and Control freshness use RoboGuide-local `received_at`; do not
  compare independent source clocks or claim distributed clock synchronization.
- ADR-0076 adds exact-session continuous liveness evidence projected by Integration and admitted
  only by Control inside application transactions. It does not refresh health or acknowledge queued
  raw facts. Process-local session anchors clear on restore; expiry/route-loss fences require new
  registration. Bridge ingress preserves original receive time while decisions use fresh local time.
- State checkpoint restore preserves each record's original `received_at`; restart must never make
  expired evidence Fresh. Group views and relation evidence use the same persisted receive-time
  semantics.
- Assigned-node reconciliation lives inside `core/control`, reuses the shared
  eligibility predicate and existing Group lifecycle APIs, and consumes an
  externally supplied recovery proposal; it never selects a replacement node.
- Recovery reassignment follows role-scoped Match -> Propose -> Commit -> Rebind:
  candidate matching may be empty, proposal creates no reservation, commit uses
  the single Control reservation authority, and rebind requires commitment.
- Explicit cross-entity Actor takeover is a separate Control authorization (ADR-0070), never an
  ordinary recovery side effect. It binds exact blocked Group/Task/Role, source and standby physical
  entities, registry revision and evidence digest; Match/Schedule/Proposal/Commit remain mandatory,
  and Rebind atomically updates ActorBinding only after current-attempt stop proof is retained by the
  application. Grounded Actors and fixed placement do not migrate. Application admission lives in
  `application/actor_takeover.rs`. Runtime retains the requested target in the original stop row.
  Check both HTTP orderings with `tests/fact_batch/actor_takeover.rs` before changing this path.
- Committed-but-not-bound recovery assignments are Control-owned pending
  commitments keyed by Group/Role; Rebind consumes, Abort releases replacement
  resources, and terminal Group release removes all related ownership.
- `core/control/src/scheduler.rs` implements the stateless deterministic bounded joint `Who should /
  Where / When` policy over supplied Candidate Sets and immutable Control calendar snapshots. It
  backtracks across Role/Node/exclusive-resource/time choices but does not re-run eligibility,
  validate proposals, commit resources, or mutate State/Groups. `units` is a minimum selected
  resource capacity, not divisible quota.
- Control durably owns future Ready-Task scheduling intervals and their generation. Due intervals
  re-run Match -> Propose -> Commit -> Bind before dispatch; activated intervals are planning
  evidence beside the existing physical reservation authority. Overrun becomes open-ended
  occupancy and never preempts running Local EAIOS work. Normal and recovery Commit both reject
  conflicting future intervals; Recovery reads the same calendar snapshot but does not create a
  future reservation. Scheduled activation requires exact committed Role coverage and a live
  selected/latest/deadline-derived activation window. Window-missed deferrals are durable and
  deduplicated per Task and leave automatic timer dispatch so one Mission cannot terminate or spin
  the application timer.
- ADR-0084 permits explicit higher-priority Orchestration requests to preempt only an exact-generation,
  unactivated/unbound/uncommitted strictly future interval. Current due windows, held Missions,
  Context resource ownership, physical bindings and pending commitments reject; original waiting age
  and plan remain. Typed codec-v17 evidence and candidate/calendar changes commit together. No stop
  or immediate Execute is authorized; running preemption remains a separate stop/repeat/handoff gate.
- `core/artifact-store/` contains the filesystem implementation of the transport-neutral
  ArtifactBlobStore port; it stores opaque bytes and does not own map, task, or execution policy.
- `core/integration/` owns the formal gRPC Node Protocol v0.4 transport;
  `core/node-service/` owns node-side lifecycle, configuration, durable execution
  continuity, and the declarative Local Integration Engine.
- `core/integration/` contains only formal Node Protocol wire/session/router code;
  Controller composition and the Runtime bridge belong to `core/orchestration/`.
- `ports::NodeProtocolPolicy` freezes transport lease and application-completion timing; optional
  transport-neutral diagnostics preserve exact ingress metadata without granting authority.
  `apps/integration-server/src/diagnostics.rs` owns bounded, default-off local JSONL observation;
  observation loss cannot change facts, checkpoints, ACKs or scheduling. See ADR-0075.
- Node Protocol `Registered` and sequence `Ack` mean Controller application authority plus durable
  checkpoint acceptance, not transport receipt. Integration waits on an application completion
  envelope but never makes the Control/State/Runtime decision itself.
- ADR-0080's application `fact_batch.rs` processes ordered inputs under distinct input and Mission
  savepoints, sharing only the final checkpoint/Commit. Registration/update/route-loss are independent
  barriers. Batches default to at most 8 inputs within one 2ms coalescing window (bounds 32/5ms);
  `ROBOGUIDE_FACT_BATCH_LIMIT=1` restores single-input behavior. Rejected exact sessions are fenced
  before post-Commit outbox delivery; SQL/shared failures abort the entire uncommitted batch.
- Node config v0.7 separates exact capability profiles from canonical operation workflows. Every
  profile owns typed scalar attributes plus one fixed readiness observation; Node Service observes
  before Register and emits complete RegistrationUpdate snapshots on change. Node Contract v0.6
  preserves these profiles plus exact canonical Operation Support through State into Control
  Matching. Operations independently map
  semantic `ExecutionIntent` to Local How. Node config v0.2-v0.6 remains an explicit combined
  declaration compatibility input. The config also declares fixed State exports and Memory
  providers and optional provider-local discover/export/import workflows; v0.2-v0.4 normalize
  those declarations to empty and v0.5 providers remain metadata-only. Optional v0.6+
  peer-channel observers use fixed read-only routes and configuration-owned LocalSystem
  identity; their response observes established endpoints and never requests transport setup.
- Node Protocol v0.4 with Node Contract v0.6 carries complete capability-profile,
  operation-support, and State/Memory
  provider snapshots, semantic invocation objective/operation/parameters, bounded periodic State
  observation batches plus identified peer-channel readiness facts. Local EAIOS establishes the
  actual peer channel; Controller verifies Node/LocalSystem/committed ContextRole ownership, and all
  logical peers must provide non-expired receive-relative acknowledgements for one
  instance/profile/schema before Runtime marks it Ready. Expiry, route loss, and restart fence it;
  a bound waiting Task remains durable Ready for later dispatch. It also carries immutable Execute/
  Cancel command identities and Node-journal receipts; receipts prove durable command admission, not
  execution outcome. Sampling failure only causes
  staleness and never changes health, readiness, execution lifecycle, or recovery. The v0.2
  endpoint is rejection-only.
- `integrations/` contains deployment-owned Local EAIOS adapters (for example the
  Robonix map adapter and Habitat Local EAIOS bridge); these adapters own vendor calls,
  simulator calls, and local file layout only,
  and must not become a second Control, Runtime, State, or Node Protocol authority.
- [Shared passage ordering](integrations/space-coordination/README.md) is opt-in. Resolve each
  task's coupling mode from its Context when omitted or null. Only crossings request ADR-0209
  Space. Keep admission with Control and collision avoidance and stopping with the local robot.
  Run `python -m unittest discover -s integrations/space-coordination` from the repository root.
- `integrations/spatial-provider/` owns actual CPU file geometry in an independent Python 3.11 /
  Open3D 0.19.0 runtime. Inputs freeze exact bytes/units/frames and original bounded process work;
  verified FPFH/RANSAC, ICP and pose-graph transforms produce observed-point immutable tile bundles.
  Parent revisions remain unchanged, unobserved space stays unknown, and metrics never become
  covariance or current Node localization. Original-job retries are readonly and never rerun native
  computation. `tools/quality/check_spatial_provider_files.py` verifies attributed actual files,
  independent coordinate truth, units/loop/incremental and adversarial failures with zero devices.
  The root environment tests pure contracts only; do not install native geometry into MI.
  The explicit planar occupancy profile has separate SE(2) search/ICP/graph and conservative cell
  coverage policies; missing cells remain unknown and contradictory observations remain conflicts.
  `contracts/spatial/file-provider-v0.1/` contains the five structural JSON schemas. The once-only
  worker binds the actual original Linux monotonic clock/boot before source acquisition; audit wall
  rollback, reboot and another host cannot renew work. Completed original proof remains readonly
  after reboot. Its private Unix HTTP service retains the actual backend UUID and original attempt
  identity; cancellation needs actual original worker exit and remains software-process evidence.
  The deployment generator declares arbitrary Node IDs and semantic output profiles, never devices.
  `tools/quality/check_spatial_node_processes.py` exercises maintained Node workflows, actual CAS,
  an independent source/tile verifier and Controller/Node restart without another worker. The explicit
  mTLS profile uses actual enrolled software Node credentials and scoped Artifact/Operator principals.
  Config v0.9 / Contract v0.8 / catalog v0.11 carry original provider-bound map v0.2 publication.
  Runtime freezes dispatch-time contract/session/provider declarations outside semantic model input;
  retry/restore retain original unavailable fields. Changed declarations/session fence new Execute;
  catalog publication rechecks original completed build and exact live publishing attempt under the
  actual writer gate. Node journal v8 retains v7 table layouts/views but rejects the actual v7 binary;
  wrapper v33 and map codec v24 independently fence old writers, including zero-event metadata.
  `tools/quality/check_spatial_upgrade_gates.py` checks actual archived binaries; the independent
  schema checker uses pinned jsonschema outside MI. Complete Group/pre-Execute/active-map/GC and
  current availability and lineage remain required F4 work.
- Memory authorization v0.2 additionally binds complete typed-map metadata; raw Spatial provenance
  is checked by Control, and generic projection-only reads/imports cannot strip that requirement.
  Explicit v0.1-to-v0.2 narrowing retains immutable original digests/history; removing or changing a
  typed binding and schema downgrade reject. Wrapper v34 fences older writers, including zero-event
  registry changes. Positive software conformance uses real mTLS, CPU files and independent readers;
  it never establishes device identity, physical continuity, active-map or Group preparation.
- The C1-S0 Habitat bridge supports existing `mobility.navigate@v1` without changing Core schemas.
  It keeps EMOS/Habitat dependencies in their independent Conda environment, maps semantic
  destination to the existing local Oracle navigation action, owns one persistent simulator process
  behind a responsive loopback HTTP facade, and reports terminal state only from the local execution
  outcome. Cancel acceptance is not `CANCELLED`. Node Service reacquires bounded transient status
  observation failures using the durable local handle and never redispatches Execute; budget
  exhaustion remains explicit physical ambiguity. The Controlled backend injects the
  Control-owned assignment at the EMOS Stage1-to-Stage2 boundary and binds its one navigation
  target in the execution-scoped Provider tool schema. It runs the original EMOS
  `MultiLLMPolicy`, `HierarchicalPolicy`, and skill stack, with original `CrabAgent` for assigned
  endpoints, without rewriting a model-selected action; the independent Contract Guard still
  rejects wrong targets. Local skill
  completion,
  benchmark PDDL success, episode termination, and RoboGuide Mission outcome remain distinct facts.
  Controlled Stage2 uses deployment-owned observed local skill feedback (ADR-0069):
  exact call/agent/invocation-bound receipts distinguish completion, budget expiry,
  interruption and unknown rather than returning synthetic success before execution.
  Original termination methods execute once; existing post-step local terminal facts
  may supersede earlier policy-input evidence. This changes local model input, not
  selected actions, robot abilities, simulator/model budgets or official truth.
  The opt-in bound relocation feedback v0.5 retains sparse exact-object arm/grasp
  observations and existing peer canonical scopes. Current exact grasp separately
  refreshes action admission before model input and dispatch, without clearing pending
  skills or rewriting failed receipts. Missing reads remain unknown;
  geometric distance or repeated failures never establish manipulation infeasibility.
  Original peer messages cannot transfer Control-owned Tasks. Completed model-free
  idle recipients are withheld and raw requests fail before dispatch; wait completion
  is neither delivery acknowledgement nor peer action evidence. Navigation and
  disabled binding retain their previous inputs and tool contracts.
  It grants no Control, Task satisfaction or MI replanning authority and must be
  disclosed separately from the original native EMOS feedback path.
  Optional physical diagnostics v0.7 additionally tap the original pick/place arm,
  workspace-clipping, FK/IK and gripper calls once with unchanged arguments/results
  and exceptions. They add no solver, simulator, grasp, contact or RNG call, retain
  bounded vectors/calls and pending failed-step evidence, and remain diagnostic-only.
  The shared-world adapter freezes the exact Node-config floor-transition facts in a digest-bound
  deployment snapshot and checks actual reset-state semantic regions before Stage2 acts. Only an
  explicit incompatible assignment fails locally; unresolved region evidence remains unknown and
  does not prove route feasibility or authorize adapter-side reassignment. See ADR-0046.
- The explicit independent-live/v0.1 Habitat deployment supports one to four source-bound
  endpoints and at most 32 independent Task/Role slots with sparse dispatch and Task reuse.
  Roles in one Task use distinct logical Actors and capacity-one endpoints; Control alone
  makes their atomic resource commitment. Different Tasks may reuse an Actor's endpoint.
  Only actual Control dispatch activates an original Stage2 attempt; unassigned/completed
  endpoints use original model-free wait. Same-attempt native zero-action reinitialization
  is fenced by an instance hook, a disclosed Local How change. Relocation readiness may be
  a typed subset of the full world; no Drone manipulation is synthesized. Optional canonical
  observation.verify@v1 reads only existing detected(entity-ref) sensor caches: negative
  acquisition is not affirmative satisfaction and unavailable evidence is never invented.
  B1 deployment v0.3, feasibility v0.5 and Local How v0.9 carry exact source identity; legacy
  profiles, Core authority, common MI Prompts and official/Formal rules remain unchanged.
  New populations require physical/reset/archive release gates; the three-agent Task4
  native mapping remains unresolved. See ADR-0074 and the live deployment guide.
- The default-off Habitat relocation profile reuses canonical `object.relocate@v1` and
  exact object/source/destination through durable endpoints and shared-world IPC. Readiness
  requires loaded, observable original skills; the guard advances only on observed pick/place
  completion. Navigation is an intermediate step, not relocation success. Observed original
  place completion switches only the completed endpoint to original wait while its peer continues;
  this scoped model-free idle is disclosed as a controlled-arm difference. Both distinct-object
  dual-Actor and single-Actor sequential sessions reuse one reset world. Concurrent manipulation
  of one object, retained manipulation continuation and any_at-specific goal-region profiles
  fail explicitly. Navigation-only floor/progress evidence remains unknown for relocation;
  declared source identity does not prove actual source placement. Local completion, official
  PDDL, Task satisfaction and Formal admission stay separate. Task3 registration and episode-start
  source evidence and generic B1 runner wiring are implemented and offline-tested; real physical
  preflight remains pending. The explicit relocation deployment freezes original Habitat config
  and budget, run-local Node/MI profiles and fresh reset sources before the one production MI
  request. Prepare-only mode starts no service or world; relocation recovery is group-stop with
  unsupported continuation, never silently inherited navigation repeat support. See
  `docs/extensions/habitat-relocation-profile.md`; no Core contract or vendor source is changed.
  Explicit relocation publishes deployment feasibility v0.4 with a separate neutral
  operation-admission v0.1 profile binding reset object sources and configured endpoints.
  Navigation floor exclusions never prove manipulation feasibility. Common topology and
  exclusive resource requirements remain, and Control still checks current registration.
  The combined source digest fences restored candidate restrictions; v0.3 cannot enable
  relocation implicitly. See ADR-0071.
  Controlled shared relocation obtains Stage2 robot types from that frozen profile only
  after actual loaded-class verification; contradictory native resume identities reject.
  Missing resumes remain explicit gaps, never synthesized capabilities (ADR-0072).
  The separate default-off exact-object place completion profile (ADR-0073) binds
  canonical attempt/object/destination and actual grasp release through instance-local
  observation/termination hooks, with the original release action, 0.02m threshold and
  budgets. Local How v0.8 / feedback v0.3 disclose this controlled-arm difference.
  The enabled guard admits holding reset after observed skill exit and offers phase-bound
  navigation targets; it never fabricates placement, rewrites actions or changes official truth.
  `relocation_completion.py` owns these local bindings, never Control or Task satisfaction.
  B1 relocation deployment v0.2 explicitly selects completion binding while the generic
  adapter remains default-off. The runner freezes a run/input/deployment-bound requirement
  and checks actual child Local How v0.8 / feedback v0.5 plus loaded completion readiness
  before Controller/MI startup. Missing or contradictory evidence is a preserved harness
  failure, never invented benchmark truth. Offline historical feedback v0.4 keeps its
  original identity. Legacy v0.1 and navigation retain compatibility.
- Optional goal-region navigation is a deployment-owned Local How variant for direct
  conjunctive official `any_at` goals (ADR-0051). It preserves the exact model-selected
  entity and original Oracle control loop, but may select a different physical target
  point on the agent-specific navmesh after bounded route checks. It never changes
  canonical intent or official PDDL truth. The mode is off by default and must be
  disclosed as a RoboGuide-versus-native-EMOS arm difference when enabled.
- A separate default-off reset-route-support observer (ADR-0052) uses copied
  NavMeshSettings and a detached PathFinder after the existing reset. It queries
  only original/projected-center candidates, with at most 128 records and 256
  path queries, and never primes action caches, samples RNG, or scans mesh vertices.
  The digest-bound artifact distinguishes static witnesses, bounded misses, and
  unavailable evidence. It is diagnostic-only: no MI input, Actor-wide exclusion,
  Control authority, Formal admission, or benchmark change. Opted-in B1 preflight
  checks identity/source/geometry and attributes archival failures to the harness.
- An independently enabled initial-operation preference consumer (ADR-0053)
  projects positive reset witnesses into exact-intent costs. The Controller
  compares bounded initial endpoint combinations; Control admits transient
  Task/Role ordinals and Scheduler only reorders current eligible candidates.
  Unknown costs never exclude a Node. The first successful Bind discards the
  Mission's preferences, expiry restores stable order, and recovery/restore
  never renew reset evidence. This is an opt-in initial policy, not MI input,
  resource authority, route feasibility proof or automatic terminal replanning.
- Optional reset-route geometry (ADR-0062) reads only the detached starting
  component under explicit retained-array, triangle-work and processing limits.
  Full triangle interiors, reference-offset rotation and boundary uncertainty
  distinguish static intersections, scoped disjoint geometry and unknown.
  Opted-in B1 requires identity/source/budget consistency and the v0.2 archive;
  the separate initial preference consumer may rank scoped misses after exact
  source checks but never exclude a Node. MI inputs, operation intent, physical
  navigation parameters, Core contracts and Formal admission stay unchanged.
- Optional initial-support feedback (ADR-0066) is a read-only Controller
  projection for the first fresh-world admission. It binds the exact generated
  plan and source/Local How/lifetime, inspects existing Control eligibility on
  a private copy and returns neutral logical-slot support counts without Node
  inventory. Complete scoped disjoint combinations may hold the reviewed
  Request under an explicitly enabled deployment readiness policy; bounded
  misses and unknowns never independently block. Explicit retry rechecks the
  same plan by default, with no model regeneration, reservation or automatic reassignment.
  Recovery evidence v0.2 durably fences interrupted queries. Attributable holds
  remain Formal system failures with benchmark unavailable. The neutral schema
  lives in `contracts/mission/initial-operation-assessment-v0.2/` (v0.1 archives remain readable); public Request,
  MissionPlan and Core authority are unchanged, and defaults remain off.
- Optional pre-submission MI deployment reconsideration (ADR-0067) uses exact-plan
  assessment v0.2 with bounded query-time exclusion counters, never live inventory.
  The configured Responses Repairer proposes recheck, complete draft revision or
  wait under durable, nonrenewable count/time bounds. Revisions re-enter full
  validation, Reviewer, risk approval and Control preflight. Identical feedback,
  source/context change, expiry and restart cannot renew calls; ambiguous submission
  permits existing read-only reconciliation only. Immutable session v0.1 is carried
  by observations v0.4 while public Request/MissionPlan stay unchanged; zero attempts
  keeps the unchanged-plan path. This is not execution-time replanning or proof of
  model semantic fidelity, physical feasibility or benchmark success.
- Optional step-aware NavMesh resolution (ADR-0063) is a default-off Local How
  profile, separate from diagnostic observation. Active navigation and reset
  observation use identical copied settings; vertical cells may be refined to
  preserve declared positive climb, with explicit minimum-resolution/refinement
  limits. Robot dimensions/climb/slope, canonical target, original Oracle control
  and official PDDL remain unchanged. Local How v0.4 and action evidence v0.3
  disclose the arm difference from original EMOS; paths never prove success.
- Optional spatial route arrival (ADR-0064) is a separate default-off Local How
  controller for the existing differential-base motion profiles. It preserves the
  exact entity, copied mesh/ability and original thresholds, velocities and budgets,
  but follows the route until 3D proximity before facing the entity. Missing or
  unusable routes fail explicitly; there is one original base dispatch per action,
  no extra model/action/Gym step and no external EMOS edit. Local How v0.5 and action
  evidence v0.4 disclose this change. Reset observation retains identical copied
  settings; bounded pre-motion decision diagnostics never become official truth.
- Optional live-reference goal-region arrival (ADR-0068) is a separate default-off
  Local How controller requiring the goal-region, step-aware and spatial profiles.
  It admits an actual routed point inside the unchanged goal region and permits
  local completion only when the actual PDDL reference is inside the existing local
  margin plus original point/heading conditions. Original speeds, abilities and
  budgets remain intact; missing/changed geometry fails before motion. Local How
  v0.7 and selection v0.6 disclose the arm difference. Reset observation retains an
  explicitly declared conservative stop-envelope probe; its bounded miss is never
  an exclusion. Official PDDL and Orchestration satisfaction keep their authorities.
- Enabled spatial route arrival now uses Local How v0.6 joint navigation preparation
  (ADR-0065): the vendor-decoded selected navigation actions prepare target/path/command
  before the original Gym step. Expected bounded preparation failure prevents that step,
  preserves Completed peers and retains exact canonical attempt attribution. Failure before
  the first physical step has no official benchmark execution result; reset truth remains
  diagnostic. Preparation initializes execution caches and may use the original target
  helper; it is not a read-only or RNG-neutral observer, a global impossibility proof,
  Control route authority or arbitrary simulator rollback. Disabled profiles retain their
  legacy paths; historical Local How archives remain supported.
- The shared-world child now performs its one Habitat reset before endpoint readiness, freezes
  a digest-bound, run-local negative feasibility matrix from actual agent starts, PDDL entities,
  and the exact Node-config floor facts, then reuses those observations for Stage2. The optional
  Controller deployment adapter intersects each logical Actor's exact-intent candidate Nodes
  with current Control eligibility; it does not select or bind an executor. B1 cross-checks the
  matrix against the frozen workload and source digests before Controller startup. The current
  paired endpoint profile requires one exclusive `space:1` slot per Role and one capacity-one
  slot per endpoint; unsupported topology or known candidate shortage fails before submission.
  A floor mismatch does not exclude a distance-based `any_at` goal that may be satisfied from an
  adjacent floor. Such reachability stays unknown until actual execution; the local post-assignment
  gate uses the same semantics. See ADR-0047 and ADR-0050.
- The Robonix map adapter exposes process health separately from exact capability
  readiness. Its startup-fixed ROS service discovery command is read-only and
  deployment-owned; execution requests must never supply commands or service names.
- The `apps/integration-server` application `deployment_sources.rs` owns concrete startup source decoding,
  `deployment_document.rs` owns canonical source identities, and `verifier_source.rs` owns the
  neutral immutable verifier codec. Existing candidate/plan/attempt/satisfaction consumers retain
  Control and Orchestration authority; no producer gets execution mutation authority.
- `apps/integration-server/` is the formal gRPC server composition root and
  `apps/roboguide-node/` is the configured node-side daemon composition root.
- `core/controller-replication/` owns OpenRaft-backed durable opaque accepted batches, FULL SQLite
  consensus storage and bounded replica RPC; the default profile is trusted-loopback, while
  ADR-0086 adds opt-in transport identity/envelope authentication. It never makes Control/Runtime
  decisions.
  `apps/controller-replica/` owns the opt-in static three-member supervisor and only its Controller child.
  Exact base/tail/profile and majority acceptance precede local SQL Commit/ACK; original epoch/quorum
  fences each Execute/Cancel. Promotion rematerializes complete metadata then restores Unknown and
  retained ownership without replay. Artifact/Memory bytes stay separate. See ADR-0083.
  Node config v0.7 optionally permits two bounded fallback Controller endpoints; session loss rotates
  fixed routes while preserving Node identity, command journal and Local EAIOS handles.
- Each node machine runs only `roboguide-node`; new Local EAIOS integrations use
  startup-validated HTTP, dynamic gRPC, or MCP workflow configuration and never
  add an EAIOS-specific code branch or RoboGuide-side service.
- `apps/real-node-smoke/` probes the formal Node Protocol v0.4 handshake by default; its explicit
  `--simulate-execute` mode submits a synthetic Mission through the Controller HTTP API, emits only
  synthetic lifecycle facts after formal dispatch, uses a session-unique capability contract so it
  cannot select an existing Node, and never performs hardware I/O.
- Execution commands carry canonical `ExecutionIntent`; Matching and Scheduler do not interpret
  objective or parameters, Runtime only routes them, and the configured Node Service operation
  workflow maps the intact intent to Local How. Node Contract v0.4 cannot silently drop a meaningful
  objective during compatibility routing.
- Spatial map bytes use the independent Artifact data plane. `MapId`/`MapRevisionId` references
  may be carried as opaque intent parameters, while digest verification and local staging belong
  to Node Service and the independent Artifact data plane. Node Protocol never carries map bytes.
- Strong localization verification uses
  `roboguide.localization-verification-evidence/v0.1`. Node journal persistence precedes remote
  delivery, Artifact HTTP records the evidence transition, and State distinguishes strong
  evidence from legacy `has_map=true` smoke verification. Real facade field mapping remains a
  hardware-validated deployment responsibility.
- `mission/` contains the Python Mission Intelligence package and its tests.
- Optional deployment planning input is startup-frozen abstract capability-class evidence plus
  versioned environment-authoritative world facts. The latter enters Grounding Context
  v0.3 with explicit unknown gaps and exact run/episode/scene/dataset identity; v0.2 remains
  compatible. Neither source grants MI live Node/Resource inventory or executor-selection
  authority. A Role feasibility constraint requires grounded task and world evidence; Control
  alone matches current Node registration and commits resources. After the existing single
  shared-world reset, planning-world evidence v0.2 may add an exact official geometric
  single-location witness for a joint terminal goal. It is a snapshot planning option, not a
  route, physical assignment, task completion, or benchmark outcome. See ADR-0044.
  The v0.4 producer revision `reset-entity-geometry/v0.4.1` derives region/floor facts from
  its same unrounded actual goal-entity geometry read, with exact current episode/scene
  binding. Missing or ambiguous current locations never borrow pre-reset floors; conflicting
  authored relations stay unavailable. Valid position evidence survives optional region errors.
  Wire fields, older source identities, robot starts and Control placement authority are unchanged.
- Deployment Planning Profile v0.2 may additionally declare canonical-operation reads and possible
  changes to documented neutral state domains. Mission emits an exact-plan/profile-digest-bound
  advisory composition review to Reviewer and Repairer; possible overlap is not a proven goal
  conflict, admission rule, physical binding, or official verifier result. Legacy v0.1 remains
  readable without inferred effects. These declarations never select Nodes or Physical Entities.
- `apps/mission-service/` is the Python Mission Request composition root. It owns text instruction
  ingress and durable deliberation state, then submits accepted complete plans to the existing
  Controller API; its Interpreter does not consume live Node/Resource inventory, and current
  provider absence is a Control scheduling condition rather than a Mission semantic rejection. It
  must not mirror execution lifecycle or choose physical nodes. Mission Request v0.4 captures one
  immutable, digest-bound Mission Grounding snapshot per deliberation from deployment-admitted,
  attributed World State payload schemas and Global Semantic/Experience/Spatial Memory metadata.
  `World` classification is not visibility: schema admission fails closed, its identity is retained,
  and native per-record consumer scope remains deferred. Nested evidence uses defensive-copy access,
  canonical restore ordering, bounded diagnostics/final bytes, and shared Rust/Python facade fixtures.
  Each captured context is immutable digest-addressed history, is retrievable by Request/digest, and
  must match the exact model-input Dialogue revision before use. HTTP protocol interruption remains a
  bounded-retry, fail-soft source gap. A Grounding gap is acquisition evidence rather than user
  ambiguity. `open_questions` contains only blocking Mission semantic uncertainty; reasonable
  defaults enter assumptions, Control/Local-How questions are excluded, and multi-question answers
  require an explicit current question identity for exact reply binding. It excludes live Node/Resource,
  lease, reservation, calendar, and Runtime-attempt facts; Memory metadata never claims content was
  read. Interpreter, Planner, Reviewer, and Repairer share the same snapshot, while Controller
  freshness and source provenance remain intact. Mission Request v0.3 introduced the separate
  Planner, Reviewer, and Repairer ports, persists revision-bound structured review evidence, bounds
  automatic repair, and routes missing user facts back to clarification instead of letting Repair
  invent them. Structured DialogueTurn history remains separate from internal review evidence, and
  context-aware approval rules persist the exact reasons bound to an immutable draft.
  Planner and Repairer strict provider schemas bind `mission.id` to the current Request;
  local identity validation remains authoritative. A violating raw/normalized draft is
  persisted as bounded rejected-draft v0.3 evidence and fails without regeneration or
  Controller submission; transport/authentication faults have no invented draft evidence.
- MI recovery observations v0.3 preserve typed, digest-bound recovery decisions outside the
  unchanged Mission Request v0.4. The Request Engine durably fences Controller submission before
  POST; ambiguous results allow only one read-only lookup per explicit retry, never another POST
  or dialogue replacement. Exact transmitted-body fingerprints and the durable Controller
  admission endpoint may reconcile acceptance; identity/status alone never proves it. The original
  POST fault stays intact. Only definitive 400/409/422 rejection permits unchanged resubmission.
  Unchanged-dialogue retries retain one frozen context; new dialogues archive the old review cycle.
  These observations do not grant physical-stop, resource, Runtime or execution-replanning authority.
  See ADR-0054 and ADR-0055.
- Optional operation progress uses the existing registered, operation-owned Node State export
  (`roboguide.execution-progress/v0.1`). Runtime retains bounded attribution/counters, original
  receive times and TTL; working, intentional waiting, blocked and unknown remain separate.
  A supplied stall interval interprets measured work only and never initiates recovery. See ADR-0056.
  The default-off Habitat navigation observer (ADR-0058) publishes bounded exact-attempt,
  operation-specific best-distance improvement via a fixed read-only HTTP workflow. Producer
  freshness is checked before State projection; wait has no counter, geometry gaps stay unknown.
  No progress observation proves arrival, official PDDL truth or safe independent Role stopping.
- Execution recovery is explicitly repeat-authorized with exact current owner and durable time/count
  bounds. Actual current-attempt Cancelled evidence precedes Control partial release and the normal
  Match -> Schedule -> Propose -> Commit -> Rebind path; Unknown and Cancel receipts retain ownership.
  Stopped-owner matching may retry the original eligible Node while preserving Actor authority;
  ordinary replacement matching still excludes it. Same-owner Rebind creates a new attempt once.
  Expired pending recovery Commit is aborted by Control; unavailable candidates remain observable
  pending. No automatic stall cancellation or execution-time MI plan rewrite is provided. See ADR-0057.
- Individual Role recovery additionally requires dispatch-frozen exact operation/LocalSystem support
  for isolated execution stopping and context-preserving repetition, unchanged in current registration.
  The bounded, closed LocalSystem metadata contract `roboguide.local-execution-recovery/v0.1`
  uses existing Node Protocol/Contract transport; legacy absence never grants support. Recovery Cancel,
  partial release, replacement Matching/Commit/stateful Rebind and Execute delivery recheck support.
  Default Habitat shared-world declares `execution-group` / `unsupported` and fails Role recovery
  before Cancel; normal dual endpoints and single-Actor next-Task execution remain supported.
  Recovery support is neither repeat permission nor physical-stop/resource authority. See ADR-0059.
  Optional default-off shared-world continuation retains the same world after actual joint
  cancellation (ADR-0060). Exact session/intent/new-attempt admission, unchanged simulator budget,
  a world-wide 16-continuation ceiling, completed-peer passive wait and restart-before-reset fencing
  belong to the Local EAIOS. Stop snapshots remain separate from final official benchmark evidence.
  Group continuation is separate from the existing isolated Role recovery API;
  neither local admission nor a continuation declaration authorizes
  repetition, resource release, reassignment or a new simulator world.
  Explicit Group recovery (ADR-0061) freezes the complete current attempt set and per-operation
  repeat permission with immutable time/count limits. Actual full-set stopping precedes Control
  revalidation of the retained original bindings, Actor identity, operation support and exclusive
  resources. No ownership is partially released; fresh attempts are prepared atomically and only
  delivered after checkpoint Commit and a fresh clock/support/current-set check. Completed peers
  remain Completed. The first profile requires one immutable independent Execution Session;
  migration and coupled semantic recovery remain unsupported. Ordinary Mission cancellation
  overrides the recovery round. Controller checkpoint v18 preserves the purpose and accepts
  older checkpoints with no hidden Group permission. Single-Actor retained-world continuation has
  real physical coverage; multi-Actor physical continuation remains unproven. Actual Controller/
  Node process conformance covers both all-live members and preservation of a Completed peer.
  The B1 launcher default-off `ROBOGUIDE_B1_RETAIN_STOPPED_SESSION` derives only run-local recovery
  metadata, validates actual Node configs, and freezes/compares byte identities against both
  adapters' bounded read-only support before registration. It never requests recovery by itself.
  `tools/quality/check_group_continuation_processes.py` owns optional zero-Provider, zero-simulator
  actual Controller/Node process conformance with synthetic Local EAIOS outcomes and fresh local
  logs/journals/checkpoints; its authored fixture plans are never B1 experiment results.
- Mission Responses adapters share a startup-frozen, configuration-owned satisfaction policy with
  reference/digest provenance. Generated verifier freshness must match that policy; absent policy
  supplies no numeric default. Verification names do not prove affirmative outcomes, and policy
  admission never proves generic verifier evidence will arrive. An optional, deployment-owned
  terminal verifier source now feeds exact Task/Role/physical-attempt evidence into the existing
  Orchestration satisfaction boundary; its official Habitat projection lives only in the Local
  EAIOS adapter, while Controller and B1 provenance validate the neutral source/verdict contract.
  Missing evidence never becomes local completion or benchmark success. See ADR-0039 and ADR-0048;
  MissionPlan, Grounding, and Control commitment authority remain unchanged.
- The B1 shared-world Mission config opts into authoritative-goal confirmation (ADR-0049):
  every DAG-terminal Task in a generated plan must use the exact full frozen goal and configured
  verifier contract with `verifier-evidence`. Prerequisites may retain `execution-report` for their
  own local effects. This is a Mission policy, not an Actor count, Node selection, or benchmark
  admission rule; unsupported goal syntax fails before a Provider call.
- `evaluation/` contains the RoboGuide Eval Harness, an independent evaluation infrastructure
  outside Core, Runtime, Control Plane, State & Memory Plane, and Local EAIOS. It owns
  ExperimentSpec contracts, external-process orchestration, run manifests/metrics/trace
  evidence, and the `roboguide-eval` CLI. It never imports EMOS/Habitat-MAS packages, never
  re-implements their internals, reaches external systems only across process boundaries
  (machine-specific Conda/working-directory/credential configuration stays in Git-ignored
  `evaluation/local.yaml` or `ROBOGUIDE_EVAL_*` variables), never modifies Core contracts or
  Proposal/Commit/Binding/Runtime semantics, and keeps raw run directories out of Git. Reviewed,
  redacted result publications belong in `evaluation/reports/e1/` under
  `evaluation/docs/e1-results-publication-v0.1.md`. The offline `e1_publication`,
  `e1_staged_import`, `e1_census` and `publication_io` modules consume explicitly bound original
  archives, retain primary/retry/diagnostic and native reuse, and write bounded new revisions.
  Portable validation recomputes records and exact byte inventories without models, archives or
  simulators; it never establishes missing original bytes or independent backup. See
  `evaluation/docs/e1-publication-tools.md` and the run/artifact publication shape schema.
  Publications preserve original run/arm identities, separate primary/retry/diagnostic cohorts
  and reused native evidence, and never alter admission, pairing or benchmark authority. The
  RoboGuide system runner drives the real Controller/Node/Runtime/Local-EAIOS path and reduces
  persisted evidence; it never bypasses RoboGuide to call a simulator skill.
  Its process-only `e1-batch` supervisor runs frozen external pair commands. Exclusive
  lifetime-bound worker receipts forbid outcome retries after restart; SUT failures continue,
  while source/evidence drift and three consecutive infrastructure pairs pause new dispatch.
  The first measured pair gates optional two-worker capacity. Port isolation is deployment
  configuration, never a Core or Mission semantic change. See `evaluation/docs/e1-batch.md`.
  Explicit driver-owned HTTP continuation policies retain all Provider incidents and never add
  client retries or prove success. Ordered owned-session termination lets B1 archive before
  services stop; bounded accounting draining must precede final evidence sealing.
- Optional B1 goal-geometry diagnostics read the terminal Habitat snapshot and its actual
  `robot_at_thresh` to compare the deployed 3D `any_at` result with a world-X/Z-only
  counterfactual. They require matching provenance and official terminal evidence, remain
  unavailable on missing/mismatched inputs, and never enter Formal admission, Mission
  satisfaction, or benchmark success. The Local EAIOS records the threshold read-only;
  evaluation owns the offline calculation and sidecar.
- Opt-in Habitat physical diagnostics v0.5 observe the original Oracle target and
  pathfinder calls once, record their actual selected navigation point and path
  query result, and use exact read-only semantic-region containment for bases and goal entities.
  They never issue a second path query, choose a route, or alter official success;
  ambiguous or unsupported observations remain unavailable. Evaluation accepts
  archived v0.4/v0.5 and current v0.6 terminal geometry evidence. Diagnostics v0.6
  additionally copy original step-filter requests/returns and base-update positions
  through single-call, exception-isolated instance taps. Bounded per-step call
  records retain exact supplied canonical attempt identity, explicit unavailable
  fields/loss and pending failed-step evidence; they never prove collision,
  arrival, route feasibility or benchmark success. Action/mesh scalars describe
  the observed deployment navigation model, not hardware certification.
- `evaluation::e1_pair` is a process-only paired-driver consumer, with bounded
  credential-redacted Provider body evidence, frozen source/port/workload gates and actual-reset
  comparison. Its separate `habitat_local_eaios.native_workload` entry point selects an exact
  original dataset episode before environment construction, then observes original reset/step
  results and cached official metrics without additional physical/RNG/model calls. It does not
  change native Leader/Stage2 decisions, B1 admission or Pair Validator dimensions. See
  `evaluation/docs/e1-pair.md`; original run manifests/results remain in their raw archives.
  Reviewed publication projections use the separate E1 reporting policy above. Each arm uses
  byte-verified private vendor code copies, preserving production checkout containment and
  exact child-module origin checks. Bounded native progress proves only successful-step lower
  bounds after abrupt worker death, never official terminal truth or non-execution.
  Post-construction workload observation isolates argument reads as well as JSON/storage;
  source selection and the original constructor still fail closed. The adapter-owned
  `native_usage_observer` isolates only the previously added usage-detail callback in explicit
  native observers and controlled Stage2, with original required token accounting outside the
  diagnostic boundary. It never edits vendor sources or changes requests, decisions, skills,
  original history persistence or official metrics. Bounded loss sidecars are best-effort,
  never proof of complete Provider accounting; absent original callbacks stay unchanged.
- The opt-in `habitat_local_eaios.native_reset_observer` entry point decorates the original
  EMOS environment factory inside its workers, preserving the first returned reset with the
  existing bounded diagnostic reader. It never edits the external source, invokes another
  reset/action/step, changes multiprocessing mode or fabricates simulator RNG state. Evaluation
  still reaches vendor code only across the external-process boundary. The harness accounting
  proxy observes returned model identity independently of the requested model; a missing identity,
  dropped log or unclosed/in-flight observer cannot prove complete pairing evidence.
- `console/` contains the experimental read-only Mission Journey visualizer
  (early development; layout and features are still evolving): a zero-dependency
  static frontend (`index.html`, `js/`, `css/`) plus `serve.py`, a stdlib static
  server with same-origin `/proxy/controller|mission` reverse proxies. It only
  consumes existing Controller/Mission Service HTTP APIs (event evidence log,
  inventory, mission/calendar projections, and the existing Mission submit/cancel
  endpoints); it never becomes a second Control, Runtime, State, Node Protocol, or
  Memory authority and introduces no Node toolchain. Built-in demo replay events
  mirror the exact `core/domain::EventPayload` serde shapes for offline display
  but are never real evidence.
- `website/` contains the MkDocs Material technical documentation site. At build
  time the stdlib-only `website/sync_docs.py` mirrors a curated list of repository
  documents into the gitignored `website/docs/`, renames mirrored `README.md`
  files to `index.md`, rewrites internal links, falls back to GitHub URLs for
  intentionally unmirrored repository paths, and generates the ADR overview page
  and the literate-nav `SUMMARY.md`; it never edits source documents. Site builds
  run `sync_docs.py` and then `mkdocs build --strict`, so broken internal links
  fail the build. The site deploys through Cloudflare Workers Builds as free
  Workers static assets (`website/wrangler.jsonc` points at `website/site/`);
  it never becomes a second authority for any runtime contract; it only
  publishes existing repository documents.
- `contracts/mission/` stores versioned cross-language contracts; `config/` stores
  non-secret runtime configuration; `scenarios/` stores deterministic artifacts.
  The Formal B1 RoboGuide scenario runner is workload-generic: it extracts the
  executed episode, simulator seed, and dataset identity from the frozen B1 input
  document (`roboguide_eval.b1_workload`), forwards the seed as `habitat.seed`,
  and records the consumed seed plus the actually observed initial agent positions
  in the shared-world summary identity. No episode is embedded in the runner; the
  episode-51 input remains one regression fixture.
- `contracts/capability/v0.3/` is the deployment-independent Canonical Capability Catalog consumed
  by Mission Intelligence. It separates capabilities/attributes from operations/parameters and
  validates exact requirements without current providers; live Node inventory remains Control
  eligibility evidence. The current catalog does not freeze embodiment taxonomy, structured entity
  schemas, or Catalog distribution/negotiation. Operation `required_capabilities` are direct
  provider-level feasibility baselines and never an expansion of integrated Local EAIOS steps.

ADR-0094 adds deployment-owned bounded `observation.acquire@v1`, separate from
snapshot verification. Its opt-in Local How v0.16 retains v0.11 exact-attempt cached condition/budget
feedback and a disclosed at-most-16-step original-wait mapping; it neither edits raw model
choices nor guarantees persistent effects. Already-observed acquisition needs no extra model
or motion. A guarded fresh acquisition navigation call rearms only its endpoint's original
completed-command latches; arrival is recomputed by the original action with its target cache,
pathfinder and budgets intact. It never writes a true sensor value or establishes visibility.

ADR-0223 adds explicit Local How v0.17 / feedback v0.2 compound acquisition syntax,
frozen by `observation_conditions.py` from exact Node configurations. Controller live profile v0.2
checks per-endpoint support; legacy syntax acquires no arrival requirement. Same-step cached
detection and actual own 3D arrival are separate observations, never persistent/official truth.
Viewpoint selection checks only an explicitly requested terminal envelope, permits intermediate
departure, and does not generate return commands or renew budgets. ADR-0222 separately declares
integrated relocation base-floor access under operation-admission v0.2; only known differing floors
and an explicit false transition capability exclude candidates. Unknown remains unknown.
Published-plan validation supplies logical draft feedback through the existing bounded MI recovery,
without live inventory, fixed workflows, executor selection, or new Core/Plan/Node authority.
Earlier Local How versions retain their own semantics. Default-off pre-dispatch
Stage2 model reselection remains separately bounded (at most three per
bound attempt; no Provider retry or action rewriting). Reset geometry v0.4 is neutral,
source-bound world evidence, not inventory or a route guarantee. Feasibility v0.6 checks
final-verifier resource lifetimes without selecting endpoints; closure observations record
actual publication and preserve archival failures separately from SUT outcomes. See
`docs/extensions/bounded-observation-and-evidence-closure.md`. Physical release gates remain explicit.
Live failure continuation is unsupported: an actual local failure closes the session after active
dispatches finish or receive an existing explicit cancellation. Missing successors remain undispatched;
no Task success, Control release, Cancel receipt or physical result is synthesized. Session progress
v0.1 and separate unreported dispatch records retain parent/child delivery boundaries; only actual
child terminal coverage enters normal final verifier publication. Official truth remains unchanged.

ADR-0224 owns optional initial observation geometry ordering in Habitat
`observation_preferences.py` and Integration `application/observation_preferences.rs`.
Explicit feasibility v0.7 / Local How v0.18 bind the same reset, Node source bytes,
loaded fixed-primary optics and a bounded hypothetical stance stencil. Positive
geometry may order current eligible initial candidates; missing or zero candidates
remain unknown and never exclude Nodes. The existing first-Mission preference port,
original ten-minute receive clock, Actor binding, resources and health retain authority.
Restore cannot acquire or renew the hint. Independent archive/preflight readers
cross-check exact coverage and derived counts. No route, visibility, physical outcome,
MI inventory access or official goal is inferred. See ADR-0224 and its shared synthetic fixture.

ADR-0225 adds explicit Local How v0.19 preparation feedback. Only the exact bound,
zero-physical-step viewpoint search miss after guarded original tool mapping can
request a fresh model selection. It shares the original attempt's contract recovery
budget; search quota, invocation/world clocks and goals do not renew. Original
rejection, owner/call identity and unavailable evidence remain. Provider, unknown
errors and executed actions retain refusal. Runtime and independent archive readers
require the complete declaration; old profiles keep their original scope. No
fallback command, Prompt, native EMOS, Core/Plan or official truth changes apply.
See `docs/decisions/0225-bounded-preparation-feedback.md`; physical validation remains separate.

ADR-0226 extends exact fresh-command navigation to explicitly bound live relocation.
Guard and original mapping precede endpoint/attempt/call/sequence validation; duplicate,
stale and closed calls refuse. Only own completion latches reset. A selected cached entity
whose actual position changed loses only that cache entry; original following skills still
own sampling, arrival and budgets. Closed Local How v0.20 wraps the original live profile;
independent preflight/evaluation readers check both scopes. No extra act/step/RNG, target
rewrite, native EMOS edit or official success follows. See ADR-0226; physical acceptance and
initial pick/place failures remain separate.

ADR-0227 owns an explicit preparation-only EMOS target-identity compatibility source view in
`habitat_local_eaios.vendor_compatibility`. Only the known source function may join its fallback
to the original alias/label chain; ordinary unlabelled objects retain their handle fallback.
The supplied source is unchanged, the destination is new, and complete original/copied byte
checks precede a qualified compatibility receipt. Both arms freeze the same prepared source;
unknown input, copy failure or drift never grants completion. No runtime auto-patch, model,
simulator, policy, official goal or Core contract change follows. Keep actual experiment
artifacts outside Git; only reviewed publication projections may enter the result ledger. Stop
before a full batch for user review. See ADR-0227 and the maintained
`docs/development/e1-baseline-and-execution-issue-register.md`.
Physical diagnostics v0.8 records the existing world-from-base Matrix4 at reset/terminal only,
without new sensor, step or RNG calls. The vendor rotation scalar is not signed yaw. New reset
comparison requires the complete matrix on both arms and leaves missing data unavailable;
legacy scalar-only comparison is explicitly qualified, never upgraded to full pose evidence.

ADR-0228 owns explicit controlled Local How v0.21. The actual original reset controller target
qualifies only its own admitted reset's original check; actuator commands, tolerance, budgets
and failures remain. Bounded SDK context retains system, initial planning, latest input and
complete recent exchanges; full raw history stays archived. New acquisition pauses keep original
waits clipped to remaining budget while existing per-step cache checks retain early completion.
Retired own inboxes cannot reach successor Tasks; original queue provenance remains unavailable.
Runtime and independent evaluation validate every effective override and complete predecessor.
No native EMOS, MI Prompt, Core/Plan, official truth or old result changes apply. Physical
acceptance remains separate. See ADR-0228.

ADR-0229 owns default-off same-read raw-render reuse in Local EAIOS
`observation_read_cache`. Exact original predicate sources, actual unchanged
clock/body/joint/camera witnesses and original no-noise types precede reuse.
All predicates still execute; owned buffers, scope cleanup and bounds retain
original exceptions and fresh reads on unknowns. Native and production constructors
share the same explicit paired configuration and actual source/counter evidence.
No vendor policy, threshold, world/skill budget, MI/Core or old result changes apply.
Separate physical equivalence and archival gates precede an authorized queue.
See `docs/decisions/0229-scoped-original-observation-read-cache.md`.

ADR-0230 centralizes source emission in `source_provenance.runtime_source_modules`.
Both arms record original reset sources without installing controlled native policy.
Evaluation first queries the exact frozen stdlib producer with isolated worker Python;
closed v0.1 coverage, byte/time bounds and complete configured names precede any SUT.
The declaration never replaces actual child path/hash/interpreter checks. Original
errors, historical manifests, Provider/world budgets and official truth remain.
See `docs/decisions/0230-runtime-source-coverage-preflight.md`.

The v0.13 acquisition tool `scan_for_object` is backed by an independently scoped local HRL
skill and verified original base-yaw interfaces. Only a real guarded model selection invokes it;
32-step/90-degree/1.5rad/s bounds clip to the original remaining acquisition budget. Zero
translation is commanded, no camera node is edited, and scan completion never proves detection.
Navigation/relocation/idle retain their tools. `perception_diagnostics.py` is default-off under
the existing physical-diagnostics flag; bounded same-cache pixel/threshold/camera comparisons
separate own-agent evidence, derived current-world union and unavailable official truth, with
no sensor/render/predicate calls. Failed final capture cannot skip buffered evidence flush.
`view_motion.py` adds exact-call post-step quaternion observations to scan receipts and subsequent
model inputs. A completed skill timer never proves rotation; fully observed stationarity and
unavailable evidence remain separate. No actuator, collision threshold, NavMesh or benchmark
predicate is changed. The v0.14 declaration is checked independently of legacy v0.13 evidence.
`view_recovery.py` and `view_recovery_binding.py` add a bounded same-entity local arrival-point
search only after an observed stationary scan and a fresh model-selected navigation. Original
route and nonempty noncylindrical scan-footprint checks must support a candidate; unknown geometry
or a bounded miss is a typed local recovery failure before movement, never a straight-line
fallback. Two searches, 24 candidates each, up to 32 original scan checks per candidate and at most
16 footprint points remain inside the original acquisition budget. A one-second Python search
deadline does not preempt blocking native calls. No target cache, external EMOS source, collision
threshold or official predicate is changed. Exact own-endpoint hooks are removed at the next
navigation or attempt close. Local How v0.15 discloses this controlled-arm capability; v0.14 and
earlier frozen artifacts retain their original contracts. Map-supported candidates do not prove
physical safety, arrival, detection or persistent satisfaction of another Task.
Activation is per endpoint's actual supported nonempty footprint; other controller interfaces
keep ordinary navigation. Readiness records support separately from unknown physical feasibility.
`observation_optics.py` owns the source-bound fixed primary pinhole camera declaration and
read-only loaded-camera checks. Optional Catalog attributes describe height above the kinematic
base, forward offset/elevation, horizontal/vertical FOV and absence of workflow pan/tilt; they
never claim visibility. The same typed facts enter Node registration and MI capability classes.
Local How v0.16 requires the run-local optics declaration, rejects mismatches before READY, and
uses fixed-camera sphere/frustum necessary conditions with at most 512 local grid requests,
64 route queries and 32 full scan candidates per original one-second search. The grid is
0.15m-spaced within 1.2m half-width; accepted displacement stays at most 1m and path length 1.5m.
Legacy v0.15 retains its radial declaration. No articulated camera is treated as fixed and no
unknown camera is assigned invented optics. Camera/target drift fences selected-point hooks.
Local acquisition is not persistent satisfaction; final joint goals require original independent
verification and proximity/detection need not belong to the same Physical Entity.


Keep `AGENTS.md` at the root. The bootstrap may create only the maintained paths
listed above. Create future paths only with their first implementation; never add
empty placeholders or a top-level `src/`.

## Build, Test, and Development Commands

The MI urllib transport records optional `http_timing` through request provenance. The loopback
tests cover header and body stalls, a complete response and an HTTP error, with one POST and
SQLite readback per case. The optional metadata follows the Mission provenance contract.

ADR-0256 adds opt-in `complete-sources/v0.1` private preflight evidence: Controller v0.4 and
CLI node-plan-preflight v0.2 bind exact TOML, once-acquired descriptor bytes and the canonical
resolution base. Legacy v0.3 retains TOML-only meaning. `core/node-service/src/source_io.rs`
owns byte/type/original admission-time bounds; transient compiler descriptor pools never change
catalog Debug or persistent workflow/Memory identities. `tools/quality/check_node_preflight_processes.py`
owns actual CLI/mTLS/SQL software acceptance. These receipts do not attest live Node deployment,
pin later runtime files, promise hard kernel-I/O cancellation or establish physical/cross-host facts.
See `docs/decisions/0256-complete-node-preflight-sources.md`.

ADR-0255 adds static canonical runtime-pointer shape/phase/generation checks to the production
Node compiler. `core/node-service/src/preflight.rs` owns explicit private-config plan compatibility;
`roboguide-node --validate <config> --plan <plan>` and Controller's optional startup
`ROBOGUIDE_NODE_PREFLIGHT_CONFIGS` JSON path array share it. Opt-in plan-validation v0.3 retains
exact plan/source digests and bounded logical diagnostics; absent private inputs retain v0.2 and
grant no private coverage. Parameters and mandatory resources must fit the same supplied catalog.
No inventory, writer, Node worker, reservation, public Node/checkpoint generation or physical fact
is created. Actual submission and runtime gates remain independent. See ADR-0255.
`local_engine/mapping_preflight.rs` validates transient target shapes and pure known conversions;
opaque responses and original generated IDs/grants remain unknown. Memory named-result steps and
Artifact action/direction/slot/selectors/producer ownership are checked against original declarations.
Compiled catalog representation and original workflow/Memory digests remain unchanged. CLI plan
mode retains the same original conformance gates as plain `--validate`.

ADR-0109 adds the inventory-free, read-only Controller `POST /v1/missions/validate-plan`
query (`roboguide.plan-validation/v0.2`, with explicit v0.1 read compatibility). The digest-bound
execution-planning evidence v0.2 publishes supported modes, DAG/Context-relation support and
session-stable Actor binding without inventory. Missing v0.1 fields never grant new support;
configured v0.2 topology must match the Controller response. Typed logical code/path feedback
separates mode, capability and retained-resource conflicts without rewriting real cooperation.
Published deployment/verifier checks are shared with
submission; the query never creates Groups, events, bindings or reservations. Configured MI
execution-planning evidence enables the query for every newly generated or repaired candidate.
Source drift and HTTP failure are system failures, while exact-plan negative findings retain
original output and use the existing bounded regeneration budget. Ordinary endpoint reuse and
timely per-Task verifiers must not inherit a global terminal-world barrier. See ADR-0109.

ADR-0259 defines the dependency-window projection in Orchestration and its opt-in Controller view.
The optional integrations/compute-cost-provider samples Node-local scheduling metrics;
its bounded vendor probes are independent of the zero-subprocess Memory provider.
Do not use sampled load or free memory as resource capacity, eligibility or quota.
Submission and read-only validation share the declaration-only lower bound. Caller-supplied history
stays advisory. The Mission view and Workbench expose the scheduler's existing retry disposition.
See the Controller timing preview and rendezvous replay tests before changing either boundary.

For documentation changes, run:

```bash
git status --short --branch
git diff --check
file docs/images/roboguide-v2-overall-architecture.png
```

The bootstrap pins Rust and Python toolchains. Python commands use the repository's
uv-managed environment. New implementation paths must update this file and
`README.md` when their ownership is established.

For shared Domain enums, checkpoint/codec generations or recovery profiles, compile all workspace
targets early (the all-targets/all-features Clippy command includes this check). Review exhaustive
matches, version gates and the complete producer-to-recovery/GC call chain before slow process gates.
Run the affected unit/contracts/process checks, expanding only for a failure or another shared change.
Native checks freeze successfully built binaries and source files. Use short fresh roots for Unix
sockets, and check the required source case, retained lineage and certificate validity before reusing
historical process evidence. Commit verified functional changes promptly on the authorized branch.

Do not run the full repository test suite after every small or localized edit. Start with the
narrowest relevant formatter, linter, type, unit, contract, or process check, and do not repeat an
unchanged full check after each incremental edit. Expand to cross-package or full-workspace tests
only when a check fails, the change crosses module boundaries, changes shared/public contracts,
schemas, codecs, recovery generations, build/deployment behavior, or when a release/merge gate
requires it. The full `uv run pytest -q` commands below are expanded gates, not the default for
every edit; record any broader check that was intentionally deferred.

For Mission changes, run the checks that cover the affected package by default. Use the full
command set below for cross-package changes, failures that require expansion, or release/merge
validation:

```bash
uv run ruff format --check mission apps/mission-service tools/quality integrations/robonix-map-service \
  integrations/habitat-local-eaios
uv run ruff check mission apps/mission-service tools/quality integrations/robonix-map-service \
  integrations/habitat-local-eaios
uv run mypy --strict mission/src mission/tests apps/mission-service tools/quality \
  integrations/memory-provider/roboguide_memory_provider \
  integrations/robonix-map-service/robonix-map-service.py \
  integrations/robonix-map-service/tests \
  integrations/habitat-local-eaios/habitat_local_eaios \
  integrations/habitat-local-eaios/tests
uv run python tools/quality/check_python_function_docs.py \
  mission apps/mission-service integrations/robonix-map-service integrations/habitat-local-eaios
uv run pytest -q
```

Habitat deployment compatibility additionally runs the real worker interpreter:
`PYTHONPATH=integrations/habitat-local-eaios <habitat-python> -m habitat_local_eaios.runtime_check`.
This zero-Provider, zero-simulator gate exercises canonical parsing, SQLite round trips and the
real loopback HTTP boundary. B1 runs it before starting SUT processes or calling MI; it is not
physical readiness evidence. Set `ROBOGUIDE_HABITAT_PYTHON` for the matching pytest subprocess test.

`evaluation/src/roboguide_eval/mi_ablation/` owns the MI-only shared-prefix component
experiment. It calls unchanged production Responses adapters, retains exact drafts/review/context
digests and fixed budgets, and never submits Controller work. Private necessary-condition rubrics
never enter Provider input; passing them remains pending independent semantic review. A/B/C share
original calls, so physical billing and logical per-branch costs stay distinct. Raw experiments
remain local; no model score, physical success or formal E1/E2/E6 result follows from fake-transport
tests or candidate acceptance. See `evaluation/docs/mi-ablation-v0.1.md`.
Opted-in `matched.py` shares the complete A prefix and spends C's remaining call count
on independent Planner samples, selecting the last structurally valid output without semantic
scores or Review feedback. D has separate receipts, pending counts and blind-source checks;
old manifests remain ABC-only. Candidate compositions are synthetic and require independent
semantic assessment, never automatic gold labels. See `evaluation/docs/mi-ablation-v0.2.md`.
Current MI requests omit output-token caps across every Responses role and recovery path.
Active configs/probes follow the same policy; historical evidence and accounting fields remain.
MI-ablation manifest v0.2 records the omission; capped/v0.1 runs require their original source,
not silent migration. See `evaluation/docs/mi-ablation-v0.3.md`.
Responses adapters classify only generated-plan Catalog violations as
`plan.capability_catalog_invalid` rejected drafts, retaining raw/normalized evidence for the
existing bounded Planner/Repairer recovery. Catalog loading, Provider, identity and deployment
configuration failures retain their independent refusal paths; no requirements are auto-filled.

For evaluation harness changes, run the affected checks by default. Use the full command set below
for cross-package changes, failures that require expansion, or release/merge validation:

```bash
uv run ruff format --check evaluation
uv run ruff check evaluation
uv run mypy --strict evaluation/src evaluation/tests
uv run python tools/quality/check_python_function_docs.py evaluation
uv run pytest -q
```

Recovery-tool and Memory lifecycle changes additionally run tests in `apps/recovery-tool/tests`
and `integrations/memory-provider/tests`, strict typing of `apps/recovery-tool/roboguide_recovery` plus
its tests, and the actual process gates above. The recovery CLI is a separate standard-library
Python application, never a dependency of Mission Intelligence or a substitute for online HA.

Memory process changes include `integrations/memory-provider/roboguide_memory_provider` in the main
strict-mypy source group. Check that package plus `integrations/memory-provider/tests` separately:
independent test roots contain distinct `conftest.py` modules. Run its Ruff/format/function-doc checks,
actual parent-death/old-writer gate and formal two-Node handoff cases. Isolated handoff SQL rollback
checks suspend the actual owned publishers and drain facts before each SQL window, then use the
real generation-bound recovery API. Compound SQL/reconnect cases retain their original safety holds;
do not loosen session fences to make a test pass.

Observability changes additionally check `tools/observability` with Ruff, strict mypy, function
documentation and its tests. Native Promtool/amtool validate generated configs; the real scrape/
firing/resolved gate and actual replica status endpoint regression must pass. Keep metric labels
fixed and bounded, loss explicit, and observation completely separate from authority decisions.

For documentation site changes, run:

```bash
cd website
uv run python sync_docs.py
uvx --from mkdocs --with-requirements requirements.txt mkdocs build --strict
```

## Coding Style & Naming Conventions

Use Markdown, relative links, UTF-8 Chinese, and lowercase-hyphenated asset names.

Every handwritten Rust `fn` and Python `def` or `async def`, including private and
test helpers, requires a useful documentation comment or docstring. Document
responsibility, effects, invariants, and failure behavior. Rust uses `rustfmt` and
Clippy with warnings denied. Python uses Ruff, strict typing, and Google-style
docstrings.

## Testing Guidelines

Core tests are deterministic and offline, use fake nodes and a virtual clock, and
cover normal, rejection, timeout, conflict, and recovery paths. Mark Isaac Sim,
network, model, and hardware checks as adapter/system tests. Cross-module behavior
produces an inspectable event trace. State tests keep observed facts separate from
Control eligibility policy and cover registration, freshness, health updates, and
cross-mission reads. Recovery tests must preserve partial versus whole-group release.
Runtime-State tests distinguish local reported health from system-observed liveness
and prove that new observations affect later Control decisions. Time tests must
cover source-clock divergence, receive ordering, heartbeat receive time, and lease
liveness without weakening Recovery lifecycle tests.
Reconciliation tests separate read-only assessment from mutation, preserve
unaffected bindings and Multi-Mission isolation, and keep missing replacements
Blocked/Pending rather than Failed.
Recovery pipeline tests prove candidate membership, proposal/commit separation,
atomic conflicts, committed-only rebind, and stable unaffected bindings.
Commitment lifecycle tests cover one-pending-per-role, stale handles, atomic Abort,
terminal cleanup, zero-resource roles, and Multi-Mission ownership isolation.
`tools/quality/measure_controller_pipeline.py` probes isolated production Controller processes with
bounded two-session synthetic protocol waves, retaining binary/source identity, stage costs, durable
completion denominators and all failures. It starts no simulator, Provider, hardware or E6.
`core/control/src/tests/ownership_model.rs` adds an independent lifecycle-aware allocation model,
fixed-seed interleavings, temporary counterexample retention and explicit extended/replay checks.
Its model preserves pending normal/recovery commitments and single-owner Context reuse.
Scheduler tests require stable joint node/resource/time choices, bounded backtracking,
CandidateSet confinement, normal/recovery policy consistency, decision-local exclusive-resource
avoidance, Context binding reuse, future admission/restore/due/cancel/overrun behavior,
deadline-derived activation bounds, Commit conflict protection, durable deferral deduplication,
NoSelection/NoFeasible/SearchLimited outcomes, and Decision/Proposal/Commit separation.
Allocation projection tests cover Committed/Bound/RecoveryPending, partial release,
Abort/Rebind/Release, orphan rejection, stable ordering, projection lag, and
Control-to-State one-way authority. Scheduler v0.2 must not read Allocation State.
Adapter tests cover contract-version rejection, wire/domain conversion, identity
matching, transport errors, intent round trips, and heterogeneous local mappings.

## Commit & Pull Request Guidelines

Use concise Conventional Commit subjects, for example `docs: define development
baseline`. Pull requests identify the V2 responsibility and module, explain failure
behavior, link ADRs/issues, and list checks.

Every change to `main` must go through a GitHub pull request targeting `main`.
Never push directly to `main`, including after a local merge. Merge on GitHub only
after review and passing required CI for the version being merged. After merging,
verify the remote `main` commit SHA and its own CI result. See the
[merge workflow](docs/development/coding-standards.md).

Authorized AI tools may manage Git operations. GitHub must show the responsible
human as commit author/committer and PR author, never a tool or anonymous bot. The
human owner reviews the full diff and checks.

## Architecture and Scope

Preserve V2 semantics: Proposal differs from Commit; the Group Manager stays in
Control while the Group runs across Runtime and Nodes; State & Memory is horizontal;
Local Systems retain Immediate How and final safety. Do not freeze schemas,
transports, databases, algorithms, or hardware APIs without evidence and a decision.
Changing ownership, dependency direction, authority, lifecycle, or public contracts
requires an ADR; architecture-semantic changes update V2 first. Do not describe
Shared Node State Slice v0.1 as complete State, Belief, Allocation, or Memory.

## Current documentation publication ownership

Current bilingual reader sources live under docs/getting-started, docs/architecture/v2,
docs/guides, docs/operations and docs/reference. website/pages contains route wrappers;
website/source-pages.json binds each public route to its canonical repository source.
website/doc_inventory.py verifies complete original Git-blob coverage and preserved history.
Architecture figures use API-generated PNGs and explicit model/prompt/code provenance in
website/diagram-assets.json. Never substitute Mermaid or manually drawn assets. A local
--text-preview may inspect prose while generation is blocked, but normal publication refuses
pending images. Update the paired source, route mapping and generation evidence together.
Run the documentation checks in website/README.md; runtime/physical checks are separate.
