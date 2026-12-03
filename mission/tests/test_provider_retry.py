"""Loopback HTTP tests for bounded provider retries and per-attempt provenance."""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from mission.models import JSONObject
from mission.provenance import trace_deliberation
from mission.provider_errors import MissionProviderError
from mission.responses import _ResponsesClient
from test_planners import _local_settings, _response


@pytest.fixture(autouse=True)
def direct_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep these protocol tests on their own listener regardless of the host proxy."""
    monkeypatch.setenv("no_proxy", "127.0.0.1")


@contextmanager
def provider(replies: list[int | str]) -> Iterator[tuple[_ResponsesClient, list[object]]]:
    """Serve the designated wire outcomes and record each actual POST."""
    posts: list[object] = []
    release = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        """Expose an isolated upstream with controlled response timing."""

        def log_message(self, format: str, *args: object) -> None:
            """Keep test transport output quiet."""

        def do_POST(self) -> None:  # noqa: N802
            """Emit one response, connection closure, or a body outliving the total budget."""
            posts.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            reply = replies[len(posts) - 1]
            if reply == "disconnect":
                self.connection.shutdown(socket.SHUT_RDWR)
                return
            status = reply if isinstance(reply, int) else 200
            raw = (
                b"{}" if reply == "invalid-schema" else json.dumps(_response({"ok": True})).encode()
            )
            self.send_response(status)
            wire_length = len(raw) + (1 if reply == "truncated-frame" else 0)
            self.send_header("Content-Length", str(wire_length))
            self.send_header("X-Request-Id", f"attempt-{len(posts)}")
            self.end_headers()
            if reply == "drip":
                for byte in raw:
                    if release.wait(0.04):
                        break
                    self.wfile.write(bytes([byte]))
                    self.wfile.flush()
            elif reply == "truncated-json":
                self.wfile.write(raw[:-1])
            else:
                self.wfile.write(raw)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        settings = _local_settings()
        settings = replace(
            settings,
            provider=replace(settings.provider, base_url=f"http://127.0.0.1:{server.server_port}"),
        )
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        try:
            yield _ResponsesClient(settings, {"OPENAI_API_KEY": "fixture-only"}), posts
        finally:
            release.set()
            server.shutdown()
            worker.join()


def infer(client: _ResponsesClient, timeout: float = 2) -> JSONObject:
    """Use the same inference entry point as Planner, Reviewer and Repairer."""
    return client._request(
        model="fixture",
        instructions="test",
        input_text="test",
        schema_name="mission_plan_v0",
        schema={},
        timeout_seconds=timeout,
    )


@pytest.mark.parametrize(
    "initial", [429, 502, 503, 504, "disconnect", "truncated-json", "truncated-frame"]
)
def test_transient_provider_recovers_with_both_attempt_timings(
    initial: int | str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Repeat one identical inference and retain both original wire observations."""
    monkeypatch.setattr("mission.responses._RETRY_DELAYS", (0.01, 0.02))
    with (
        provider([initial, 200]) as (client, posts),
        trace_deliberation("retry", "fixture") as trace,
    ):
        assert infer(client) == _response({"ok": True})
        assert len(posts) == 2 and posts[0] == posts[1]
        attempts = [json.loads(row)["http_timing"] for row in trace.calls]
        first_status = initial if isinstance(initial, int) else None
        if initial in {"truncated-json", "truncated-frame"}:
            first_status = 200
            assert attempts[0]["failure_phase"] == "reading_body"
        assert [a["http_status_code"] for a in attempts] == [first_status, 200]
        assert attempts[-1]["upstream_request_id"] == "attempt-2"


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422, 500, "invalid-schema"])
def test_nontransient_provider_failure_is_single_attempt(status: int | str) -> None:
    """Permanent HTTP and structured-output errors cannot spend another call."""
    with provider([status]) as (client, posts), pytest.raises(MissionProviderError) as caught:
        infer(client)
    assert len(posts) == 1
    assert caught.value.status_code == (status if isinstance(status, int) else None)


def test_repeated_502_preserves_last_status_and_attempt_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exhaustion retains the HTTP status and counts all three actual POSTs."""
    monkeypatch.setattr("mission.responses._RETRY_DELAYS", (0.01, 0.02))
    with (
        provider([502] * 3) as (client, posts),
        pytest.raises(MissionProviderError, match="3 HTTP attempts") as caught,
    ):
        infer(client)
    assert len(posts) == 3 and caught.value.status_code == 502


def test_backoff_and_slow_body_share_original_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip a backoff that cannot fit and bound a body that makes slow continuous progress."""
    with provider([502]) as (client, posts), pytest.raises(MissionProviderError) as first:
        infer(client, 0.25)
    assert first.value.status_code == 502 and len(posts) == 1
    monkeypatch.setattr("mission.responses._RETRY_DELAYS", (0.02, 0.02))
    with (
        provider([502, "drip"]) as (client, posts),
        trace_deliberation("deadline", "fixture") as trace,
    ):
        start = time.monotonic()
        with pytest.raises(MissionProviderError):
            infer(client, 0.25)
        assert time.monotonic() - start < 0.7
        assert len(posts) == 2
        assert json.loads(trace.calls[-1])["http_timing"]["failure_phase"] == "reading_body"


def test_expired_dns_lookup_does_not_send_a_late_post(monkeypatch: pytest.MonkeyPatch) -> None:
    """After DNS returns late, release the bounded worker without writing request bytes."""
    from mission import provider_http

    entered, release = threading.Event(), threading.Event()
    pool = threading.BoundedSemaphore(1)
    monkeypatch.setattr(provider_http, "_WORKERS", pool)
    original = socket.getaddrinfo
    with provider([]) as (client, posts):

        def resolver(*args: Any, **kwargs: Any) -> object:
            """Mirror getaddrinfo's positional and keyword interface for the worker."""
            entered.set()
            assert release.wait(3)
            return original(*args, **kwargs)

        monkeypatch.setattr(socket, "getaddrinfo", resolver)
        try:
            with pytest.raises(MissionProviderError, match="deadline"):
                infer(client, 0.25)
            assert entered.is_set()
        finally:
            release.set()
        assert pool.acquire(timeout=2)
        pool.release()
        assert posts == []
