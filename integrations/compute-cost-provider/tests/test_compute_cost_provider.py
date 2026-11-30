"""Exercise measured telemetry, unknowns, provenance units and a real loopback HTTP boundary."""

import json
import os
import shutil
import subprocess
import threading
import tomllib
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest
from roboguide_compute_cost import metrics
from roboguide_compute_cost.__main__ import handler


@pytest.mark.parametrize(
    ("backend", "output", "expected"),
    [
        ("nvidia-smi", "2561\n", 2561 * metrics.MIB),
        ("nvidia-smi", "0\n", 0),
        ("nvidia-smi", "32\n8192\n", None),
        ("nvidia-smi", "N/A", None),
        ("mthreads-gmi", "device index, memory.free [MiB]\n0, 801\n", 801 * metrics.MIB),
        ("mthreads-gmi", "memory.free,memory.used\n128 MB,900 MiB\n", 128_000_000),
        ("mthreads-gmi", "memory.free [MiB]\n128 B\n", None),
        ("mthreads-gmi", "memory.free\n128\n", None),
        ("mthreads-gmi", "memory.free [MiB]\nN/A\n", None),
        ("mthreads-gmi", "memory.used [MiB]\n890\n", None),
        ("mthreads-gmi", "memory.free [MiB]\n1\n2\n", None),
    ],
)
def test_discrete_source(
    monkeypatch: pytest.MonkeyPatch, backend: str, output: str, expected: int | None
) -> None:
    """Check the actual vendor command and refuse ambiguous memory, units or devices."""
    probe = Mock(return_value=subprocess.CompletedProcess([], 0, output))
    monkeypatch.setattr(subprocess, "run", probe)
    assert metrics.gpu_bytes(backend, 2) == expected
    args = probe.call_args.args[0]
    assert args[-2:] == ["-i", "2"]
    assert args[:-2] == (
        ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"]
        if backend == "nvidia-smi"
        else ["mthreads-gmi", "--query-gpu"]
    )
    assert 0 < probe.call_args.kwargs["timeout"] <= 1.0


@pytest.mark.parametrize(
    "error",
    [FileNotFoundError(), subprocess.CalledProcessError(1, []), subprocess.TimeoutExpired([], 1)],
)
def test_unavailable_probe_is_cached_as_unknown(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """Concurrent failures must neither create zero memory nor cause another fork before expiry."""
    probe = Mock(side_effect=error)
    monkeypatch.setattr(subprocess, "run", probe)
    clock = [10.0]
    sampler = metrics.Sampler("nvidia-smi", clock=lambda: clock[0])
    with ThreadPoolExecutor(max_workers=8) as pool:
        pending = [pool.submit(sampler.metrics) for _ in range(16)]
    assert all(f.result()["gpu_memory_bytes"] is None for f in pending)
    assert probe.call_count == 1
    clock[0] += 2
    assert sampler.metrics()["gpu_memory_bytes"] is None
    assert probe.call_count == 2


def test_jetson_and_cpu_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Identify Jetson separately and use only its measured MemAvailable."""
    probe = Mock(side_effect=AssertionError("no subprocess expected"))
    monkeypatch.setattr(subprocess, "run", probe)
    monkeypatch.setattr(shutil, "which", lambda name: None)
    model = tmp_path / "model"
    assert metrics.auto_backend(model) == "none"
    model.write_bytes(b"NVIDIA Jetson AGX Thor\0")
    assert metrics.auto_backend(model) == "jetson-meminfo"
    info = tmp_path / "meminfo"
    assert metrics.gpu_bytes("jetson-meminfo", meminfo=info) is None
    for body in (
        "MemTotal: 256 kB\n",
        "MemAvailable: -2 kB\n",
        "MemAvailable: 12 MB\n",
        "MemAvailable: 12 kB\nMemAvailable: 15 kB\n",
    ):
        info.write_text(body)
        assert metrics.gpu_bytes("jetson-meminfo", meminfo=info) is None
    info.write_text("MemTotal: 890 kB\nMemAvailable: 130 kB\n")
    assert metrics.gpu_bytes("jetson-meminfo", meminfo=info) == 130 * 1024
    assert metrics.gpu_bytes("none", meminfo=info) is None
    probe.assert_not_called()


def test_buckets_http_and_examples(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check measured floors across refreshes, both HTTP responses and the deployed source join."""
    monkeypatch.setattr(os, "sysconf", lambda key: 2)
    load = [2.31]
    monkeypatch.setattr(os, "getloadavg", lambda: (load[0], 0.0, 0.0))
    probe = Mock(return_value=subprocess.CompletedProcess([], 0, "1250"))
    monkeypatch.setattr(subprocess, "run", probe)
    clock = [0.0]
    sampler = metrics.Sampler("nvidia-smi", clock=lambda: clock[0])
    with ThreadingHTTPServer(("127.0.0.1", 0), handler(sampler)) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            with urlopen(base + "/v1/health", timeout=2) as response:
                assert json.load(response)["health_state"] == "ONLINE"
            probe.assert_not_called()
            with urlopen(base + "/v1/scheduling-cost", timeout=2) as response:
                expected = {
                    "schema_version": "roboguide.scheduling-metrics/v0.1",
                    "queue_delay_ms": None,
                    "traffic_delay_ms": None,
                    "travel_distance_um": None,
                    "load_millionths": 1_150_000,
                    "gpu_memory_bytes": 1024 * metrics.MIB,
                }
                assert json.load(response) == expected
            load[0] = 2.39
            probe.return_value = subprocess.CompletedProcess([], 0, "1310")
            clock[0] += 2
            assert sampler.metrics() == expected
            with pytest.raises(HTTPError) as error:
                urlopen(base + "/other", timeout=2)
            assert error.value.code == 404
        finally:
            server.shutdown()
            worker.join()
    root = Path(__file__).resolve().parents[1]
    export = tomllib.loads((root / "node.cost-addon.toml").read_text())["state_exports"][0]
    cost = json.loads((root / "state-policy.example.json").read_text())["scheduling_costs"][
        "gpu-load"
    ]
    assert cost["policy"]["channel_id"] == export["id"]
    assert cost["policy"]["object"]["object_id"] == cost["node_id"] == export["object_id"]
    assert cost["policy"]["allowed_sources"][0]["local_system_id"] == export["owner"]
    assert (
        cost["policy"]["payload_schema"] == export["payload_schema"] == expected["schema_version"]
    )
    assert (
        export["interval_ms"] == 2000
        and cost["policy"]["max_age_ms"] == export["valid_for_ms"] == 10000
    )
    assert cost["terms"][0]["maximum"] == 1_024_000_000
