"""Run records: the environment is checked before anything is replayed or
submitted, saved events are never deleted, and old runs stay viewable.
Uses temporary databases only; every request is faked."""

import asyncio
import json
import sqlite3
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

if "anthropic" not in sys.modules:
    anthropic_stub = types.ModuleType("anthropic")

    class AsyncAnthropic:
        def __init__(self, *args, **kwargs):
            pass

    anthropic_stub.AsyncAnthropic = AsyncAnthropic
    sys.modules["anthropic"] = anthropic_stub

import agent  # noqa: E402
import main  # noqa: E402
from auth import Claims, TradingIdentity  # noqa: E402
from environments import Environment  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

SID = "Demo-12345678-USA_001"
USERS = {"usa": ("USA_001", "USA-1"), "nuam": ("NUAM_001", "NUAM-TEST-1")}
CODE = """
class Config(LumitecStrategyConfig):
    size: int = 1
class ConfigParams:
    max_loss: float = 1000.0
class Demo(LumitecBaseStrategy):
    pass
"""


@pytest.fixture(autouse=True)
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "RUNS_DIR", tmp_path)
    for name, value in {
        "ORCHESTRATOR_URL": "https://usa.invalid/api", "SSE_GATEWAY_URL": "wss://events-usa.invalid/",
        "NUAM_ORCHESTRATOR_URL": "https://nuam.invalid/api", "NUAM_SSE_GATEWAY_URL": "http://events-nuam.invalid/",
    }.items():
        monkeypatch.setenv(name, value)
    claims = Claims(sub="s", email="a@x.com", org_id=None)

    async def resolve(request):
        return claims

    async def resolve_with_token(request):
        return claims, "TOKEN"

    def identity(_claims, environment_id):
        account, supervisor = USERS[environment_id]
        return TradingIdentity(account, "MEMO-DESK", [supervisor])

    monkeypatch.setattr(main, "resolve_claims", resolve)
    monkeypatch.setattr(main, "resolve_claims_and_token_allow_query", resolve_with_token)
    monkeypatch.setattr(main, "resolve_trading_identity", identity)


def _run(coro):
    return asyncio.run(coro)


def _save(environment="usa", supervisor="USA-1", code=CODE, **kwargs):
    _run(main._init_strategy_db(SID, code, environment, supervisor, **kwargs))


def _sql(query, *args):
    db = sqlite3.connect(main._db_path(SID))
    try:
        rows = db.execute(query, args).fetchall()
        db.commit()
        return rows
    finally:
        db.close()


def _meta():
    return dict(_sql("SELECT key, value FROM meta"))


def _add_event(event_type="order.fill", **raw):
    _sql("INSERT INTO events (ts, event_type, raw) VALUES (1, ?, ?)",
         event_type, json.dumps({"type": event_type, **raw}))


def _old_run():
    """A run saved before environments were recorded."""
    db = sqlite3.connect(main._db_path(SID))
    db.execute("CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL,"
               " event_type TEXT NOT NULL, raw TEXT NOT NULL)")
    db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    db.execute("INSERT INTO meta VALUES ('code', 'x'), ('stored_at', '2026-12-01')")
    db.commit()
    db.close()
    _add_event("strategy.stopped", termination_type="COMPLETED")


def _fake_streams(monkeypatch, *events):
    opened = []

    async def websocket(url, token):
        opened.append(("ws", url, token))
        for event in events:
            yield dict(event)

    async def gateway(url):
        opened.append(("http", url))
        for event in events:
            yield dict(event)

    monkeypatch.setattr(main, "_iter_websocket_events", websocket)
    monkeypatch.setattr(main, "_iter_gateway_events", gateway)
    return opened


def _events(environment="usa"):
    params = {"environment": environment} if environment is not None else {}
    return TestClient(main.app).get(f"/strategies/{SID}/events", params=params)


# ── Event stream ─────────────────────────────────────────────────────────

def test_stream_uses_the_named_environment_and_transport(monkeypatch):
    end = {"type": "strategy.completed", "strategy_id": SID}
    opened = _fake_streams(monkeypatch, end)
    assert "strategy.completed" in _events("usa").text
    main._db_path(SID).unlink()
    assert "strategy.completed" in _events("nuam").text
    assert opened == [("ws", "wss://events-usa.invalid/", "TOKEN"), ("http", "http://events-nuam.invalid/")]


def test_stream_rejects_bad_requests_without_creating_a_run(monkeypatch):
    opened = _fake_streams(monkeypatch)
    assert _events(None).status_code == 422
    assert _events("spain").status_code == 422

    def not_set_up(_claims, environment_id):
        raise HTTPException(status_code=403, detail="no")

    monkeypatch.setattr(main, "resolve_trading_identity", not_set_up)
    assert _events("usa").status_code == 403
    assert opened == [] and not main._db_path(SID).exists()


