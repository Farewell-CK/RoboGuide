"""Original MI attribution, actual transport metadata, SQL atomicity and compatibility checks."""

from __future__ import annotations

import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast

import pytest
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from mission.capability_catalog import CanonicalCapabilityCatalog
from mission.grounding_context import GroundingContextSnapshot
from mission.intent import GroundedIntent
from mission.models import JSONObject, MissionPlan
from mission.provenance import (
    MAX_PROVIDER_CALLS,
    current_trace,
    ensure_provider_budget,
    provider_call,
    snapshot,
    trace_deliberation,
)
from mission.request_engine import MissionRequestEngine
from mission.request_record import MissionRequestError, MissionRequestLifecycle
from mission.request_store import MissionRequestStore
from mission.responses import _ResponsesClient
from mission.submission_evidence import canonical_plan_digest
from test_planners import FakeTransport, _local_settings, _response
from test_requests import (
    FakeController,
    FakeInterpreter,
    FakePlanner,
    SequenceClock,
    SequenceIds,
    _assessment,
    _catalog,
    _engine,
    _fixture_contracts,
    _inventory,
)


def _rows(value: JSONObject) -> list[JSONObject]:
    """Return typed page entries from the public durable provenance response."""
    return cast(list[JSONObject], value["snapshots"])


def test_actual_transport_model_is_retained_separately_from_requested_model() -> None:
    """A software Responses payload's returned routing metadata is never inferred from settings."""
    response = _response({"value": True})
    response.update({"model": "observed-route", "id": "independent-response"})
    client = _ResponsesClient(
        _local_settings(), {"OPENAI_API_KEY": "software-test-only"}, FakeTransport([response])
    )
    with trace_deliberation("request", "input"):
        client._request(
            model="requested-alias",
            instructions="rules",
            input_text="input",
            schema_name="result",
            schema={"type": "object"},
        )
        trace = current_trace("request")
        assert trace is not None
        call = json.loads(trace.calls[0])
        assert call["requested_model"] == "requested-alias"
        assert call["observed_model"] == "observed-route"
        assert call["response_id"] == "independent-response"
        assert call["requested_reasoning_effort"] == _local_settings().llm.reasoning_effort
        assert call["response_schema_name"] == "result"
        assert call["response_digest"] == canonical_plan_digest(response)
        assert "Authorization" not in trace.calls[0]
        assert current_trace("another-request") is None
    assert current_trace("request") is None


