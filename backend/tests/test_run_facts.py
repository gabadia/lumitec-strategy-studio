"""Facts and warnings are rule-based: no model calls, and the same events
always give the same result. Covers what the AI answers got wrong on 2026-12-01."""

import asyncio
import json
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

import main  # noqa: E402
from auth import Claims  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from run_facts import build_run_facts  # noqa: E402
from run_metrics import code_default, compute_run_metrics, format_number  # noqa: E402

T0 = 1_796_138_622_000_000_000
SID = "Test-12345678-USA_001"
TERMINAL = {"strategy.stopped", "strategy.failed", "strategy.completed"}
CODE = """
class Config(Base):
    max_order_rate_per_second: float = 2.0
class ConfigParams:
    max_order_rate_per_second: float = 2.0
"""


def _ev(event_type, at_ms=0, **raw):
    return event_type, {"ts_event": T0 + at_ms * 1_000_000, **raw}


def _order(kind, oid, at_ms=0, **fields):
    return _ev(f"order.{kind}", at_ms, symbol="AAPL", order={"client_order_id": oid, **fields})


def _new(oid, at_ms=0, qty=100.0, side=1.0):
    return _order("initialized", oid, at_ms, quantity=qty, side=side)


def _fill(oid, at_ms=0, qty=100.0, side=1.0):
    return _order("fill", oid, at_ms, last_qty=qty, last_px=10.0, order_side=side)


def _say(kind, message, context, at_ms=0):
    return _ev(f"strategy.reasoning.{kind}", at_ms, reasoning={"message": message, "context": str(context)})


def _ask_cancel(*oids, at_ms=0):
    return _say("observe", "Cancel requested", {"reason": "moved", "orders": list(oids)}, at_ms)


def _position(qty, at_ms=0):
    return _ev("position.update", at_ms, symbol="AAPL", position={"position_id": "P", "signed_qty": qty})


def _stop(at_ms=10_000, **fields):
    return _ev("strategy.stopped", at_ms, stop_reason="RPC stop request", **fields)


def _metrics(*events):
    return compute_run_metrics(
        [{"id": i, "ts": i, "event_type": t, "raw": raw} for i, (t, raw) in enumerate(events, start=1)], TERMINAL)


def _build(*events, termination="STOPPED_UNKNOWN", code=CODE):
    return build_run_facts(_metrics(*events), termination, code)


def _codes(result, severity="warning"):
    return [w["code"] for w in result["warnings"] if w["severity"] == severity]


def _find(result, code):
    return next(w for w in result["warnings"] if w["code"] == code)


def _unresolved(*events):
    return [o["order_id"] for o in _metrics(*events)["unresolved_orders"]["value"]]


# The 2026-12-01 run in miniature: both orders get a cancel request before
# they're accepted; the sell fills and nothing more is heard about the buy.
STUCK = [
    _new("BUY-121"),
    _say("act", "OPEN quote placed", {"order_id": "BUY-121", "price": "350.11"}),
    _new("SELL-122", side=2.0),
    _ask_cancel("BUY-121", "SELL-122", at_ms=10),
    _order("accepted", "BUY-121", 20), _order("accepted", "SELL-122", 20),
    _fill("SELL-122", 30, side=2.0), _position(-100.0, 30),
    _ev("strategy.update", 40, realized_pnl=309.37, unrealized_pnl=0.0, total_pnl=309.37),
]


def test_stuck_order_and_short_position_are_both_flagged():
    result = _build(*STUCK, _stop(104_000, leg_details=[{"leg_id": "A", "net_qty": -100.0}]))
    assert _codes(result) == ["open_position", "pnl_excludes_open_position", "unresolved_order"]
    assert "-100 (short)" in _find(result, "open_position")["title"]
    detail = _find(result, "pnl_excludes_open_position")["detail"]
    assert "P&L is 309.37." in detail and "$" not in json.dumps(result)  # no currency recorded
    order = _find(result, "unresolved_order")
    assert order["title"].endswith("BUY-121") and "SELL-122" not in json.dumps(result["warnings"])
    for text in ("Buy 100 AAPL at 350.11", "no result was recorded", "before the order was accepted",
                 "position together", "last 104 s", "doesn't prove"):
        assert text in order["detail"]
    assert order["event_ids"] == [1, 4, 5]


