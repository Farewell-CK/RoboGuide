"""Bounded Responses-provider HTTP transport and transient transport fault classification."""

from __future__ import annotations

import errno
import json
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from concurrent.futures import Future
from contextlib import suppress
from dataclasses import dataclass, replace
from http.client import HTTPConnection, HTTPException, HTTPResponse, HTTPSConnection, IncompleteRead
from typing import Any, cast

from mission.contract_values import JSONObject
from mission.provenance import (
    ProviderHttpTiming,
    TransportFailurePhase,
    record_provider_http,
    upstream_request_id,
)
from mission.provider_errors import MissionProviderError

# A stuck system resolver or response header cannot accumulate unlimited abandoned workers.
_WORKERS = threading.BoundedSemaphore(32)
_TRANSIENT_HTTP = frozenset({429, 502, 503, 504})


def transient_provider_error(error: MissionProviderError) -> bool:
    """Retry only the designated HTTP statuses or identifiable transient connection faults."""
    if error.status_code is not None:
        return error.status_code in _TRANSIENT_HTTP
    cause: object = error.__cause__
    if not error.transport_failure:
        return False
    if isinstance(cause, urllib.error.URLError):
        cause = cause.reason
    if isinstance(cause, ssl.SSLError):
        return False
    if isinstance(cause, socket.gaierror):
        return cause.errno == socket.EAI_AGAIN
    return isinstance(cause, (ConnectionError, TimeoutError, IncompleteRead)) or (
        isinstance(cause, OSError)
        and cause.errno in {errno.ETIMEDOUT, errno.ENETUNREACH, errno.EHOSTUNREACH}
    )


@dataclass(frozen=True, slots=True)
class _Progress:
    """An atomic snapshot of the observed wire phase, including partially read responses."""

    headers_at: int | None = None
    body_at: int | None = None
    status: int | None = None
    request_id: str | None = None
    phase: TransportFailurePhase | None = "awaiting_headers"

    def timing(self, started: int) -> ProviderHttpTiming:
        """Freeze only metadata actually observed when the caller obtained its disposition."""
        return ProviderHttpTiming(
            elapsed_ms=(time.monotonic_ns() - started) // 1_000_000,
            headers_received_ms=None
            if self.headers_at is None
            else (self.headers_at - started) // 1_000_000,
            body_read_ms=None
            if self.body_at is None or self.headers_at is None
            else (self.body_at - self.headers_at) // 1_000_000,
            http_status_code=self.status
            if self.status is not None and 100 <= self.status <= 599
            else None,
            upstream_request_id=self.request_id,
            failure_phase=self.phase,
        )


class _WireDeadline:
    """Interrupt connected sockets at expiry and fence sends after slow DNS or TLS setup."""

    def __init__(self, seconds: float) -> None:
        """Start a single wait bound for this attempt."""
        self.end = time.monotonic() + seconds
        self.lock = threading.Lock()
        self.active: socket.socket | None = None
        self.closed = False

    def remaining(self) -> float:
        """Return the remaining I/O budget or stop at its exclusive deadline."""
        left = self.end - time.monotonic()
        if left <= 0:
            raise TimeoutError("provider HTTP deadline expired")
        return left

    def sending(self, stream: socket.socket) -> None:
        """Check the deadline on the connected socket before sending headers or body."""
        with self.lock:
            if self.closed:
                raise TimeoutError("provider HTTP deadline expired")
            stream.settimeout(self.remaining())
            self.active = stream

    def finish(self) -> None:
        """Wake a pending read and prevent a late resolver from starting the POST."""
        with self.lock:
            self.closed = True
            if self.active is not None:
                with suppress(OSError):
                    self.active.shutdown(socket.SHUT_RDWR)
                self.active = None


