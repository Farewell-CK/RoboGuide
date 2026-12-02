"""Run the original M1 loopback telemetry source and host inspection operation."""

import json
import os
import shutil
import ssl
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import check_data_governance_runtime as runtime

LOAD = set(range(4, 20)) | set(range(24, 40))
CONTROL = set(range(4))


class Fixture(runtime.RuntimeHarness):
    """Reuse owned process launch, readiness, leaf issuance, freshness and cleanup."""

    def __init__(self, args, work, result):
        """Prepare the private PKI, clients and Controller environment."""
        self.args = SimpleNamespace(
            duration_seconds=120, address_space_mib=2048, api_timeout_seconds=2
        )
        self.output = work
        self.result = result
        self.processes = []
        self.controller = self.fixture = self.fixture_thread = None
        self.boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        self.ids = [f"software-{i:03d}" for i in range(getattr(args, "nodes", 2))]
        self.root = args.source.resolve()
        self.mode = args.policy
        self.source_rows = {node: [] for node in self.ids}
        self.dispatches = []
        self.peak = 0
        self.min_free = shutil.disk_usage(work).free
        self._guard()
        self.controller_binary = args.build.resolve() / "integration-server"
        self.node_binary = args.build.resolve() / "roboguide-node"
        self.certificates = work / "pki"
        cert = self.certificates
        digests = runtime.pki(cert)
        nodes = {node: self._leaf(node) for node in self.ids}
        self.admin = ssl.create_default_context(cafile=str(cert / "ca.crt"))
        self.admin.load_cert_chain(cert / "admin.crt", cert / "admin.key")
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=self.admin)
        )
        self.grpc, self.http, self.artifact = self._ports()
        self.origin = f"https://127.0.0.1:{self.http}"
        self.env = {
            "PATH": os.environ["PATH"],
            "TMPDIR": os.environ["TMPDIR"],
            "SQLITE_TMPDIR": os.environ["TMPDIR"],
            "NO_PROXY": "localhost,127.0.0.1",
        }
        roles = work / "operator-roles.json"
        runtime.write_json(
            roles, {"sha256:" + digests["admin"]: {"role": "recovery-admin", "tenant_ids": ["*"]}}
        )
        self.controller_env = {
            **self.env,
            "TOKIO_WORKER_THREADS": "4",
            "ROBOGUIDE_CONTROLLER_STORAGE_SCHEMA": "3",
            "ROBOGUIDE_NODE_HEARTBEAT_INTERVAL_MS": "1000",
            "ROBOGUIDE_NODE_LEASE_DURATION_MS": "5000",
            "ROBOGUIDE_NODE_MTLS_NODE_CERT_DIGESTS": json.dumps(nodes),
            "ROBOGUIDE_OPERATOR_MTLS_ROLE_MAP": str(roles),
        }
        for prefix in ["ROBOGUIDE_NODE_MTLS_", "ROBOGUIDE_OPERATOR_MTLS_"]:
            for key, name in [
                ("SERVER_CERT", "server.crt"),
                ("SERVER_KEY", "server.key"),
                ("CLIENT_CA", "ca.crt"),
            ]:
                self.controller_env[prefix + key] = str(cert / name)
        adr = self.root / "docs/decisions/0258-periodic-node-telemetry-persistence.md"
        policy = result / "telemetry-persistence.json"
        policy.write_text(adr.read_text().split("```json\n")[1].split("```")[0])
        if self.mode == "slimmed":
            self.controller_env["ROBOGUIDE_TELEMETRY_PERSISTENCE_POLICY"] = str(policy.resolve())

    def start_fixture(self):
        """Start distinct observation and attempt-tagged execution endpoints."""
        owner = self

        class Source(BaseHTTPRequestHandler):
            def log_message(self, *args):
                """Keep routine fixture request traffic out of process logs."""

            def respond(self, execute):
                """Serve one observation or record the original dispatch identity."""
                kind, node = self.path.strip("/").split("/")
                if node not in owner.ids or kind not in (
                    {"execute"} if execute else {"status", "sample"}
                ):
                    self.send_error(404)
                    return
                value = dict(
                    node_id=node,
                    health_state="ONLINE",
                    readiness_state="READY",
                    execution_state="SUCCEEDED",
                    detail="software calibration",
                )
                if execute:
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    owner.dispatches.append(dict(node=node, body=body, mono_ns=time.monotonic_ns()))
                if kind == "sample":
                    rows = owner.source_rows[node]
                    stamp = time.time_ns()
                    revision = owner.revision(node, len(rows))
                    rows.append(dict(ordinal=len(rows) + 1, stamp=stamp, revision=revision))
                    value.update(observed_at_ns=stamp, revision=revision, padding="r" * 4096)
                raw = json.dumps(value).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                """Read status or sample without an execution effect."""
                self.respond(False)

            def do_POST(self):
                """Timestamp delivery at the execution endpoint."""
                self.respond(True)

        class SourceServer(ThreadingHTTPServer):
            request_queue_size = 256

        self.fixture = SourceServer(("127.0.0.1", 0), Source)
        self.fixture_thread = threading.Thread(target=self.fixture.serve_forever)
        self.fixture_thread.start()

    def nodes(self):
        """Start authenticated Nodes with independent state and compute slots."""
        package = self.root / "integrations/robonix-task/deploy"
        fragment = (package / "host-node.fragment.toml").read_text()
        for node in self.ids:
            conf = fragment.replace("NODE_ID", node).replace("18112", str(self.fixture.server_port))
            conf = conf.replace("/v1/host/status", "/status/" + node)
            a, b = conf.split("[state_exports.step.operation]")
            conf = a + "[state_exports.step.operation]" + b.replace("/status/", "/sample/", 1)
            a, b = conf.split("[operations.workflow.execute.operation]")
            execute, rest = b.split("[[operations.workflow.status]]")
            execute = execute.replace('"GET"', '"POST"').replace("/status/", "/execute/")
            conf = (
                a
                + "[operations.workflow.execute.operation]"
                + execute
                + """
[operations.workflow.execute.request]
base = {}
[[operations.workflow.execute.request.bindings]]
target = "/attempt_id"
value = { kind = "pointer", pointer = "/attempt_id" }
[[operations.workflow.status]]
"""
                + rest
            )
            path = self.output / (node + ".toml")
            path.write_text(
                'schema="roboguide.node-config/v0.14"\n'
                f'node_id="{node}"\nserver_endpoint="https://127.0.0.1:{self.grpc}"\n'
                f'state_directory="{self.output / node}"\nreconnect_delay_ms=100\n' + conf
            )
            env = {
                **self.env,
                "TOKIO_WORKER_THREADS": "1",
                "ROBOGUIDE_NODE_MTLS_DOMAIN": "localhost",
            }
            for key, name in [
                ("CLIENT_CERT", node + ".crt"),
                ("CLIENT_KEY", node + ".key"),
                ("SERVER_CA", "ca.crt"),
            ]:
                env["ROBOGUIDE_NODE_MTLS_" + key] = str(self.certificates / name)
            self._launch(self.node_binary, [str(path)], node, env)

    def submit(self, mission_id=None):
        """Submit one single-role host inspection and timestamp its admission."""
        plan = json.loads(
            (self.root / "integrations/robonix-task/deploy/host-mission-plan.json").read_text()
        )
        mid = mission_id or "m1-calibration-" + self.mode
        plan["mission"].update(id=mid, objective="Inspect one software host")
        plan["mission"]["actors"] = plan["mission"]["actors"][:1]
        plan["contexts"][0]["roles"] = plan["contexts"][0]["roles"][:1]
        task = plan["tasks"][0]
        task["roles"] = task["roles"][:1]
        task["satisfaction"]["expected_effect"] = "The selected host returned its inspection."
        req = urllib.request.Request(
            self.origin + "/v1/missions",
            data=json.dumps(plan).encode(),
            headers={"Content-Type": "application/json"},
        )
        begin = time.monotonic_ns()
        with self.opener.open(req, timeout=5) as response:
            admission = json.load(response)
        return dict(id=mid, begin_ns=begin, end_ns=time.monotonic_ns(), admission=admission)
