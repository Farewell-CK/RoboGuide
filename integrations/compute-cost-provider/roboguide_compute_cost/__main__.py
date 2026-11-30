"""Serve the standalone read-only cost source on the Node's loopback interface."""

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .metrics import BACKENDS, Sampler


def handler(sampler: Sampler) -> type[BaseHTTPRequestHandler]:
    """Bind both read-only routes to one process-wide sampling cache."""

    class CostHandler(BaseHTTPRequestHandler):
        """Expose service health independently of measurement availability."""

        def do_GET(self) -> None:  # noqa: N802
            """Return an exact metrics sample or health; other paths have no authority."""
            if self.path == "/v1/scheduling-cost":
                value = sampler.metrics()
            elif self.path == "/v1/health":
                value = {"health_state": "ONLINE", "detail": "cost provider is responding"}
            else:
                self.send_error(404)
                return
            body = json.dumps(value, allow_nan=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            """Avoid writing a polling access log for every periodic export."""

    return CostHandler


def main() -> None:
    """Start a loopback HTTP listener; reject invalid probe settings before binding."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18135)
    parser.add_argument("--gpu-backend", choices=BACKENDS, default="none")
    parser.add_argument("--gpu-index", type=int)
    parser.add_argument("--load-bucket-millionths", type=int, default=50_000)
    parser.add_argument("--gpu-bucket-mib", type=int, default=512)
    parser.add_argument("--cache-ttl-ms", type=int, default=2000)
    options = parser.parse_args()
    try:
        sampler = Sampler(
            options.gpu_backend,
            index=options.gpu_index,
            load_bucket=options.load_bucket_millionths,
            gpu_bucket_mib=options.gpu_bucket_mib,
            ttl_ms=options.cache_ttl_ms,
        )
    except ValueError as error:
        parser.error(str(error))
    with ThreadingHTTPServer(("127.0.0.1", options.port), handler(sampler)) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