def test_stream_first_then_record_keeps_early_events(monkeypatch):
    _fake_streams(monkeypatch, {"type": "order.initialized", "strategy_id": SID})
    assert _events("usa").status_code == 200
    assert _meta() == {"environment": "usa"}
    _save()
    assert _sql("SELECT id, event_type FROM events") == [(1, "order.initialized")]
    meta = _meta()
    assert (meta["environment"], meta["supervisor_id"], meta["code"]) == ("usa", "USA-1", CODE)


def test_stream_first_then_record_for_another_environment_is_refused(monkeypatch):
    _fake_streams(monkeypatch, {"type": "order.initialized", "strategy_id": SID})
    _events("usa")
    with pytest.raises(main.RunRecordError):
        _save("nuam", "NUAM-TEST-1")
    assert _meta() == {"environment": "usa"}
    assert len(_sql("SELECT id FROM events")) == 1


def test_record_first_then_matching_stream_replays(monkeypatch):
    _save()
    _add_event("order.fill", marker="SAVED")
    _fake_streams(monkeypatch)
    assert "SAVED" in _events("usa").text


@pytest.mark.parametrize("finished", [True, False])
def test_mismatched_stream_is_refused_before_any_replay(monkeypatch, finished):
    _save()
    _add_event("order.fill", marker="SAVED", **({"termination_type": "COMPLETED"} if finished else {}))
    before = main._db_path(SID).read_bytes()
    opened = _fake_streams(monkeypatch)
    r = _events("nuam")
    assert r.status_code == 409 and "SAVED" not in r.text
    assert opened == [] and main._db_path(SID).read_bytes() == before


def test_simultaneous_claims_have_one_winner():
    async def go():
        return await asyncio.gather(
            *[main._claim_run(SID, env) for env in ("usa", "nuam") * 5], return_exceptions=True)

    results = _run(go())
    winner = _meta()["environment"]
    for environment, result in zip(("usa", "nuam") * 5, results):
        assert (result is None) if environment == winner else isinstance(result, main.RunRecordError)


# ── Record ───────────────────────────────────────────────────────────────

def test_retry_updates_the_code_and_keeps_everything_else():
    _save()
    stored_at = _meta()["stored_at"]
    _add_event()
    _save(code="fixed by AI", is_retry=True)
    meta = _meta()
    assert (meta["code"], meta["stored_at"]) == ("fixed by AI", stored_at)
    assert len(_sql("SELECT id FROM events")) == 1


@pytest.mark.parametrize("change", [
    {"environment": "nuam"}, {"supervisor": "SPAIN-1"}, {"is_retry": False}])
def test_saved_record_is_never_replaced(change):
    _save()
    before = _meta()
    with pytest.raises(main.RunRecordError):
        _save(**{"code": "other", "is_retry": True, **change})
    assert _meta() == before


# ── Submitting ───────────────────────────────────────────────────────────

@pytest.fixture
def upstream(monkeypatch):
    """The real workflow and submit phase, with a fake orchestrator. Records
    the saved run as it was when each request was sent."""
    sent = []
    responses = [(200, {"status": "success"})]

    async def objective(code, auth_header=""):
        return "SIGNAL_DRIVEN"

    async def fix(*args, **kwargs):
        return CODE + "# fixed by AI\n"

    class Response:
        def __init__(self, status, body):
            self.status_code, self._body, self.text = status, body, json.dumps(body)

        def json(self):
            return self._body

    class Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None, headers=None, timeout=None):
            db = sqlite3.connect(main._db_path(json["strategy_id"]))
            sent.append({"url": url, "body": json, "saved": dict(db.execute("SELECT key, value FROM meta"))})
            db.close()
            return Response(*responses[min(len(sent) - 1, len(responses) - 1)])

    monkeypatch.setattr(agent, "_preview_objective", objective)
    monkeypatch.setattr(agent, "_complete", fix)
    monkeypatch.setattr(agent.httpx, "AsyncClient", Client)
    return types.SimpleNamespace(sent=sent, responses=responses)


def _submit(environment="usa"):
    body = {
        "code": CODE, "environment": environment, "supervisor_id": USERS[environment][1],
        "legs": [{"leg_id": "A", "symbol": "ABC", "quantity": 1, "side": "BUY", "tif": "DAY"}],
        "start_time": "2026-12-01T14:30:00Z", "end_time": "2026-12-01T21:00:00Z",
        "strategy_params": {"max_loss": 500},
        "max_loss_confirmation": {"amount": 500, "currency": "CLP", "symbols": ["ABC"]},
    }
    return TestClient(main.app).post("/resubmit-strategy", json=body).text


@pytest.mark.parametrize("environment", ["usa", "nuam"])
def test_run_is_saved_before_the_order_is_sent(upstream, environment):
    assert "strategy_submitted" in _submit(environment)
    account, supervisor = USERS[environment]
    (call,) = upstream.sent
    assert call["url"] == f"https://{environment}.invalid/api/v1/supervisors/{supervisor}/strategies/submit"
    assert (call["body"]["account_id"], call["body"]["supervisor_id"]) == (account, supervisor)
    assert "environment" not in call["body"]
    assert (call["saved"]["environment"], call["saved"]["supervisor_id"]) == (environment, supervisor)
    assert call["saved"]["code"] == call["body"]["code"]