@pytest.mark.parametrize(
    "case", ("complete", "header-timeout", "body-timeout", "http-error", "invalid-status")
)
def test_provider_http_phases_survive_request_sql_round_trip(tmp_path: Path, case: str) -> None:
    """Prove one wire POST per draft and preserve the received HTTP metadata on failure."""
    posted: list[object] = []
    release = threading.Event()
    reply = _response({"accepted": True})
    reply["id"] = "actual-json-response"

    class Handler(BaseHTTPRequestHandler):
        """Return a normal response or stall at an explicit response boundary."""

        def log_message(self, format: str, *args: object) -> None:
            """Keep the fixture's HTTP logs quiet."""

        def do_POST(self) -> None:  # noqa: N802
            """Count the actual POST and emit only the bytes defined for this scenario."""
            posted.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            if case == "header-timeout":
                release.wait(5)
                return
            raw = json.dumps(reply).encode("utf-8")
            self.send_response({"http-error": 429, "invalid-status": 600}.get(case, 200))
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("X-Request-Id", "observed-http-request")
            self.send_header("Set-Cookie", "not-transport-evidence")
            self.end_headers()
            self.wfile.write(raw[:1] if case == "body-timeout" else raw)
            self.wfile.flush()
            if case == "body-timeout":
                release.wait(5)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        settings = _local_settings()
        settings = replace(
            settings,
            llm=replace(settings.llm, max_http_retries=0),
            provider=replace(settings.provider, base_url=f"http://127.0.0.1:{server.server_port}"),
        )
        client = _ResponsesClient(settings, {"OPENAI_API_KEY": "fixture-credential"})

        class WirePlanner(FakePlanner):
            """Run the actual Responses transport before assembling the deterministic draft."""

            def plan(
                self,
                mission_id: str,
                grounded_intent: GroundedIntent,
                capability_catalog: CanonicalCapabilityCatalog,
                grounding_context: GroundingContextSnapshot,
            ) -> MissionPlan:
                """Probe the HTTP boundary inside the real engine's Planner trace."""
                client._request(
                    model="fixture-standard",
                    instructions="fixture",
                    input_text="simulated private instruction",
                    schema_name="mission_plan_v0",
                    schema={"type": "object"},
                    timeout_seconds=1,
                )
                return super().plan(
                    mission_id, grounded_intent, capability_catalog, grounding_context
                )

        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        try:
            controller = FakeController(_inventory(*_fixture_contracts()))
            engine = _engine(tmp_path, FakeInterpreter([_assessment()]), WirePlanner(), controller)
            record = engine.create("software HTTP timing", submission_mode="draft_only")
            assert record.lifecycle == (
                MissionRequestLifecycle.AWAITING_EXECUTION
                if case == "complete"
                else MissionRequestLifecycle.FAILED
            )
            assert not controller.submissions
        finally:
            release.set()
            server.shutdown()
            worker.join(5)

    assert not worker.is_alive()
    assert len(posted) == 1 and "service_tier" not in cast(JSONObject, posted[0])
    restored = MissionRequestStore(tmp_path / "requests.sqlite3")
    evidence = _rows(restored.provenance(record.request_id, limit=64))
    calls = {
        call["call_id"]: call
        for entry in evidence
        for call in cast(list[JSONObject], entry["provider_calls"])
    }
    (call,) = calls.values()
    assert call["stage"] == "planner"
    timing = cast(JSONObject, call["http_timing"])
    assert isinstance(timing["elapsed_ms"], int) and timing["elapsed_ms"] >= 0
    assert (
        timing["failure_phase"]
        == {
            "complete": None,
            "header-timeout": "awaiting_headers",
            "body-timeout": "reading_body",
            "http-error": "http_status",
            "invalid-status": "http_status",
        }[case]
    )
    if case == "header-timeout":
        assert timing["headers_received_ms"] is None
        assert timing["http_status_code"] is None
        assert timing["upstream_request_id"] is None
    else:
        assert isinstance(timing["headers_received_ms"], int)
        assert timing["upstream_request_id"] == "observed-http-request"
        assert timing["http_status_code"] == {"http-error": 429, "invalid-status": None}.get(
            case, 200
        )
    if case in {"complete", "http-error", "invalid-status"}:
        assert isinstance(timing["body_read_ms"], int)
    else:
        assert timing["body_read_ms"] is None
    assert call["response_id"] == ("actual-json-response" if case == "complete" else None)
    schema = json.loads(
        Path("contracts/mission/provenance-v0.1/snapshot.schema.json").read_text(encoding="utf-8")
    )
    checked = Draft202012Validator(schema)
    checked.validate({key: value for key, value in evidence[-1].items() if key != "sequence"})
    text = json.dumps(call)
    for value in ("fixture-credential", "simulated private instruction", "not-transport-evidence"):
        assert value not in text


def test_missing_model_and_failed_call_stay_explicitly_unavailable() -> None:
    """A configured alias and a transport failure do not manufacture an observed model identity."""
    with trace_deliberation("request", "input"):
        provider_call({"model": "alias"}, {"status": "completed"}, None, 4, 5)
        original = OSError("transport lost")
        provider_call({"model": "alias"}, None, original, 6, 7)
        trace = current_trace("request")
        assert trace is not None
        calls = [json.loads(call) for call in trace.calls]
        assert "requested_reasoning_effort" not in calls[0]
        assert calls[0]["observed_model"] is None
        assert calls[1]["response_digest"] is None
        assert calls[1]["error_type"] == "OSError"
        assert len({call["call_id"] for call in calls}) == 2


def test_service_tier_provenance_records_requested_and_observed_separately() -> None:
    """Preserve the actual service tier, including fallback and unavailable responses."""
    with trace_deliberation("request", "input"):
        provider_call({"service_tier": "ultrafast"}, {"service_tier": "default"}, None, 4, 5)
        provider_call({"service_tier": "ultrafast"}, None, OSError("transport lost"), 6, 7)
        trace = current_trace("request")
        assert trace is not None
        fallback, unavailable = (json.loads(item) for item in trace.calls)
        assert fallback["requested_service_tier"] == "ultrafast"
        assert fallback["observed_service_tier"] == "default"
        assert unavailable["requested_service_tier"] == "ultrafast"
        assert "observed_service_tier" not in unavailable


def test_provider_limit_refuses_before_an_unrecordable_call() -> None:
    """Fence the next side effect before its evidence budget is exhausted."""
    with trace_deliberation("request", "input"):
        for ordinal in range(MAX_PROVIDER_CALLS):
            ensure_provider_budget()
            provider_call({}, {}, None, ordinal, ordinal)
        with pytest.raises(ValueError, match="before dispatch"):
            ensure_provider_budget()
        trace = current_trace("request")
        assert trace is not None and len(trace.calls) == MAX_PROVIDER_CALLS


