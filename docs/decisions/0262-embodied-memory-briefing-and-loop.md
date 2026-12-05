# ADR-0262: Embodied Memory Briefing, Physical-Age Freshness and Episodic Loop

- Status: Accepted
- Date: 2026-12-04

## Context

RoboGuide's existing Memory control plane (F4) provides strong CAS immutability, lease fencing,
and cross-Group handoff for large opaque files, while Mission Intelligence (MI) defaults to
metadata-only discovery (`MetadataOnly`) and full-snapshot JSON serialization. In multi-robot
embodied operation, three practical gaps block closed-loop memory utilization:

1. Unfiltered `GET /v1/memories` returns every historical manifest and typed map view in a single
   response, threatening MI's 2 MiB response bound as experience records accumulate, while raw
   64-character SHA-256 metadata floods LLM context windows.
2. Periodic Node State observation polling refreshes Controller `received_at_ms` even when the
   underlying physical observation has not been re-measured, turning stale passage observations
   into perpetually `Fresh` records.
3. Static `MissionPlan` DAGs deliberately exclude conditional branches (`if/else`), and heavy
   administrative `plan-revisions` tickets are inappropriate for lightweight "inspect stale
   passage first, then route" exploration loops.

## Decision

1. **Freeze Heavy F4 Control Plane for Lightweight Semantic Priors**: Do not route small JSON
   observations (`<= 16 KiB`) through `memory_preparation`, `use_lease`, or `memory_handoff`.
   Use World State (for current attributed status) plus immutable Artifact CAS / Memory Catalog
   manifests (for durable history) under existing tenant and `MemoryAuthorizationRegistry` checks.
2. **Bounded Filtering on `GET /v1/memories`**: Accept closed optional query parameters
   (`kind`, `payload_schema`, `memory_id_prefix`, `since_ms`, `limit` in `1..=512`). Unparameterized
   `GET /v1/memories` remains byte-identical. Parameterized queries filter after authorization
   and order by `(created_at DESC, selector ASC)` before applying `limit`. Unknown parameters
   fail closed with `400 Bad Request`.
3. **Versioned Embodied Contracts & Physical Measurement Age**:
   - `roboguide.world.passage-state/v0.1`: Attributed passage state (`open | closed | blocked`)
     carrying both `observed_at_ms` and publisher-computed `sample_age_ms` / `max_age_ms` so
     transport polling never masks physical staleness.
   - `roboguide.memory.object-sighting/v0.1`: Attributed object location sighting prior.
   - `roboguide.memory.failure-episode/v0.1`: Structured post-execution failure episode summary.
   - `roboguide.world.scene-topology/v0.1`: Static named regions, passages, distances, and
     explicit detour waypoint sequences.
4. **Dual-Layer Grounding (`v0.6` Audit Snapshot + Layer-0 Memory Briefing)**:
   - `roboguide.grounding-context/v0.6` preserves full SHA-256 provenance and adds
     `VerifiedMemoryContent` for registered JSON content schemas plus optional `scene_topology`.
   - When `enable_memory_briefing = true`, MI renders a bounded (`<= 6000` chars) `memory_briefing`
     projection with physical relative ages, multi-source conflict flags, recent open/closed
     volatility patterns, collapsed `MetadataOnly` counts, and deterministic short references
     (`S1`, `M1`) mapped back to canonical `evidence_id` digests. The bound covers the whole
     serialized briefing; truncation trims the largest section first and prunes structured
     passage summaries and short references that no longer appear in retained lines.
   - Passage freshness is rechecked against `valid_for_ms` and physical `max_age_ms` immediately
     before the snapshot freezes; a State response without the Controller query clock is `Stale`.
5. **Approval Freshness Guard & Two-Step Episodic Exploration**:
   - Opt-in `verify_grounding_freshness_on_approval` re-captures grounding before `approve()`
     dispatches a held draft and rejects drafts whose cited passage states expired or flipped.
   - `EmbodiedEpisodicCoordinator` bounds active exploration to at most two episodes: an initial
     read-only inspection Mission when a high-saving passage is `Stale`/volatile or in conflict,
     followed by observation write-back and a fresh second Mission using explicit route waypoints.
     It never approves drafts: an inspection held in `AwaitingApproval` is returned unchanged.
   - Inspection fails closed when no observation is available, and a retried `attempt_id`
     replays its original receipt without changing live State or its sample clock.
   - Opposing fresh passage reports remain in conflict until the sources agree or the
     conflicting evidence expires. The briefing shows publisher sample age at publication.
     A newly conflicting set of fresh statuses requires a new draft before approval.
   - A receipt commits only after its exact export bytes are durable. An interrupted write
     reserves its export revision, and a retry uses a free revision. Recovery and replay
     verify the original receipt and its file together.
   - Embodied JSON uses the Connector's sorted, compact, ASCII-escaped wire encoding.
     MI also accepts the original sorted, compact literal UTF-8 form after checking the
     exact Artifact digest and size.
   - All observations remain planning priors (`motion_authorized = false`,
     `localization_verified = false`); local navigation and safety retain physical authority.