def test_running_strategy_only_warns_once_a_cancel_is_overdue():
    assert _codes(_build(*STUCK, termination="UNKNOWN")) == []
    tick = _ev("strategy.update", 6_000)
    assert _codes(_build(*STUCK, tick, termination="UNKNOWN")) == ["unresolved_order"]
    # a normal resting order and open position, with no cancel request
    running = _build(_new("A"), _new("B"), _fill("B"), _position(100.0), tick, termination="UNKNOWN")
    assert not running["ended"] and _codes(running) == []


@pytest.mark.parametrize("event", [
    _fill("A"), _order("canceled", "A"), _order("cancelled", "A"), _order("rejected", "A"),
    _order("denied", "A"), _order("expired", "A"),
])
def test_resolved_orders_are_not_flagged(event):
    assert _unresolved(_new("A"), _ask_cancel("A"), event, _stop()) == []


def test_partial_fills_resolve_an_order_only_when_complete():
    assert _unresolved(_new("A"), _fill("A", qty=60.0), _stop()) == ["A"]
    assert _unresolved(_new("A"), _fill("A", qty=60.0), _fill("A", qty=40.0), _stop()) == []


def test_changed_order_quantity_is_used():
    smaller = _order("updated", "A", quantity=60.0)
    assert _unresolved(_new("A"), smaller, _fill("A", qty=60.0), _stop()) == []


def test_order_with_unknown_quantity_is_not_assumed_filled():
    assert _unresolved(_order("accepted", "A"), _fill("A"), _stop()) == ["A"]


def test_rejected_cancel_is_a_result_but_not_a_resolution():
    result = _build(_new("A"), _ask_cancel("A"), _order("cancel_rejected", "A", reason="x"), _stop())
    order = _find(result, "unresolved_order")
    assert "cancel was rejected" in order["detail"] and "no result was recorded" not in order["detail"]


def test_new_cancel_request_after_a_rejection_is_still_waiting():
    m = _metrics(_new("A"), _ask_cancel("A"), _order("cancel_rejected", "A"), _ask_cancel("A"), _stop())
    request = m["unresolved_orders"]["value"][0]["cancel_request"]
    assert (request["outcome"], request["event_id"]) == (None, 4)


def test_pending_cancel_event_counts_without_a_strategy_message():
    m = _metrics(_new("A"), _order("accepted", "A"), _order("pending_cancel", "A"), _stop())
    request = m["unresolved_orders"]["value"][0]["cancel_request"]
    assert request["event_id"] == 3 and request["before_accept"] is False


def test_order_without_a_cancel_request_doesnt_claim_one():
    detail = _find(_build(_new("A"), _stop()), "unresolved_order")["detail"]
    assert "No cancel request with this order ID was recorded" in detail


@pytest.mark.parametrize("context", ["{bad", "__import__('os').getcwd()", "[1]", "", "{" * 20_000])
def test_bad_strategy_message_context_is_ignored(context):
    event = _ev("strategy.reasoning.observe", reasoning={"message": "Cancel requested", "context": context})
    assert _metrics(_new("A"), event, _stop())["unresolved_orders"]["value"][0]["cancel_request"] is None


def test_missing_order_ids_mean_open_orders_cant_be_checked():
    result = _build(_new(None), _stop())
    assert "unresolved_orders_unknown" in _codes(result)
    fact = next(f for f in result["facts"] if f["label"] == "Not resolved")
    assert not fact["available"] and fact["value"].startswith("Not available")


def test_flat_finished_run_has_no_warnings():
    result = _build(
        _new("A"), _fill("A"), _position(100.0), _new("B", side=2.0), _fill("B", side=2.0), _position(0.0),
        _stop(leg_details=[{"leg_id": "A", "net_qty": 0.0}]))
    assert result["ended"] and _codes(result) == []


def test_position_disagreements_are_flagged():
    legs = {"leg_details": [{"leg_id": "A", "net_qty": -100.0}]}
    result = _build(_new("A"), _fill("A"), _position(0.0), _stop(**legs))
    assert {"position_mismatch", "position_vs_fills"} <= set(_codes(result))


def test_position_falls_back_to_fills_when_no_updates_were_saved():
    result = _build(_new("A", side=2.0), _fill("A", side=2.0), _stop())
    assert "recorded fills" in _find(result, "open_position")["detail"]


def test_unknown_position_is_not_treated_as_flat():
    result = _build(_new("A"), _fill("A", side=0.0), _stop())
    assert "position_unknown" in _codes(result) and "open_position" not in _codes(result)