def test_ai_fixed_code_is_saved_before_the_retry(upstream):
    errors = [{"code": "c", "message": "bad", "phase": "structure"}]
    upstream.responses[:] = [(422, {"detail": {"errors": errors}}), (200, {"status": "success"})]
    assert "strategy_submitted" in _submit()
    first, second = upstream.sent
    assert "fixed by AI" not in first["saved"]["code"]
    assert "fixed by AI" in second["body"]["code"]
    assert second["saved"]["code"] == second["body"]["code"]


@pytest.mark.parametrize("error", [main.RunRecordError("wrong environment"), OSError("disk full")])
def test_nothing_is_sent_if_the_run_cannot_be_saved(upstream, monkeypatch, error):
    async def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(main, "_init_strategy_db", fail)
    text = _submit()
    assert upstream.sent == []
    assert "not sent" in text and str(error) in text
    assert "submit_strategy" not in text and "strategy_submitted" not in text
    assert text.count("stream_end") == 1


def test_retry_is_not_sent_if_its_code_cannot_be_saved(upstream, monkeypatch):
    errors = [{"code": "c", "message": "bad", "phase": "structure"}]
    upstream.responses[:] = [(422, {"detail": {"errors": errors}}), (200, {"status": "success"})]
    real = main._init_strategy_db

    async def fail_on_retry(*args, is_retry=False, **kwargs):
        if is_retry:
            raise OSError("disk full")
        await real(*args, is_retry=is_retry, **kwargs)

    monkeypatch.setattr(main, "_init_strategy_db", fail_on_retry)
    assert "not sent" in _submit()
    assert len(upstream.sent) == 1


def test_closing_the_workflow_before_a_submit_sends_nothing(upstream):
    async def go():
        workflow = agent.run_resubmit_workflow(
            code=CODE, legs=[{"leg_id": "A", "symbol": "ABC"}], strategy_params={},
            account_id="A", trader_id="T", supervisor_id="S", auth_header="",
            environment=Environment("usa", "USA", "https://usa.invalid", "ws://x"))
        async for event in workflow:
            if event["type"] == "tool_call":
                break
        await workflow.aclose()  # must not raise

    _run(go())
    assert upstream.sent == []


# ── Control routes check the saved run ───────────────────────────────────

def _stop(environment="usa", supervisor="USA-1"):
    return TestClient(main.app).post(
        f"/strategies/{SID}/stop", params={"environment": environment, "supervisor_id": supervisor})


def test_stop_checks_the_saved_environment_and_supervisor(monkeypatch):
    def no_request(*a, **k):
        raise AssertionError("must not send")

    monkeypatch.setattr(main.httpx, "AsyncClient", no_request)
    _save()
    r = _stop("nuam", "NUAM-TEST-1")
    assert r.status_code == 409 and "'usa'" in r.json()["detail"]
    monkeypatch.setattr(main, "resolve_trading_identity",
                        lambda c, e: TradingIdentity("USA_001", "T", ["USA-1", "SPAIN-1"]))
    r = _stop("usa", "SPAIN-1")
    assert r.status_code == 409 and "'USA-1'" in r.json()["detail"]


# ── Past runs ────────────────────────────────────────────────────────────

def _get(path):
    r = TestClient(main.app).get(path)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize("environment,supervisor", [("usa", "USA-1"), ("nuam", "NUAM-TEST-1")])
def test_past_runs_show_their_saved_environment(environment, supervisor):
    _save(environment, supervisor)
    expected = (environment, supervisor)
    (listed,) = _get("/run-databases")["databases"]
    facts = _get(f"/strategies/{SID}/run-facts")
    assert (listed["environment"], listed["supervisor_id"]) == expected
    assert (facts["environment"], facts["supervisor_id"]) == expected
    summary = main._format_orientation_summary(_run(main._build_run_context(SID)))
    assert f"- Environment: {environment}; supervisor: {supervisor}" in summary


def test_past_nuam_run_can_be_viewed_while_nuam_is_unavailable(monkeypatch):
    _save("nuam", "NUAM-TEST-1")
    monkeypatch.delenv("NUAM_ORCHESTRATOR_URL")
    assert _get(f"/strategies/{SID}/run-facts")["environment"] == "nuam"


def test_old_runs_can_be_viewed_but_not_claimed_or_controlled(monkeypatch):
    _old_run()
    before = main._db_path(SID).read_bytes()
    opened = _fake_streams(monkeypatch)

    # The ID ends in USA_001, but the environment must not be guessed from it.
    (listed,) = _get("/run-databases")["databases"]
    assert (listed["environment"], listed["supervisor_id"], listed["event_count"]) == (None, None, 1)
    assert _get(f"/strategies/{SID}/run-facts")["environment"] is None
    summary = main._format_orientation_summary(_run(main._build_run_context(SID)))
    assert "- Environment: not recorded" in summary

    assert _events("usa").status_code == 409
    assert _stop().status_code == 409
    with pytest.raises(main.RunRecordError):
        _save()
    assert opened == []
    assert main._db_path(SID).read_bytes() == before
