"""Bounded loopback HTTP workflow server consumed by ``roboguide-node``."""

from __future__ import annotations

import json
import logging
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import unquote, urlsplit

from .adapter import IntegrationError, PiperAdapter
from piper_workbench.safety import SafetyViolationError
from piper_workbench.vision.pipeline import VisionError

LOG = logging.getLogger("roboguide.piper_http")
MAX_REQUEST_BYTES = 1024 * 1024


class PiperHttpServer(ThreadingHTTPServer):
    """Threaded HTTP server hosting one :class:`PiperAdapter` instance."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], adapter: PiperAdapter) -> None:
        self.adapter = adapter
        super().__init__(address, PiperHttpHandler)


class PiperHttpHandler(BaseHTTPRequestHandler):
    """Serves health, state, per-capability readiness, and execution workflows."""

    server: PiperHttpServer

    def do_GET(self) -> None:
        """Handle read-only health, state, readiness, poses, progress, and safe-state routes."""
        path = urlsplit(self.path).path
        if path == "/v1/health":
            self._respond(HTTPStatus.OK, self.server.adapter.health())
            return
        if path == "/v1/state":
            self._respond(HTTPStatus.OK, self.server.adapter.state())
            return
        if path == "/v1/poses":
            self._respond(HTTPStatus.OK, self.server.adapter.poses.as_dict())
            return
        if path == "/v1/vision/status":
            self._respond(HTTPStatus.OK, self.server.adapter.vision_status())
            return
        if path == "/v1/executions/progress":
            self._respond(HTTPStatus.OK, self.server.adapter.progress())
            return
        if path == "/v1/executions/safe-state":
            self._respond(HTTPStatus.OK, self.server.adapter.safe_state_observations())
            return
        if path.startswith("/v1/capabilities/"):
            operation = unquote(path.removeprefix("/v1/capabilities/"))
            if not operation or "/" in operation:
                self._respond(HTTPStatus.NOT_FOUND, {"error": "invalid capability path"})
                return
            self._respond(HTTPStatus.OK, self.server.adapter.readiness(operation))
            return
        self._respond(HTTPStatus.NOT_FOUND, {"error": f"route not found: {path}"})

    def do_POST(self) -> None:
        """Handle bounded JSON execution, status, cancel, reload, and safe-disable routes."""
        path = urlsplit(self.path).path
        try:
            body = self._read_json()
            if path == "/v1/executions":
                response = self.server.adapter.accept(body)
                self._respond(HTTPStatus.OK, response)
                if not response.get("rejected"):
                    self.server.adapter.dispatch(str(response["execution_id"]))
                return
            if path == "/v1/executions/status":
                response = self.server.adapter.status(body)
                self._respond(HTTPStatus.OK, response)
                return
            if path == "/v1/executions/cancel":
                response = self.server.adapter.cancel(body)
                self._respond(HTTPStatus.OK, response)
                return
            if path == "/v1/poses/reload":
                response = self.server.adapter.reload_poses()
                self._respond(HTTPStatus.OK, response)
                return
            if path == "/v1/vision/detect":
                response = self.server.adapter.dry_run_detect(body)
                self._respond(HTTPStatus.OK, response)
                return
            if path == "/v1/ik/solve":
                response = self.server.adapter.dry_run_ik(body)
                self._respond(HTTPStatus.OK, response)
                return
            if path == "/v1/safe-disable":
                if not isinstance(body, dict):
                    raise IntegrationError("safe-disable body must be a JSON object")
                if body.get("confirm_safe_disable") is not True:
                    raise SafetyViolationError(
                        "DISABLE_CONFIRMATION_REQUIRED",
                        "safe-disable requires explicit `confirm_safe_disable: true`",
                    )
                response = self.server.adapter.safe_park_and_disable(
                    park_first=bool(body.get("park_first", True)),
                    speed_percent=body.get("speed_percent"),
                )
                self._respond(HTTPStatus.OK, response)
                return
            self._respond(HTTPStatus.NOT_FOUND, {"error": f"route not found: {path}"})
        except SafetyViolationError as error:
            self._respond(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                {"error": error.message, "code": error.code},
            )
        except VisionError as error:
            self._respond(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                {"error": str(error), "code": "VISION_ERROR"},
            )
        except IntegrationError as error:
            self._respond(HTTPStatus.CONFLICT, {"error": str(error)})
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            self._respond(HTTPStatus.BAD_REQUEST, {"error": f"invalid JSON: {error}"})

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        """Route HTTP access logs through Python logging."""
        LOG.info("%s - %s", self.address_string(), format % args)

    def _read_json(self) -> object:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            raise IntegrationError("Content-Length header is required")
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise IntegrationError("Content-Length must be an integer") from exc
        if length < 0 or length > MAX_REQUEST_BYTES:
            raise IntegrationError("request body exceeds local size limit")
        if length == 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def _respond(self, status: HTTPStatus, body: dict[str, object]) -> None:
        payload = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        self.send_response(int(status))
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(payload)
        self.wfile.flush()