def test_order_rate_counts_windows_and_doesnt_claim_a_breach():
    events = [_new(f"O{i}", t) for i, t in enumerate([0, 100, 200, 1_000, 5_000])]
    assert _metrics(*events)["orders"]["created_per_1s_window"]["value"] == {"1": 2, "2": 1, "3": 2}
    notice = _find(_build(*events), "order_rate")
    assert notice["severity"] == "notice"
    assert "2 of 5 windows" in notice["detail"] and "doesn't prove" in notice["detail"]
    assert "order_rate" not in _codes(_build(*events, code=""), "notice")


@pytest.mark.parametrize("code,expected", [
    (CODE, 2.0),
    (CODE.replace("2.0", "3.0", 1), None),        # the classes disagree
    (CODE.replace("= 2.0", "= LIMIT"), None),     # not a plain number
    ("class Other:\n    max_order_rate_per_second: float = 9.0", None),
    ("not python (", None), ("", None),
])
def test_code_default(code, expected):
    assert code_default(code, "max_order_rate_per_second") == expected


@pytest.mark.parametrize("value,text", [
    (1234567.0, "1,234,567"), (-100.0, "-100"), (0.5, "0.5"), (-0.0, "0"), (100, "100")])
def test_numbers_are_never_in_scientific_notation(value, text):
    assert format_number(value) == text


@pytest.mark.parametrize("termination,code", [
    ("FAILED", "failed"), ("STOPPED_RISK", "risk_stop"), ("STOPPED_UNKNOWN", None), ("STOPPED_BY_USER", None)])
def test_only_real_failures_and_risk_stops_are_flagged(termination, code):
    assert _codes(_build(_stop(), termination=termination)) == ([code] if code else [])


def test_empty_run_shows_missing_data_not_zero():
    result = _build(termination="UNKNOWN")
    assert result["ended"] is False and result["warnings"] == []
    realized = next(f for f in result["facts"] if (f["section"], f["label"]) == ("P&L", "Realized"))
    assert not realized["available"] and realized["value"].startswith("Not available")


def test_same_events_give_the_same_result():
    assert json.dumps(_build(*STUCK, _stop())) == json.dumps(_build(*STUCK, _stop()))


# ── Route ────────────────────────────────────────────────────────────────

@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "RUNS_DIR", tmp_path)

    async def build():
        await main._init_strategy_db(SID, "SECRET_CODE", "usa", "USA-1")
        async with main.aiosqlite.connect(main._db_path(SID)) as db:
            await db.executemany(
                "INSERT INTO events (ts, event_type, raw) VALUES (?, ?, ?)",
                [(i, t, json.dumps(raw)) for i, (t, raw) in enumerate([*STUCK, _stop()])])
            await db.execute("INSERT INTO meta (key, value) VALUES ('termination_type', 'STOPPED_UNKNOWN')")
            await db.commit()

    asyncio.run(build())

    class NoModel:
        def __getattr__(self, name):
            raise AssertionError("run-facts must not use a model")

    monkeypatch.setattr(main, "_anthropic", NoModel())
    monkeypatch.setattr(main, "_openai", NoModel())

    async def claims(request):
        if request.headers.get("Authorization") != "Bearer good":
            raise HTTPException(status_code=401, detail="Missing bearer token")
        return Claims(sub="s", email="e", org_id=None)

    monkeypatch.setattr(main, "resolve_claims", claims)
    return TestClient(main.app)


def test_route_returns_facts_without_a_model_or_source_code(client):
    r = client.get(f"/strategies/{SID}/run-facts", headers={"Authorization": "Bearer good"})
    assert r.status_code == 200
    body = r.json()
    assert body["strategy_id"] == SID and body["ended"] is True
    assert "unresolved_order" in _codes(body)
    assert "SECRET_CODE" not in r.text


def test_route_requires_login_and_a_valid_known_run(client):
    auth = {"Authorization": "Bearer good"}
    assert client.get(f"/strategies/{SID}/run-facts").status_code == 401
    assert client.get("/strategies/Missing-1/run-facts", headers=auth).status_code == 404
    assert client.get("/strategies/bad.id/run-facts", headers=auth).status_code == 400


# ── Position updates that are older than a fill (2026-12-01 SPY run) ─────

