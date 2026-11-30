"""Measure and bucket Node-local load and available GPU memory without inventing capacity."""

from __future__ import annotations

import csv
import math
import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

MIB = 1 << 20
U64_MAX = (1 << 64) - 1
BACKENDS = ("none", "nvidia-smi", "jetson-meminfo", "mthreads-gmi", "auto")


def load_millionths() -> int | None:
    """Measure one-minute system load per online CPU, leaving unsupported hosts unknown."""
    try:
        cpus = os.sysconf("SC_NPROCESSORS_ONLN")
        load = os.getloadavg()[0]
        if cpus > 0 and math.isfinite(load) and load >= 0:
            return int(load * 1_000_000 / cpus)
    except (AttributeError, OSError, ValueError, OverflowError):
        pass
    return None


def auto_backend(model: Path = Path("/proc/device-tree/model")) -> str:
    """Use Jetson's reported model or one unambiguous installed discrete GPU probe."""
    try:
        if b"jetson" in model.read_bytes().lower():
            return "jetson-meminfo"
    except OSError:
        pass
    found = [name for name in ("nvidia-smi", "mthreads-gmi") if shutil.which(name)]
    return found[0] if len(found) == 1 else "none"


def _mthreads_bytes(output: str) -> int | None:
    """Read the single memory.free CSV field; require explicit, consistent units and one GPU."""
    rows = list(csv.reader(output.strip().splitlines(), skipinitialspace=True, strict=True))
    if len(rows) != 2 or len(rows[0]) != len(rows[1]):
        return None
    fields = [
        (index, header.group(1))
        for index, column in enumerate(rows[0])
        if (header := re.fullmatch(r"memory\.free(?:\s*\[(MiB|MB|B)\])?", column.strip()))
    ]
    if len(fields) != 1:
        return None
    index, unit = fields[0]
    cell = re.fullmatch(r"([0-9]{1,20})\s*(MiB|MB|B)?", rows[1][index].strip())
    if not cell or (unit and cell[2] and cell[2] != unit):
        return None
    scale = {"B": 1, "MB": 1_000_000, "MiB": MIB}.get(unit or cell[2] or "")
    return int(cell[1]) * scale if scale else None


def gpu_bytes(
    backend: str, index: int | None = None, meminfo: Path = Path("/proc/meminfo")
) -> int | None:
    """Read one GPU or Jetson unified MemAvailable; unsupported or ambiguous samples stay null."""
    try:
        if backend == "jetson-meminfo":
            if index is not None:
                return None
            lines = [
                line
                for line in meminfo.read_bytes().splitlines()
                if line.startswith(b"MemAvailable:")
            ]
            if len(lines) == 1 and (
                match := re.fullmatch(rb"MemAvailable:\s+([0-9]{1,20})\s+kB\s*", lines[0])
            ):
                return int(match[1]) * 1024
            return None
        if backend not in ("nvidia-smi", "mthreads-gmi"):
            return None
        args = (
            [backend, "--query-gpu=memory.free", "--format=csv,noheader,nounits"]
            if backend == "nvidia-smi"
            else [backend, "--query-gpu"]
        )
        if index is not None:
            args.extend(["-i", str(index)])
        output = subprocess.run(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            check=True,
            timeout=1.0,
            encoding="utf-8",
            env={**os.environ, "LC_ALL": "C"},
        ).stdout.strip()
        if backend == "mthreads-gmi":
            return _mthreads_bytes(output)
        if re.fullmatch(r"[0-9]{1,20}", output):
            return int(output) * MIB
    except (OSError, subprocess.SubprocessError, ValueError, csv.Error):
        pass
    return None


def _bucket(value: int | None, step: int) -> int | None:
    """Round a measured unsigned wire value down; zero remains distinct from missing."""
    return value // step * step if value is not None and 0 <= value <= U64_MAX else None


class Sampler:
    """Serialize refreshes and retain at most one immutable sample for the configured TTL."""

    def __init__(
        self,
        backend: str = "none",
        *,
        index: int | None = None,
        load_bucket: int = 50_000,
        gpu_bucket_mib: int = 512,
        ttl_ms: int = 2000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Validate bucket sizes and choose a single read-only probe once at startup."""
        if (
            backend not in BACKENDS
            or load_bucket <= 0
            or gpu_bucket_mib <= 0
            or not 0 <= ttl_ms <= 60_000
        ):
            raise ValueError("invalid backend, bucket size or cache TTL (0..60000 ms)")
        self.backend = auto_backend() if backend == "auto" else backend
        if index is not None and (index < 0 or self.backend not in ("nvidia-smi", "mthreads-gmi")):
            raise ValueError("a GPU index requires a discrete GPU backend")
        self.index = index
        self._load_bucket = load_bucket
        self._gpu_bucket = gpu_bucket_mib * MIB
        self._ttl = ttl_ms / 1000
        self._clock = clock
        self._lock = threading.Lock()
        self._until = 0.0
        self._sample: dict[str, object] | None = None

    def metrics(self) -> dict[str, object]:
        """Reuse one complete sample, including failures, until its original expiry."""
        with self._lock:
            now = self._clock()
            if self._sample is None or now >= self._until:
                self._sample = {
                    "schema_version": "roboguide.scheduling-metrics/v0.1",
                    "queue_delay_ms": None,
                    "travel_distance_um": None,
                    "traffic_delay_ms": None,
                    "load_millionths": _bucket(load_millionths(), self._load_bucket),
                    "gpu_memory_bytes": _bucket(
                        gpu_bytes(self.backend, self.index), self._gpu_bucket
                    ),
                }
                self._until = now + self._ttl
            return self._sample.copy()
