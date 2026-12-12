"""Automatic failure settlement at the local executor boundary, without dispatch authority."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import stat
import threading
from collections.abc import Callable
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import Any

from .embodied_memory import EmbodiedMemoryStore
from .journal import Conflict, canonical

LOG = logging.getLogger(__name__)
TERMINAL_SCHEMA = "roboguide.local.delivery-terminal/v0.1"
MAX_TERMINAL_BYTES = 131072


@dataclass(frozen=True, slots=True)
class DeliveryBinding:
    """Freeze locally managed scene and vehicle attributes independently of a plan."""

    scene_id: str
    world_digest: str
    robot_kind: str
    region_id: str
    operation_contract: str = "object.relocate@v1"

    def __post_init__(self) -> None:
        """Refuse ambiguous or partial deployment bindings at startup."""
        if (
            not all(
                isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", v)
                for v in (self.scene_id, self.region_id)
            )
            or not re.fullmatch(r"[A-Za-z0-9_.-]+@[A-Za-z0-9_-]+", self.operation_contract)
            or self.robot_kind not in {"quadruped", "wheeled", "drone", "manipulator", "other"}
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", self.world_digest)
        ):
            raise ValueError("invalid local delivery binding")

    def identity(self, store: EmbodiedMemoryStore) -> dict[str, str]:
        """Bind a terminal to the original published node, executor, scene and world."""
        return dict(
            node_id=store.node_id,
            entity_id=store.entity_id,
            scene_id=self.scene_id,
            world_digest=self.world_digest,
            robot_kind=self.robot_kind,
            region_id=self.region_id,
            operation_contract=self.operation_contract,
        )


class DeliverySettlement:
    """Consume only an executor's own terminal and the original invocation it settled."""

    def __init__(self, store: EmbodiedMemoryStore, binding: DeliveryBinding) -> None:
        """Use the same exclusive store as the Connector's ordinary Memory provider."""
        self.store = store
        self.binding = binding

    def settle(self, request: dict[str, Any], terminal: dict[str, Any]) -> dict[str, Any]:
        """Keep execution truth independent from eligibility and storage of its planning prior."""
        receipt = terminal.get("refusal_receipt")
        if terminal.get("state") != "FAILED" or not isinstance(receipt, dict):
            return terminal
        invocation = request["invocation"]
        if not isinstance(invocation, dict):
            raise Conflict("original delivery invocation is absent")
        intent = invocation.get("intent", invocation)
        if not isinstance(intent, dict) or not isinstance(intent.get("parameters"), dict):
            raise Conflict("original delivery parameters are absent")
        operation = intent["operation"]
        if isinstance(operation, dict):
            if set(operation) != {"namespace", "name", "version"} or not all(
                isinstance(v, str) for v in operation.values()
            ):
                raise Conflict("invalid delivery operation")
            operation = f"{operation['namespace']}.{operation['name']}@{operation['version']}"
        if operation != self.binding.operation_contract:
            raise Conflict("unexpected delivery operation")
        params = intent["parameters"]
        route = params.get("route_id", params.get("passage_id"))
        if not isinstance(route, str) or ("passage_id" in params and params["passage_id"] != route):
            raise Conflict("an explicit original passage is required")
        if "memory_status" in terminal:
            raise Conflict("executor cannot assign the memory disposition")
        if (
            receipt.get("attempt_id") != request["attempt_id"]
            or any(
                key in terminal and terminal[key] != value
                for key, value in (
                    ("attempt_id", request["attempt_id"]),
                    ("mission_id", invocation["mission_id"]),
                    ("task_id", invocation["task_id"]),
                )
            )
            or any(
                key in receipt and receipt[key] != value
                for key, value in self.binding.identity(self.store).items()
            )
            or any(
                key in receipt and receipt[key] != expected
                for key, expected in (
                    ("door_id", route),
                    ("passage_id", route),
                    ("mission_id", invocation["mission_id"]),
                    ("task_id", invocation["task_id"]),
                )
            )
            or (
                "execution_id" in invocation and invocation["execution_id"] != request["attempt_id"]
            )
        ):
            raise Conflict("delivery refusal differs from its original invocation")
        if (
            "cargo_loaded" in receipt
            and "crate_welded" in receipt
            and receipt["cargo_loaded"] is not receipt["crate_welded"]
        ):
            raise Conflict("contradictory physical load evidence")
        if (
            "refusal" in receipt
            and "refusal_code" in receipt
            and receipt["refusal"] != receipt["refusal_code"]
        ):
            raise Conflict("contradictory refusal codes")
        result = self.store.settle_delivery_workflow(
            request,
            terminal,
            scene_id=self.binding.scene_id,
            world_digest=self.binding.world_digest,
            robot_kind=self.binding.robot_kind,
            region_id=self.binding.region_id,
        )
        if result is terminal or result.get("memory_status") == "capacity_exhausted":
            return result
        if canonical(result.get("refusal_receipt")) != canonical(receipt):
            raise Conflict("conflicting physical receipt for an existing attempt")
        return {**terminal, "memory_status": "recorded"}

    def wrap(
        self, executor: Callable[[dict[str, Any]], dict[str, Any]]
    ) -> Callable[[dict[str, Any]], dict[str, Any]]:
        """Attach to a local executor without retrying it or interpreting free-form text."""

        def execute(request: dict[str, Any]) -> dict[str, Any]:
            """Freeze the original request before handing it to the deployment executor."""
            original = json.loads(canonical(request))
            terminal = executor(request)
            try:
                return self.settle(original, terminal)
            except (KeyError, ValueError, TypeError, OSError, OverflowError) as error:
                LOG.warning("delivery prior unavailable (%s)", type(error).__name__)
                return {**terminal, "memory_status": "rejected"}

        return execute