FLAT_LEGS = {"leg_details": [{"leg_id": "A", "net_qty": 0.0}]}
SPY = [
    _new("BUY"), _fill("BUY", 10), _position(100.0, 10),
    _new("SELL", side=2.0), _fill("SELL", 20, qty=50.0, side=2.0), _position(50.0, 20),
    _fill("SELL", 30, qty=50.0, side=2.0),  # the run ended before this fill's update was saved
]
POSITION_CODES = {"open_position", "position_mismatch", "position_vs_fills", "position_unconfirmed",
                  "position_unknown", "pnl_excludes_open_position"}


def _fact(result, label):
    return next(f for f in result["facts"] if f["label"] == label)


def test_out_of_date_update_gives_no_false_position_warnings():
    pnl = _ev("strategy.update", 31, realized_pnl=502.29, unrealized_pnl=0.0)
    result = _build(*SPY, pnl, _stop(40, **FLAT_LEGS))
    assert not POSITION_CODES & set(_codes(result))
    assert "0 (flat)" in _fact(result, "At end of run")["value"]
    update = _fact(result, "Last position update")
    assert "+50 (long)" in update["value"] and "Out of date: AAPL: 1 newer fill(s)" in update["note"]


def test_out_of_date_update_still_warns_when_the_final_event_disagrees_or_is_missing():
    wrong = {"leg_details": [{"leg_id": "A", "net_qty": 50.0}]}
    assert "position_mismatch" in _codes(_build(*SPY, _stop(40, **wrong)))
    assert "position_unconfirmed" in _codes(_build(*SPY, _stop(40)))


def test_newer_fill_that_opens_a_position_is_flagged():
    legs = {"leg_details": [{"leg_id": "A", "net_qty": -100.0}]}
    result = _build(
        _new("A"), _fill("A", 10), _position(100.0, 10), _new("B", side=2.0), _fill("B", 20, side=2.0),
        _position(0.0, 20), _new("C", side=2.0), _fill("C", 30, side=2.0), _stop(40, **legs))
    assert "-100 (short)" in _find(result, "open_position")["title"]


def test_update_saved_late_is_still_recognized_as_out_of_date():
    # Saved after the last fill, but its ts_event shows it belongs to an earlier one.
    late = [*SPY[:5], SPY[6], SPY[5], _stop(40, **FLAT_LEGS)]
    assert not POSITION_CODES & set(_codes(_build(*late)))


def test_missing_second_update_of_a_flip_is_not_hidden():
    # A flip sends 0, then the new position, with the same ts_event as the fill.
    legs = {"leg_details": [{"leg_id": "A", "net_qty": -100.0}]}
    result = _build(
        _new("A"), _fill("A", 10), _position(100.0, 10),
        _new("B", qty=200.0, side=2.0), _fill("B", 20, qty=200.0, side=2.0), _position(0.0, 20), _stop(40, **legs))
    assert {"position_mismatch", "position_vs_fills"} <= set(_codes(result))


def test_unusable_fill_newer_than_the_update_makes_the_position_unknown():
    result = _build(_new("A"), _fill("A", 10), _position(100.0, 10), _fill("X", 20, side=0.0), _stop(40, **FLAT_LEGS))
    assert "position_unknown" in _codes(result)
    assert not _fact(result, "At end of run")["available"]


def test_position_that_started_before_the_run_is_kept_and_flagged():
    result = _build(_new("A"), _fill("A", 10), _position(0.0, 10), _stop(40, **FLAT_LEGS))
    assert "0 (flat)" in _fact(result, "At end of run")["value"]
    assert "position_vs_fills" in _codes(result)


def test_saved_order_is_used_when_timestamps_are_missing():
    events = [(t, {k: v for k, v in raw.items() if k != "ts_event"}) for t, raw in SPY]
    m = _metrics(*events, _stop(40, **FLAT_LEGS))["position"]
    assert m["latest_net_qty"]["value"] == {"AAPL": 0.0}
    assert m["time_in_position_s"]["value"] is None


def test_time_in_position_ends_at_the_newer_fill():
    m = _metrics(*SPY, _stop(5_000, **FLAT_LEGS))["position"]
    assert m["time_in_position_s"]["value"] == {"AAPL": 0.02}


def test_running_strategy_shows_latest_position_without_position_warnings():
    result = _build(*SPY, termination="UNKNOWN")
    assert "0 (flat)" in _fact(result, "Latest")["value"]
    assert not POSITION_CODES & set(_codes(result))
