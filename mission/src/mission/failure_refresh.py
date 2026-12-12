"""Run bounded startup verification and periodic refresh for a single service identity."""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass

from mission.grounding_reader import HttpMissionGroundingReader
from mission.models import JSONObject
from mission.security_context import HTTP_TENANT, authenticated_tenant

LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class FailureRefreshPolicy:
    """Fixed Artifact tenant and resource bounds for one opt-in refresher."""

    tenant: str
    interval_seconds: int = 30
    batch_size: int = 32

    def __post_init__(self) -> None:
        """Forbid wildcards, request-controlled headers and unbounded refresh settings."""
        if (
            not isinstance(self.tenant, str)
            or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", self.tenant)
            or type(self.interval_seconds) is not int
            or not 1 <= self.interval_seconds <= 86400
            or type(self.batch_size) is not int
            or not 1 <= self.batch_size <= 64
        ):
            raise ValueError("invalid failure refresh policy")


class FailureIndexWorker:
    """Keep index acquisition out of the HTTP writer and retain ordinary capture checks."""

    def __init__(self, reader: HttpMissionGroundingReader, policy: FailureRefreshPolicy) -> None:
        """Retain a process-local reader without opening a second catalog or writer."""
        self._reader = reader
        self.policy = policy
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._state = "stopped"
        self._batches = 0
        self._errors = 0
        self._reads = 0
        self._pending: int | None = None

    def start(self) -> None:
        """Start exactly one worker after the service owns the HTTP lease."""
        with self._lock:
            if self._thread is not None:
                raise RuntimeError("failure index worker already started")
            self._stop.clear()
            self._state = "warming"
            self._thread = threading.Thread(target=self._run, name="mission-failure-index")
            self._thread.start()

    def close(self) -> None:
        """Interrupt the batch loop and join before releasing the service lock."""
        self._stop.set()
        with self._lock:
            thread = self._thread
        if thread is not None:
            thread.join()
        with self._lock:
            self._state = "stopped"
            self._thread = None

    def status(self) -> str:
        """Expose only aggregate readiness on the public health interface."""
        with self._lock:
            return self._state

    def permits(self) -> bool:
        """A completed refresh never conveys another tenant's approval or visibility."""
        return (
            not self._stop.is_set()
            and authenticated_tenant() == self.policy.tenant
            and self.status() == "ready"
        )

    def metrics(self) -> JSONObject:
        """Expose service-wide transport counts without receipt or tenant identifiers."""
        with self._lock:
            return dict(
                batches=self._batches,
                errors=self._errors,
                body_requests=self._reads,
                pending=self._pending,
            )

    def _run(self) -> None:
        """Verify under the explicit service tenant, never a captured caller context."""
        token = HTTP_TENANT.set((self.policy.tenant, False))
        try:
            while not self._stop.is_set():
                try:
                    self._refresh()
                except (
                    ValueError,
                    RuntimeError,
                    OSError,
                    KeyError,
                    TypeError,
                    OverflowError,
                ) as error:
                    LOG.warning("failure index refresh unavailable (%s)", type(error).__name__)
                    with self._lock:
                        self._state = "unavailable"
                        self._errors += 1
                self._stop.wait(self.policy.interval_seconds)
        finally:
            with self._lock:
                self._state = "stopped" if self._stop.is_set() else "unavailable"
            HTTP_TENANT.reset(token)

    def _refresh(self) -> None:
        """Stop on no progress instead of spinning across errors or a capacity overflow."""
        previous: int | None = None
        while not self._stop.is_set():
            result = self._reader.refresh_failure_index(
                max_bodies=self.policy.batch_size, cancelled=self._stop.is_set
            )
            with self._lock:
                self._batches += 1
                self._reads += result.body_requests
                self._pending = result.pending_candidates
                if not result.pending_candidates:
                    self._state = "ready"
                    return
            if not result.indexed_candidates or (
                previous is not None and previous <= result.pending_candidates
            ):
                raise RuntimeError("failure index did not advance")
            previous = result.pending_candidates