class DeliveryTerminalSource:
    """Recover committed delivery failures from a trusted local executor's private directory."""

    def __init__(self, directory: Path, settlement: DeliverySettlement) -> None:
        """Keep this optional read-only source outside all HTTP and model inputs."""
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError("delivery terminal directory must be a real directory")
        self.directory = directory.resolve()
        self.settlement = settlement
        self._lock = threading.Lock()
        self._seen: set[str] = set()
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._worker = threading.Thread(target=self._poll, name="delivery-terminals")

    def start(self) -> None:
        """Observe committed files independently from discovery GETs and hardware sampling."""
        self._worker.start()

    def close(self) -> None:
        """Join any in-flight settlement before closing its store."""
        self._stop.set()
        self._worker.join()

    def ready(self) -> bool:
        """Require a completed observation cycle before exposing the delivery provider."""
        return self._ready.is_set() and self._worker.is_alive()

    def _poll(self) -> None:
        """Retry a failed local scan at bounded frequency without touching the executor."""
        while not self._stop.is_set():
            try:
                self.ingest()
                self._ready.set()
            except (
                ValueError,
                KeyError,
                TypeError,
                OSError,
                OverflowError,
                RecursionError,
            ) as error:
                self._ready.clear()
                LOG.warning("delivery terminal scan refused (%s)", type(error).__name__)
            self._stop.wait(1)

    def _read(self, path: Path) -> dict[str, Any]:
        """Read a bounded regular file and verify the exact immutable handoff bytes."""
        if path.is_symlink() or not stat.S_ISREG(path.stat().st_mode):
            raise Conflict("invalid terminal file type")
        flags = (
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_BINARY", 0)
        )
        with os.fdopen(os.open(path, flags), "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise Conflict("terminal must be a regular file")
            raw = source.read(MAX_TERMINAL_BYTES + 1)
        if len(raw) > MAX_TERMINAL_BYTES or path.name != hashlib.sha256(raw).hexdigest() + ".json":
            raise Conflict("terminal identity or size invalid")
        doc = json.loads(raw)
        if (
            not isinstance(doc, dict)
            or set(doc) != {"schema", "binding", "request", "terminal"}
            or doc["schema"] != TERMINAL_SCHEMA
            or doc["binding"] != self.settlement.binding.identity(self.settlement.store)
            or not isinstance(doc["request"], dict)
            or not isinstance(doc["terminal"], dict)
            or canonical(doc).encode() != raw
        ):
            raise Conflict("invalid terminal handoff or deployment")
        return doc

    def ingest(self) -> int:
        """Import each committed terminal once and safely replay immutable bindings on startup."""
        with self._lock:
            added = 0
            if self.directory.is_symlink() or not self.directory.is_dir():
                raise Conflict("delivery source unavailable")
            limit = self.settlement.store.max_records
            paths = list(islice(self.directory.glob("*.json"), limit + 1))
            if len(paths) > limit:
                raise Conflict("too many delivery terminals")
            self._seen.intersection_update(path.name for path in paths)
            for path in sorted(paths):
                if self._stop.is_set():
                    break
                if path.name in self._seen:
                    continue
                doc = self._read(path)
                terminal = doc["terminal"]
                if terminal.get("state") != "FAILED" or not isinstance(
                    terminal.get("refusal_receipt"), dict
                ):
                    raise Conflict("only structured delivery refusals can be imported")
                result = self.settlement.settle(doc["request"], terminal)
                if result.get("memory_status") != "recorded":
                    raise Conflict("delivery failure did not qualify or capacity exhausted")
                self._seen.add(path.name)
                added += 1
            return added


@dataclass(frozen=True, slots=True)
class NativeFailureReporter:
    """Observe a trusted failed delivery leaf only after Pilot's attributable terminal."""

    settlement: DeliverySettlement
    provider_id: str
    contract_id: str

    def __post_init__(self) -> None:
        """Require a specific local tool, never a wildcard provider or contract."""
        if not all(
            isinstance(x, str) and x.strip() and "*" not in x
            for x in (self.provider_id, self.contract_id)
        ):
            raise ValueError("a fixed native delivery provider and contract are required")

    def profile(self) -> dict[str, Any]:
        """Fence journal recovery against changes in deployment or provider attribution."""
        return dict(
            binding=self.settlement.binding.identity(self.settlement.store),
            provider_id=self.provider_id,
            contract_id=self.contract_id,
        )

    def report(self, row: dict[str, Any], events: list[dict[str, Any]]) -> None:
        """Replay only already retained evidence, with no new native Task or abort."""
        if row["state"] != "FAILED" or not row["dispatched"] or row["cancel_requested"]:
            return
        if hashlib.sha256(canonical(row["request"]).encode()).hexdigest() != row["digest"]:
            raise Conflict("delivery request integrity check failed")
        detail = json.loads(row["detail"])
        if (
            detail.get("basis") != "robonix-pilot-task-result/v1"
            or detail.get("native_status") != "failed"
        ):
            return
        if (
            detail.get("session_id") != row["session_id"]
            or detail.get("request_task_id") != row["task_id"]
            or detail.get("evidence_event_count") != len(events)
        ):
            raise Conflict("native terminal lost its evidence binding")
        matches: dict[str, dict[str, Any]] = {}
        for record in events:
            if record["source"] != "task":
                continue
            event = json.loads(record["decoded"])
            if (
                event.get("session_id") != row["session_id"]
                or json.loads(record["provider"]) != row["progress"]["provider"]
            ):
                raise Conflict("foreign native receipt")
            observations = [event["node_state"]] if event.get("kind") == "node_state" else []
            batch = event.get("batch_result") if event.get("kind") == "batch_result" else None
            if batch and batch.get("session_id") == row["session_id"]:
                observations.extend(
                    item for item in batch["results"] if item["plan_id"] == batch["plan_id"]
                )
            for item in observations:
                leaf = item.get("leaf_result")
                if (
                    not leaf
                    or item.get("state") != 3
                    or item.get("plan_id") not in detail["plan_ids"]
                    or leaf.get("provider_id") != self.provider_id
                    or leaf.get("contract_id") != self.contract_id
                    or leaf.get("success") is not False
                    or not leaf.get("call_id")
                ):
                    continue
                output = leaf["output"]
                if len(output.encode()) > 16384:
                    raise Conflict("oversized delivery refusal")
                doc = json.loads(output)
                if (
                    not isinstance(doc, dict)
                    or doc.get("schema") != "roboguide.local.delivery-refusal/v0.1"
                    or doc.get("session_id") != row["session_id"]
                    or doc.get("call_id") != leaf["call_id"]
                    or doc.get("plan_id") != item["plan_id"]
                    or not isinstance(doc.get("refusal_receipt"), dict)
                ):
                    raise Conflict("unaligned native delivery observation")
                matches[canonical(doc)] = doc
        if not matches:
            return
        if len(matches) != 1:
            raise Conflict("multiple distinct refusals for this native attempt")
        doc = next(iter(matches.values()))
        receipt = doc["refusal_receipt"]
        if receipt.get("attempt_id") != row["attempt"]:
            raise Conflict("foreign native attempt")
        result = self.settlement.settle(
            row["request"], dict(state="FAILED", handle=row["handle"], refusal_receipt=receipt)
        )
        if result.get("memory_status") != "recorded":
            LOG.warning(
                "native refusal not recorded: %s", result.get("memory_status", "unqualified")
            )
