"""Persist local embodied passage, object-sighting, and failure-episode priors."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
import tempfile
import threading
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from robonix_task.journal import Conflict, canonical

PASSAGE_STATE_SCHEMA = "roboguide.world.passage-state/v0.1"
OBJECT_SIGHTING_SCHEMA = "roboguide.memory.object-sighting/v0.1"
FAILURE_EPISODE_SCHEMA = "roboguide.memory.failure-episode/v0.1"

PASSAGE_PROVIDER_ID = "embodied-passages"
SIGHTING_PROVIDER_ID = "embodied-sightings"
FAILURE_PROVIDER_ID = "embodied-failures"
SCOPED_FAILURE_PROVIDER_ID = "embodied-conditional-failures"
SCOPED_FAILURE_SCHEMA = "roboguide.memory.failure-episode/v0.2"
OWNER_ID = "robot-observer"

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")


class MemoryCapacityExceeded(Conflict):
    """Signal exhaustion of the local immutable receipt budget."""


class UnqualifiedRefusal(ValueError):
    """The bound physical report supplies insufficient evidence for a failure prior."""


def _identifier(value: object, label: str = "identifier") -> str:
    """Require a bounded path-safe identifier before touching local storage."""
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise ValueError(f"bounded path-safe {label} required")
    return value


def _attempt_text(value: object) -> str:
    """Validate a Controller/Node execution attempt identity (which may contain colons)."""
    if not isinstance(value, str) or not 1 <= len(value) <= 1024 or not value.strip():
        raise ValueError("bounded non-empty execution attempt identity required")
    return value


def _safe_handle(raw_handle: str) -> str:
    """Map an external execution or observation handle to a path-safe receipt stem."""
    return (
        raw_handle
        if _ID.fullmatch(raw_handle) is not None
        else hashlib.sha256(raw_handle.encode("utf-8")).hexdigest()
    )


def _iso_utc(millis: int) -> str:
    """Format Unix milliseconds as canonical RFC 3339 UTC string for manifests."""
    return (
        datetime.fromtimestamp(millis / 1000.0, tz=UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


class EmbodiedMemoryStore:
    """Own immutable local embodied Memory receipts and monotonic World State exports."""

    def __init__(
        self,
        root: Path,
        node_id: str,
        *,
        entity_id: str | None = None,
        local_system_id: str = OWNER_ID,
        max_records: int = 256,
    ) -> None:
        """Acquire exclusive process lock on `root` and verify existing receipts."""
        self.node_id = _identifier(node_id, "node_id")
        self.entity_id = _identifier(entity_id or node_id, "entity_id")
        self.local_system_id = _identifier(local_system_id, "local_system_id")
        if max_records <= 0:
            raise ValueError("max_records must be positive")
        self.max_records = max_records
        self.root = root.resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self._live_passages: dict[str, tuple[int, dict[str, Any]]] = {}
        self.owner = (self.root / "owner.lock").open("a+b")
        try:
            if sys.platform == "win32":
                import msvcrt

                self.owner.seek(0)
                if not self.owner.read(1):
                    self.owner.write(b"0")
                    self.owner.flush()
                self.owner.seek(0)
                try:
                    msvcrt.locking(self.owner.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError as error:
                    raise Conflict("another process owns the embodied memory store") from error
            else:
                import fcntl

                try:
                    fcntl.flock(self.owner.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as error:
                    raise Conflict("another process owns the embodied memory store") from error
            profile = {
                "schema": "roboguide.embodied-memory-store/v0.1",
                "node_id": self.node_id,
                "entity_id": self.entity_id,
            }
            profile_path = self.root / "profile.json"
            if profile_path.exists():
                if self._read(profile_path) != profile:
                    raise Conflict("embodied memory store profile differs")
            else:
                if list(self.root.glob("record-*.json")):
                    raise Conflict("unversioned embodied records require inspection")
                self._publish(profile_path, canonical(profile).encode("utf-8"))
            for rec in self._records():
                self._verify_record(rec)
        except BaseException:
            self.owner.close()
            raise

    def close(self) -> None:
        """Release the OS file lock when shutting down the local Connector."""
        self.owner.close()

    def _read(self, path: Path) -> dict[str, Any]:
        """Read one bounded regular JSON file without following symlinks."""
        if path.is_symlink() or path.stat().st_size > 131072:
            raise Conflict("embodied record is substituted or exceeds bound")
        val = json.loads(path.read_bytes().decode("utf-8"))
        if not isinstance(val, dict):
            raise Conflict("embodied record must be a JSON object")
        canonical(val)
        return val

    def _publish(self, path: Path, raw: bytes) -> None:
        """Fsync complete bytes and atomically link an immutable file name."""
        temporary: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=self.root, prefix=".embodied-", delete=False
            ) as out:
                temporary = out.name
                out.write(raw)
                out.flush()
                os.fsync(out.fileno())
            os.link(temporary, path)
            if sys.platform != "win32":
                directory = path.parent
                while True:
                    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(descriptor)
                    finally:
                        os.close(descriptor)
                    if directory == self.root:
                        break
                    directory = directory.parent
        finally:
            if temporary is not None:
                Path(temporary).unlink(missing_ok=True)

    def _records(self) -> list[dict[str, Any]]:
        """Return all persisted immutable receipts ordered by file name."""
        paths = sorted(self.root.glob("record-*.json"))
        if len(paths) > self.max_records:
            raise Conflict("embodied memory record bound exceeded")
        return [self._read(p) for p in paths]

    def _export_file(self, provider_id: str, memory_id: str, revision_id: str) -> Path:
        """Locate an immutable provider export from its local selector components."""
        if provider_id not in {
            PASSAGE_PROVIDER_ID,
            SIGHTING_PROVIDER_ID,
            FAILURE_PROVIDER_ID,
            SCOPED_FAILURE_PROVIDER_ID,
        }:
            raise Conflict("unknown embodied provider")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", memory_id) or not re.fullmatch(
            r"r[1-9][0-9]*", revision_id
        ):
            raise Conflict("invalid embodied export selector")
        return self.root / "exports" / provider_id / f"{memory_id}--{revision_id}.json"

    def _verify_record(self, record: dict[str, Any]) -> Path:
        """Verify content digest and manifest integrity on startup and export."""
        fields = {"schema", "handle", "provider_id", "manifest", "content"}
        scoped = record.get("provider_id") == SCOPED_FAILURE_PROVIDER_ID
        if scoped:
            fields.update({"refusal_receipt", "refusal_sha256"})
        generation = "v0.2" if scoped else "v0.1"
        if set(record) != fields or record["schema"] != f"roboguide.embodied-receipt/{generation}":
            raise Conflict("invalid embodied receipt fields or schema")
        if scoped:
            refusal = record["refusal_receipt"]
            if (
                not isinstance(refusal, dict)
                or refusal.get("attempt_id") != record["manifest"].get("source_execution_id")
                or hashlib.sha256(canonical(refusal).encode()).hexdigest()
                != record["refusal_sha256"]
            ):
                raise Conflict("original refusal receipt mismatch")
        raw = canonical(record["content"]).encode("utf-8")
        digest = "sha256:" + hashlib.sha256(raw).hexdigest()
        manifest = record["manifest"]
        if manifest.get("artifact") != {"content_digest": digest, "byte_size": len(raw)}:
            raise Conflict("embodied receipt content digest mismatch")

        selector = manifest["selector"]
        path = self._export_file(
            record["provider_id"], selector["memory_id"], selector["revision_id"]
        )
        if (
            path.is_symlink()
            or not path.is_file()
            or path.stat().st_size != len(raw)
            or path.read_bytes() != raw
        ):
            raise Conflict("exported embodied bytes corrupted or missing")
        return path

    def _next_revision(self, memory_id: str, provider_id: str) -> str:
        """Allocate the next monotonic revision rN for a given memory_id."""
        selectors = (rec["manifest"]["selector"] for rec in self._records())
        revisions = (
            int(selector["revision_id"][1:])
            for selector in selectors
            if selector["memory_id"] == memory_id
        )
        number = max(revisions, default=0) + 1
        # A crash between the export and receipt leaves this revision occupied.
        while os.path.lexists(self._export_file(provider_id, memory_id, f"r{number}")):
            number += 1
        return f"r{number}"

    def _store_manifest_and_content(
        self,
        *,
        handle: str,
        provider_id: str,
        kind: str,
        payload_schema: str,
        memory_id: str,
        revision_id: str,
        mission_id: str | None,
        task_id: str | None,
        attempt_id: str | None,
        created_at_ms: int,
        content: dict[str, Any],
        refusal_receipt: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Persist one immutable receipt and exportable payload under `self.lock`."""
        safe_handle = _safe_handle(handle)
        handle = safe_handle
        rec_path = self.root / f"record-{safe_handle}.json"
        if rec_path.exists():
            existing = self._read(rec_path)
            self._verify_record(existing)
            if (
                existing["provider_id"] != provider_id
                or existing["manifest"]["selector"]["memory_id"] != memory_id
            ):
                raise Conflict("attempt_id already bound to a different embodied record")
            return {"handle": handle, "state": "SUCCEEDED", "detail": "idempotent replay"}
        if len(list(self.root.glob("record-*.json"))) >= self.max_records:
            raise MemoryCapacityExceeded("embodied memory record capacity exhausted")
        raw = canonical(content).encode("utf-8")
        digest = "sha256:" + hashlib.sha256(raw).hexdigest()
        manifest: dict[str, Any] = {
            "schema": "roboguide.memory-manifest/v0.1",
            "selector": {"memory_id": memory_id, "revision_id": revision_id},
            "kind": kind,
            "provider_id": provider_id,
            "owner": {
                "owner": "node",
                "node_id": self.node_id,
                "local_system_id": self.local_system_id,
            },
            "scope": {"kind": "global"},
            "visibility": "exchangeable",
            "payload_schema": payload_schema,
            "media_type": "application/json",
            "artifact": {"content_digest": digest, "byte_size": len(raw)},
            "source_mission_id": mission_id,
            "source_execution_id": attempt_id,
            "source_task_ref": (
                {"mission_id": mission_id, "task_id": task_id} if mission_id and task_id else None
            ),
            "created_at": created_at_ms,
        }
        export_file = self._export_file(provider_id, memory_id, revision_id)
        export_file.parent.mkdir(parents=True, exist_ok=True)
        self._publish(export_file, raw)
        receipt = {
            "schema": "roboguide.embodied-receipt/v0.1",
            "handle": handle,
            "provider_id": provider_id,
            "manifest": manifest,
            "content": content,
        }
        if refusal_receipt is not None:
            receipt.update(
                schema="roboguide.embodied-receipt/v0.2",
                refusal_receipt=refusal_receipt,
                refusal_sha256=hashlib.sha256(canonical(refusal_receipt).encode()).hexdigest(),
            )
        self._publish(rec_path, canonical(receipt).encode("utf-8"))
        return {
            "handle": handle,
            "state": "SUCCEEDED",
            "detail": f"published {memory_id}/{revision_id}",
        }

    def record_passage_observation(
        self,
        *,
        passage_id: str,
        status: str,
        max_age_ms: int = 900_000,
        observed_at_ms: int | None = None,
        initial_sample_age_ms: int = 0,
        mission_id: str | None = None,
        task_id: str | None = None,
        attempt_id: str | None = None,
        reason: str | None = None,
        publish_memory: bool = True,
        artifact_digest: str | None = None,
    ) -> dict[str, Any]:
        """Update live monotonic passage state and optionally publish Experience Memory."""
        with self.lock:
            pid = _identifier(passage_id, "passage_id")
            if status not in {"open", "closed", "blocked"}:
                raise ValueError("status must be open, closed, or blocked")
            if max_age_ms <= 0 or initial_sample_age_ms < 0:
                raise ValueError("invalid age bounds")
            now_ms = observed_at_ms if observed_at_ms is not None else (time.time_ns() // 1_000_000)
            if artifact_digest is not None and not re.fullmatch(
                r"sha256:[0-9a-f]{64}", artifact_digest
            ):
                raise ValueError("invalid observation artifact digest")
            mono_anchor_ns = time.monotonic_ns() - (initial_sample_age_ms * 1_000_000)
            memory_id = f"passage-{pid}-{self.entity_id}"
            base_doc: dict[str, Any] = {
                "schema_version": PASSAGE_STATE_SCHEMA,
                "memory_id": memory_id,
                "passage_id": pid,
                "status": status,
                "observer_entity_id": self.entity_id,
                "source_node_id": self.node_id,
                "source_mission_id": mission_id,
                "source_task_id": task_id,
                "observed_at_ms": now_ms,
                "sample_age_ms": initial_sample_age_ms,
                "max_age_ms": max_age_ms,
                "reason": reason,
                "artifact_digest": artifact_digest,
                "localization_verified": False,
                "motion_authorized": False,
            }
            if not publish_memory:
                self._live_passages[pid] = (mono_anchor_ns, dict(base_doc))
                return {
                    "handle": f"state-{pid}-{now_ms}",
                    "state": "SUCCEEDED",
                    "detail": "state updated",
                }
            if attempt_id is not None:
                safe_h = _safe_handle(_attempt_text(attempt_id))
                existing_path = self.root / f"record-{safe_h}.json"
                if existing_path.exists():
                    existing = self._read(existing_path)
                    self._verify_record(existing)
                    if (
                        existing["provider_id"] != PASSAGE_PROVIDER_ID
                        or existing["content"].get("passage_id") != pid
                    ):
                        raise Conflict("attempt_id already bound to a different embodied record")
                    return {"handle": safe_h, "state": "SUCCEEDED", "detail": "idempotent replay"}
            rev = self._next_revision(memory_id, PASSAGE_PROVIDER_ID)
            handle = attempt_id or f"obs-{pid}-{rev}-{now_ms}"
            receipt = self._store_manifest_and_content(
                handle=handle,
                provider_id=PASSAGE_PROVIDER_ID,
                kind="experience",
                payload_schema=PASSAGE_STATE_SCHEMA,
                memory_id=memory_id,
                revision_id=rev,
                mission_id=mission_id,
                task_id=task_id,
                attempt_id=attempt_id,
                created_at_ms=now_ms,
                content=base_doc,
            )
            self._live_passages[pid] = (mono_anchor_ns, dict(base_doc))
            return receipt

    def inspect_passage_workflow(
        self,
        request: dict[str, Any],
        observed_status_lookup: Mapping[str, str],
        *,
        max_age_ms: int = 900_000,
    ) -> dict[str, Any]:
        """Execute a Node workflow `passage.inspect@v1` request and freeze its result."""
        with self.lock:
            attempt_id = _attempt_text(request.get("attempt_id"))
            invocation = request.get("invocation")
            if not isinstance(invocation, dict):
                raise ValueError("workflow invocation object required")
            intent = invocation.get("intent", invocation)
            params = intent.get("parameters", {})
            if not isinstance(params, dict):
                raise ValueError("workflow parameters object required")
            pid = _identifier(params.get("passage_id"), "passage_id")
            safe_h = _safe_handle(attempt_id)
            existing_path = self.root / f"record-{safe_h}.json"
            if existing_path.exists():
                existing = self._read(existing_path)
                self._verify_record(existing)
                if (
                    existing["provider_id"] != PASSAGE_PROVIDER_ID
                    or existing["content"].get("passage_id") != pid
                ):
                    raise Conflict("attempt_id already bound to a different embodied record")
                return {"handle": safe_h, "state": "SUCCEEDED", "detail": "idempotent replay"}
            if not isinstance(observed_status_lookup, Mapping) or pid not in observed_status_lookup:
                raise ValueError(f"passage observation unavailable for {pid}")
            status = observed_status_lookup[pid]
            if status not in {"open", "closed", "blocked"}:
                raise ValueError(f"invalid passage observation status for {pid}")
            return self.record_passage_observation(
                passage_id=pid,
                status=status,
                max_age_ms=max_age_ms,
                mission_id=str(invocation.get("mission_id", "")) or None,
                task_id=str(invocation.get("task_id", "")) or None,
                attempt_id=attempt_id,
                reason="active_inspection",
                publish_memory=True,
            )

    def read_passage_state(self, passage_id: str) -> dict[str, Any] | None:
        """Return the current passage State report with dynamically advancing sample_age_ms."""
        with self.lock:
            entry = self._live_passages.get(passage_id)
            if entry is None:
                return None
            mono_anchor_ns, doc = entry
            elapsed_ms = max(0, (time.monotonic_ns() - mono_anchor_ns) // 1_000_000)
            out = dict(doc)
            out["sample_age_ms"] = elapsed_ms
            return out

    def record_object_sighting(
        self,
        *,
        object_id: str,
        object_category: str,
        region_id: str,
        mission_id: str,
        task_id: str,
        confidence_label: str = "high",
        observed_at_ms: int | None = None,
        attempt_id: str | None = None,
    ) -> dict[str, Any]:
        """Persist an immutable `roboguide.memory.object-sighting/v0.1` Memory record."""
        with self.lock:
            oid = _identifier(object_id, "object_id")
            rid = _identifier(region_id, "region_id")
            now_ms = observed_at_ms if observed_at_ms is not None else (time.time_ns() // 1_000_000)
            memory_id = f"sighting-{oid}-{self.entity_id}"
            rev = self._next_revision(memory_id, SIGHTING_PROVIDER_ID)
            sighting_id = f"{memory_id}-{rev}"
            content: dict[str, Any] = {
                "schema_version": OBJECT_SIGHTING_SCHEMA,
                "memory_id": memory_id,
                "sighting_id": sighting_id,
                "object_id": oid,
                "object_category": object_category,
                "region_id": rid,
                "map_id": None,
                "position_xy_m": None,
                "observer_entity_id": self.entity_id,
                "source_node_id": self.node_id,
                "source_mission_id": mission_id,
                "source_task_id": task_id,
                "observed_at_ms": now_ms,
                "confidence_label": confidence_label,
                "artifact_digest": None,
                "motion_authorized": False,
            }
            handle = attempt_id or sighting_id
            return self._store_manifest_and_content(
                handle=handle,
                provider_id=SIGHTING_PROVIDER_ID,
                kind="semantic",
                payload_schema=OBJECT_SIGHTING_SCHEMA,
                memory_id=memory_id,
                revision_id=rev,
                mission_id=mission_id,
                task_id=task_id,
                attempt_id=attempt_id,
                created_at_ms=now_ms,
                content=content,
            )

    def record_failure_episode(
        self,
        *,
        region_id: str,
        operation_contract: str,
        robot_kind: str,
        failure_category: str,
        summary: str,
        mission_id: str,
        task_id: str,
        passage_id: str | None = None,
        recorded_at_ms: int | None = None,
        attempt_id: str | None = None,
    ) -> dict[str, Any]:
        """Persist an immutable `roboguide.memory.failure-episode/v0.1` Memory record."""
        with self.lock:
            rid = _identifier(region_id, "region_id")
            pid = _identifier(passage_id, "passage_id") if passage_id is not None else None
            now_ms = recorded_at_ms if recorded_at_ms is not None else (time.time_ns() // 1_000_000)
            memory_id = f"failure-{rid}-{robot_kind}-{self.entity_id}"
            rev = self._next_revision(memory_id, FAILURE_PROVIDER_ID)
            episode_id = f"{memory_id}-{rev}"
            content: dict[str, Any] = {
                "schema_version": FAILURE_EPISODE_SCHEMA,
                "memory_id": memory_id,
                "episode_id": episode_id,
                "region_id": rid,
                "passage_id": pid,
                "operation_contract": operation_contract,
                "executor_entity_id": self.entity_id,
                "robot_kind": robot_kind,
                "failure_category": failure_category,
                "summary": summary[:256],
                "source_mission_id": mission_id,
                "source_task_id": task_id,
                "recorded_at_ms": now_ms,
            }
            handle = attempt_id or episode_id
            return self._store_manifest_and_content(
                handle=handle,
                provider_id=FAILURE_PROVIDER_ID,
                kind="experience",
                payload_schema=FAILURE_EPISODE_SCHEMA,
                memory_id=memory_id,
                revision_id=rev,
                mission_id=mission_id,
                task_id=task_id,
                attempt_id=attempt_id,
                created_at_ms=now_ms,
                content=content,
            )

    def distill_attempt_failure(
        self,
        request: dict[str, Any],
        failure_receipt: dict[str, Any],
        *,
        scene_id: str,
        world_digest: str,
        robot_kind: str,
        region_id: str,
    ) -> dict[str, Any]:
        """Settle an attributed terminal refusal and persist its measured, conditional prior."""
        with self.lock:
            attempt = _attempt_text(request["attempt_id"])
            invocation = request["invocation"]
            mission = _identifier(invocation["mission_id"])
            task = _identifier(invocation["task_id"])
            intent = invocation.get("intent", invocation)
            operation = intent["operation"]
            if isinstance(operation, dict):
                operation = f"{operation['namespace']}.{operation['name']}@{operation['version']}"
            if (
                not isinstance(operation, str)
                or not re.fullmatch(r"[A-Za-z0-9_.-]+@[A-Za-z0-9_-]+", operation)
                or len(operation) > 128
            ):
                raise ValueError("invalid operation contract")
            receipt = failure_receipt
            if receipt.get("attempt_id") != attempt:
                raise Conflict("refusal differs from original attempt")
            handle = _safe_handle(attempt)
            path = self.root / f"record-{handle}.json"
            record = self._read(path) if path.exists() else None
            original_door = None
            if record is not None:
                self._verify_record(record)
                if record["provider_id"] != SCOPED_FAILURE_PROVIDER_ID:
                    raise Conflict("attempt already settled for a different failure binding")
                original_door = _identifier(record["content"]["passage_id"])
            try:
                door = _identifier(receipt.get("door_id", receipt.get("passage_id")))
            except ValueError as error:
                if original_door is None:
                    raise UnqualifiedRefusal("missing or invalid refusal door ID") from error
                door = original_door
            selected = intent["parameters"].get("route_id", intent["parameters"].get("passage_id"))
            if selected != door or (original_door is not None and door != original_door):
                raise Conflict("refusal differs from original passage")
            _identifier(scene_id)
            _identifier(region_id)
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", world_digest) or robot_kind not in {
                "quadruped",
                "wheeled",
                "drone",
                "manipulator",
                "other",
            }:
                raise ValueError("invalid deployment binding")
            identity = [
                self.entity_id,
                scene_id,
                world_digest,
                mission,
                task,
                attempt,
                door,
                region_id,
                operation,
                robot_kind,
            ]
            memory_id = "failure-" + hashlib.sha256(canonical(identity).encode()).hexdigest()
            if record is not None:
                if record["manifest"]["selector"]["memory_id"] != memory_id:
                    raise Conflict("attempt already settled for a different failure binding")
                return {
                    "handle": handle,
                    "state": "FAILED",
                    "detail": "idempotent replay",
                    "refusal_receipt": record["refusal_receipt"],
                }
            code = receipt.get("refusal", receipt.get("refusal_code"))
            categories = {
                "LOADED_CRATE_REFUSED": "payload_constraint",
                "ACCESS_REFUSED": "access_refused",
                "PASSAGE_BLOCKED": "passage_blocked",
            }
            loaded = receipt.get("crate_welded", receipt.get("cargo_loaded"))
            if (
                not isinstance(code, str)
                or code not in categories
                or type(loaded) is not bool
                or (code == "LOADED_CRATE_REFUSED" and not loaded)
            ):
                raise UnqualifiedRefusal("unqualified physical refusal")
            for key in ("stop_span_seconds", "stop_displacement_m", "robot_speed_mps"):
                v = receipt.get(key)
                if (
                    isinstance(v, bool)
                    or not isinstance(v, (float, int))
                    or (isinstance(v, float) and not math.isfinite(v))
                    or v < 0
                ):
                    raise UnqualifiedRefusal("invalid stop observation")
            if (
                receipt["stop_span_seconds"] < 4
                or receipt["stop_displacement_m"] > 0.01
                or receipt["robot_speed_mps"] > 0.01
            ):
                raise UnqualifiedRefusal("stop observation outside declared bounds")
            timestamp = receipt.get("unix_ns")
            if type(timestamp) is not int or timestamp < 1_000_000:
                raise UnqualifiedRefusal("missing original observation time")
            try:
                refusal_bytes = canonical(receipt).encode()
            except (ValueError, TypeError) as error:
                raise UnqualifiedRefusal("refusal has no finite JSON representation") from error
            if len(refusal_bytes) > 16384:
                raise UnqualifiedRefusal("original refusal exceeds local receipt bound")
            recorded = timestamp // 1_000_000
            content = dict(
                schema_version=SCOPED_FAILURE_SCHEMA,
                memory_id=memory_id,
                episode_id=memory_id,
                scene_id=scene_id,
                world_digest=world_digest,
                region_id=region_id,
                passage_id=door,
                operation_contract=operation,
                executor_entity_id=self.entity_id,
                robot_kind=robot_kind,
                failure_category=categories[code],
                summary=(
                    f"{door}: {code}; cargo_loaded={loaded}; "
                    f"stopped over {receipt['stop_span_seconds']} s."
                )[:256],
                source_mission_id=mission,
                source_task_id=task,
                source_execution_id=attempt,
                recorded_at_ms=recorded,
                applicable_conditions={"cargo_loaded": loaded, "refusal_code": code},
                physical_stop_verified=True,
                motion_authorized=False,
                localization_verified=False,
            )
            self._store_manifest_and_content(
                handle=handle,
                provider_id=SCOPED_FAILURE_PROVIDER_ID,
                kind="experience",
                payload_schema=SCOPED_FAILURE_SCHEMA,
                memory_id=memory_id,
                revision_id=self._next_revision(memory_id, SCOPED_FAILURE_PROVIDER_ID),
                mission_id=mission,
                task_id=task,
                attempt_id=attempt,
                created_at_ms=recorded,
                content=content,
                refusal_receipt=receipt,
            )
            return {
                "handle": handle,
                "state": "FAILED",
                "detail": content["summary"],
                "refusal_receipt": receipt,
            }

    def settle_delivery_workflow(
        self,
        request: dict[str, Any],
        terminal: dict[str, Any],
        *,
        scene_id: str,
        world_digest: str,
        robot_kind: str,
        region_id: str,
    ) -> dict[str, Any]:
        """Consume the local executor's terminal result without initiating another execution."""
        if terminal.get("state") == "FAILED" and isinstance(terminal.get("refusal_receipt"), dict):
            try:
                return self.distill_attempt_failure(
                    request,
                    terminal["refusal_receipt"],
                    scene_id=scene_id,
                    world_digest=world_digest,
                    robot_kind=robot_kind,
                    region_id=region_id,
                )
            except MemoryCapacityExceeded:
                return {**terminal, "memory_status": "capacity_exhausted"}
            except UnqualifiedRefusal:
                # The local terminal and the eligibility of its Memory prior are independent.
                return terminal
        return terminal

    def status(self, handle: str) -> dict[str, Any]:
        """Return completion state for a previously admitted local workflow handle."""
        with self.lock:
            rec_path = self.root / f"record-{_identifier(handle, 'handle')}.json"
            if not rec_path.exists():
                raise Conflict("unknown embodied workflow handle")
            rec = self._read(rec_path)
            self._verify_record(rec)
            sel = rec["manifest"]["selector"]
            return {
                "handle": handle,
                "state": "FAILED"
                if rec["provider_id"] == SCOPED_FAILURE_PROVIDER_ID
                else "SUCCEEDED",
                "detail": f"verified {sel['memory_id']}/{sel['revision_id']}",
            }

    def discover(self, provider_id: str) -> dict[str, Any]:
        """Return verified publishable manifests belonging to `provider_id`."""
        with self.lock:
            manifests = []
            for rec in self._records():
                self._verify_record(rec)
                if rec["provider_id"] == provider_id:
                    manifests.append(rec["manifest"])
            return {"manifests": manifests}

    def export(self, provider_id: str, manifest: dict[str, Any]) -> dict[str, Any]:
        """Verify bytes against `manifest` and return relative handoff file path."""
        with self.lock:
            for rec in self._records():
                if rec["provider_id"] == provider_id and rec["manifest"] == manifest:
                    return {"path": self._verify_record(rec).name}
            raise Conflict("requested manifest is not owned by this embodied provider")