def test_concurrent_and_nested_traces_do_not_mix_request_evidence() -> None:
    """Keep worker and nested trace evidence scoped to its original Request."""

    def worker(identity: str) -> str:
        """Publish one software producer input in an independently scoped context."""
        with trace_deliberation(identity, identity):
            provider_call({"model": identity}, {}, None, 1, 2)
            with trace_deliberation("nested", "nested"):
                provider_call({"model": "nested"}, {}, None, 2, 3)
            trace = current_trace(identity)
            assert trace is not None and len(trace.calls) == 1
            return cast(str, json.loads(trace.calls[0])["requested_model"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(worker, ("first", "second"))) == ["first", "second"]


def test_provenance_sql_failure_rolls_back_request_and_all_new_evidence(tmp_path: Path) -> None:
    """Roll back Request, provenance and configuration identities together."""
    engine = _engine(
        tmp_path, FakeInterpreter([_assessment()]), FakePlanner(), FakeController(_inventory())
    )
    record = engine.create("software parser contract")
    database = tmp_path / "requests.sqlite3"
    store = MissionRequestStore(database)
    before = store.provenance(record.request_id)
    with sqlite3.connect(database) as connection:
        connection.execute(
            "CREATE TRIGGER fail_request BEFORE UPDATE ON mission_requests "
            "BEGIN SELECT RAISE(ABORT,'injected Request write failure'); END"
        )
    updated = replace(record, updated_at_ms=record.updated_at_ms + 1)
    evidence = snapshot(
        "{}",
        record.request_id,
        "next-input",
        canonical_plan_digest(updated.to_json()),
        None,
        record.draft_revision,
        record.lifecycle.value,
    )
    with pytest.raises(sqlite3.DatabaseError, match="injected"):
        store.save(updated, provenance=evidence)
    assert store.get(record.request_id) == record
    assert store.provenance(record.request_id) == before
    assert store.deliberation_configuration(record.request_id, "next-input") is None


def test_configuration_change_blocks_original_approval_without_model_or_post(
    tmp_path: Path,
) -> None:
    """Restart cannot approve the old draft under a different model or approval-policy identity."""
    catalog = _catalog()
    risk = frozenset({_fixture_contracts()[0]})
    first_controller = FakeController(_inventory())
    store = MissionRequestStore(tmp_path / "requests.sqlite3")
    first = MissionRequestEngine(
        store,
        FakeInterpreter([_assessment()]),
        FakePlanner(),
        first_controller,
        catalog,
        risk,
        SequenceIds(),
        SequenceClock(),
        provider_identity={"model": "first"},
    )
    record = first.create("software parser contract")
    assert record.draft_digest is not None
    controller = FakeController(_inventory())
    interpreter = FakeInterpreter([])
    second = MissionRequestEngine(
        store,
        interpreter,
        FakePlanner(),
        controller,
        catalog,
        risk,
        SequenceIds(),
        SequenceClock(),
        provider_identity={"model": "changed"},
    )
    with pytest.raises(MissionRequestError, match="configuration changed"):
        second.approve(record.request_id, record.draft_revision, record.draft_digest)
    assert interpreter.calls == [] and controller.submissions == []
    assert second.get(record.request_id) == record


def test_bounded_pages_and_original_configuration_survive_restart(tmp_path: Path) -> None:
    """Page immutable original evidence without renewing its receive times."""
    engine = _engine(
        tmp_path, FakeInterpreter([_assessment()]), FakePlanner(), FakeController(_inventory())
    )
    record = engine.create("software parser contract")
    store = MissionRequestStore(tmp_path / "requests.sqlite3")
    complete = _rows(store.provenance(record.request_id, limit=64))
    first = store.provenance(record.request_id, limit=2)
    second = store.provenance(
        record.request_id, limit=64, after_sequence=cast(int, first["next_sequence"])
    )
    assert _rows(first) + _rows(second) == complete
    assert first["has_more"] is True and second["has_more"] is False
    assert complete[-1]["configuration"] == complete[0]["configuration"]
    assert complete[-1]["request_record_digest"] == canonical_plan_digest(record.to_json())
    assert first["availability"] == "recorded"
    with pytest.raises(MissionRequestError, match="bounds"):
        store.provenance(record.request_id, limit=1000)


def test_legacy_request_never_acquires_invented_original_provenance(tmp_path: Path) -> None:
    """New passive metadata on a historical Request remains explicitly partial."""
    engine = _engine(
        tmp_path, FakeInterpreter([_assessment()]), FakePlanner(), FakeController(_inventory())
    )
    record = engine.create("software parser contract")
    store = MissionRequestStore(tmp_path / "legacy.sqlite3")
    store.save(record)
    assert store.provenance(record.request_id)["availability"] == "legacy_unavailable"
    evidence = snapshot(
        "{}",
        record.request_id,
        "input",
        canonical_plan_digest(record.to_json()),
        None,
        record.draft_revision,
        record.lifecycle.value,
    )
    store.save(record, provenance=evidence)
    assert store.provenance(record.request_id)["availability"] == "partial_legacy"
    assert store.deliberation_configuration(record.request_id, "input") is None


def test_live_prompt_change_is_rejected_before_transport(tmp_path: Path) -> None:
    """Prevent a changed Prompt from running under the original startup identity."""
    from mission.provider_errors import MissionProviderError

    prompt = tmp_path / "planner.md"
    prompt.write_text("original declared Prompt")
    settings = _local_settings()
    settings = replace(settings, prompts=replace(settings.prompts, planner_path=prompt))
    transport = FakeTransport([])
    client = _ResponsesClient(settings, {"OPENAI_API_KEY": "software-test-only"}, transport)
    assert client._load_prompt(prompt) == "original declared Prompt"
    prompt.write_text("changed declared Prompt")
    with pytest.raises(MissionProviderError, match="changed since startup"):
        client._load_prompt(prompt)
    assert transport.requests == []


def test_token_usage_is_recorded_and_validated_when_present() -> None:
    """Capture bounded token usage counts cleanly without breaking snapshots lacking usage."""
    from mission.provenance import validate_snapshot

    with trace_deliberation("request-usage", "input"):
        provider_call(
            {"model": "gpt-6.1-sol"},
            {
                "model": "gpt-6.1-sol",
                "id": "resp-usage",
                "status": "completed",
                "usage": {
                    "input_tokens": 1200,
                    "output_tokens": 85,
                    "total_tokens": 1285,
                    "input_tokens_details": {"cached_tokens": 900, "cache_write_tokens": 256},
                    "output_tokens_details": {"reasoning_tokens": 12},
                },
            },
            None,
            10,
            20,
        )
        snap = snapshot("{}", "request-usage", "input", "sha256:" + "a" * 64, None, 1, "Drafted")
        validate_snapshot(snap)
        calls = cast(list[JSONObject], snap["provider_calls"])
        assert calls[0]["token_usage"] == {
            "input_tokens": 1200,
            "output_tokens": 85,
            "total_tokens": 1285,
            "cached_tokens": 900,
            "cache_write_tokens": 256,
            "reasoning_tokens": 12,
        }
        calls[0]["token_usage"] = {"cached_tokens": -1}
        with pytest.raises(ValueError, match="token_usage"):
            validate_snapshot(snap)


def test_cache_prefix_digest_ignores_request_suffix_and_tracks_schema_order() -> None:
    """Record an order-sensitive prefix identity while omitting changing request data."""
    from mission.provenance import validate_snapshot

    def identify(dynamic: str, schema_keys: tuple[str, str]) -> str:
        """Record a real request envelope under a fresh Request trace."""
        payload: JSONObject = {
            "model": "gpt-6.1-sol",
            "text": {
                "format": {
                    "name": "mission_plan_v0",
                    "schema": {key: "value" for key in schema_keys},
                }
            },
            "input": [
                {"role": "developer", "content": [{"type": "input_text", "text": "instructions"}]},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_text",
                            "text": "catalog",
                            "prompt_cache_breakpoint": {"mode": "explicit"},
                        },
                        {"type": "input_text", "text": dynamic},
                    ],
                },
            ],
        }
        with trace_deliberation("request-prefix", "input"):
            provider_call(payload, None, None, 10, 20)
            snap = snapshot(
                "{}", "request-prefix", "input", "sha256:" + "a" * 64, None, 1, "Drafted"
            )
            validate_snapshot(snap)
            call = cast(list[JSONObject], snap["provider_calls"])[0]
            assert call["stage"] == "planner"
            assert dynamic not in json.dumps(call)
            return cast(str, call["cache_prefix_digest"])

    first = identify("dynamic-request-one", ("a", "b"))
    assert first == identify("dynamic-request-two", ("a", "b"))
    assert first != identify("dynamic-request-two", ("b", "a"))