def _open(request: urllib.request.Request, budget: _WireDeadline) -> HTTPResponse:
    """Apply the deadline after connect while retaining urllib's TLS and proxy handlers."""

    class BoundedConnection(HTTPConnection):
        """Fence each socket write, including writes after a delayed connection setup."""

        def send(self, data: Any) -> None:
            """Attach the socket to the caller's deadline guard before writing bytes."""
            budget.remaining()
            if self.sock is None:
                self.connect()
            assert self.sock is not None
            budget.sending(self.sock)
            super().send(data)

    class BoundedTLS(BoundedConnection, HTTPSConnection):
        """Use the verified standard HTTPS connection with the same write fence."""

    class PlainHandler(urllib.request.HTTPHandler):
        """Build an HTTP connection after normal proxy selection."""

        def http_open(self, req: urllib.request.Request) -> HTTPResponse:
            """Open one HTTP connection under the original budget."""
            return self.do_open(BoundedConnection, req)

    class TLSHandler(urllib.request.HTTPSHandler):
        """Use the standard SSL context and hostname checks."""

        def https_open(self, req: urllib.request.Request) -> HTTPResponse:
            """Open one HTTPS connection under the original budget."""
            return self.do_open(BoundedTLS, req)

    opener = urllib.request.build_opener(PlainHandler(), TLSHandler())
    return cast(HTTPResponse, opener.open(request, timeout=budget.remaining()))


class UrllibJsonTransport:
    """Send provider JSON with standard TLS/proxy handling and a total wait bound."""

    def post_json(
        self, url: str, headers: Mapping[str, str], payload: JSONObject, timeout_seconds: float
    ) -> JSONObject:
        """Bound total caller wait and retain timing for partial responses."""
        started = time.monotonic_ns()
        budget = _WireDeadline(timeout_seconds)
        progress = _Progress()
        result: Future[JSONObject] = Future()

        def receive() -> JSONObject:
            """Issue a single POST and read a bounded response without scheduling any retries."""
            nonlocal progress
            request = urllib.request.Request(
                url,
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers=dict(headers),
                method="POST",
            )
            response: HTTPResponse | urllib.error.HTTPError
            try:
                response = _open(request, budget)
            except urllib.error.HTTPError as error:
                response = error
            with response:
                status = response.status
                progress = _Progress(
                    time.monotonic_ns(),
                    status=status,
                    request_id=(
                        upstream_request_id(response.headers.get_all("x-request-id", []))
                        if response.headers is not None
                        else None
                    ),
                    phase="reading_body",
                )
                failed = isinstance(response, urllib.error.HTTPError)
                limit = 4096 if failed else 2 * 1024 * 1024
                raw = bytearray()
                until = limit if failed else limit + 1
                while len(raw) < until:
                    budget.remaining()
                    chunk = response.read1(min(65536, until - len(raw)))
                    if not chunk:
                        # read1 reports EOF even when a fixed-length response still owes bytes.
                        if isinstance(response, HTTPResponse) and response.length:
                            raise IncompleteRead(bytes(raw), response.length)
                        break
                    raw.extend(chunk)
                progress = replace(
                    progress,
                    body_at=time.monotonic_ns(),
                    phase="http_status" if failed else "decoding_response",
                )
            if failed:
                detail = raw.decode("utf-8", errors="replace")[:1000]
                raise MissionProviderError(
                    f"provider returned HTTP {status}: {detail}", status_code=status
                )
            if len(raw) > limit:
                raise MissionProviderError("provider response exceeds its byte limit")
            decoded: object = json.loads(raw.decode("utf-8"))
            if not isinstance(decoded, dict) or not all(isinstance(key, str) for key in decoded):
                raise MissionProviderError("provider response must be a JSON object")
            progress = replace(progress, phase=None)
            return cast(JSONObject, decoded)

        def run() -> None:
            """Release the worker slot after actual I/O ends."""
            try:
                result.set_result(receive())
            except BaseException as error:
                result.set_exception(error)
            finally:
                _WORKERS.release()

        try:
            if not _WORKERS.acquire(timeout=budget.remaining()):
                raise TimeoutError("provider HTTP worker unavailable before deadline")
            try:
                threading.Thread(target=run, daemon=True, name="mission-provider-http").start()
            except BaseException:
                _WORKERS.release()
                raise
            answer = result.result(timeout=budget.remaining())
            budget.remaining()
            return answer
        except (OSError, HTTPException) as error:
            # Preserve a permanent HTTP status even if reading its diagnostic body failed.
            known_failure = (
                progress.status if progress.status is not None and progress.status >= 400 else None
            )
            raise MissionProviderError(
                f"provider request failed: {str(error) or 'HTTP deadline expired'}",
                status_code=known_failure,
                transport_failure=True,
            ) from error
        finally:
            timing = progress.timing(started)
            budget.finish()
            record_provider_http(timing)
