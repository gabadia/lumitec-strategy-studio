"""run_metrics: the same events give the same numbers, clocks are never mixed,
and anything that can't be calculated is "not available" rather than 0."""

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

import agent  # noqa: E402
import main  # noqa: E402
from run_metrics import compute_run_metrics  # noqa: E402

T0 = 1_796_138_622_000_000_000  # supervisor clock, ns
TERMINAL = {"strategy.stopped", "strategy.failed", "strategy.completed"}


def _ev(event_type, at_ms=0, *, receipt=None, **raw):
    if at_ms is not None:
        raw["ts_event"] = T0 + at_ms * 1_000_000
    return event_type, receipt, raw


def _order(event_type, oid, at_ms=0, *, receipt=None, symbol="AAPL", **fields):
    return _ev(event_type, at_ms, receipt=receipt, symbol=symbol,
               order={"client_order_id": oid, **fields})


def _fill(oid, qty, px=10.0, side=1.0, at_ms=0, symbol="AAPL"):
    return _order("order.fill", oid, at_ms, symbol=symbol, last_qty=qty, last_px=px, order_side=side)


def _position(qty, at_ms, pid="P-1", symbol="AAPL"):
    return _ev("position.update", at_ms, symbol=symbol, position={"position_id": pid, "signed_qty": qty})


def _metrics(*events):
    rows = [{"id": i, "ts": i if receipt is None else receipt, "event_type": t, "raw": raw}
            for i, (t, receipt, raw) in enumerate(events, start=1)]
    return compute_run_metrics(rows, TERMINAL)


def _unavailable(metric):
    return metric["value"] is None and bool(metric["not_available"])


def test_orders_and_fills_are_counted_by_order_id():
    m = _metrics(
        _order("order.initialized", "A", quantity=100.0),
        _order("order.initialized", "B", quantity=100.0),
        _order("order.initialized", "C", quantity=100.0),
        _fill("A", 93.0), _fill("A", 7.0), _fill("B", 40.0),
        _order("order.canceled", "B"),
        _order("order.cancel_rejected", "A", reason="too late"),
    )
    o = m["orders"]
    assert m["fills"]["events"]["value"] == 3
    assert m["fills"]["quantity"]["value"] == 140.0
    assert o["created"]["value"] == 3
    assert o["with_at_least_one_fill"]["value"] == 2
    assert o["fully_filled"]["value"] == 1
    assert (o["canceled"]["value"], o["cancel_rejected_events"]["value"]) == (1, 1)
    assert o["cancel_rejected_reasons"] == [["too late", 1]]


def test_missing_order_ids_or_quantities_are_not_available():
    m = _metrics(_order("order.initialized", None, quantity=1.0), _fill("A", 1.0))
    assert _unavailable(m["orders"]["created"])
    assert _unavailable(m["orders"]["fully_filled"])
    assert _unavailable(m["orders"]["max_created_in_any_1s"])
    m = _metrics(_order("order.initialized", "A"), _fill("A", 1.0))
    assert _unavailable(m["orders"]["fully_filled"])


def test_order_timing_uses_supervisor_clock_only():
    # Receipt times run backwards relative to ts_event; they must not matter.
    m = _metrics(
        _order("order.initialized", "A", 0, receipt=9_000, quantity=1.0),
        _order("order.accepted", "A", 5, receipt=5_000),
        _fill("A", 1.0, at_ms=20),
    )["order_timing"]
    assert m["created_to_accepted"]["value"]["median_ms"] == 5.0
    assert m["created_to_first_fill"]["value"]["max_ms"] == 20.0
    assert m["accepted_to_first_fill"]["value"]["min_ms"] == 15.0
    assert _unavailable(m["created_to_canceled"])


def test_receipt_gaps_use_studio_clock_only():
    m = _metrics(
        _ev("a", 0, receipt=1_000), _ev("b", 999_999, receipt=1_005), _ev("c", 1, receipt=13_005),
    )["event_stream"]["receipt_gaps"]
    assert m["value"]["max_ms"] == 12_000 and m["over_10s_count"] == 1
    assert m["largest"][0] == {"gap_ms": 12_000, "after_event_id": 2, "before_event_id": 3}


def test_unusable_timestamps_reduce_sample_size_and_units_are_not_guessed():
    start = _order("order.initialized", "A", None, quantity=1.0)
    start[2]["ts_event"] = 1_796_138_622_000  # milliseconds, not nanoseconds
    m = _metrics(start, _order("order.accepted", "A", 5),
                 _order("order.initialized", "B", 0, quantity=1.0), _order("order.accepted", "B", 2))
    timing = m["order_timing"]["created_to_accepted"]
    assert (timing["n"], timing["orders_with_both_events"]) == (1, 2)
    assert _unavailable(m["orders"]["max_created_in_any_1s"])


def test_negative_durations_are_kept_and_counted():
    timing = _metrics(
        _order("order.initialized", "A", 10, quantity=1.0), _order("order.accepted", "A", 4),
    )["order_timing"]["created_to_accepted"]
    assert timing["value"]["min_ms"] == -6.0 and timing["value"]["negative_count"] == 1


def test_peak_order_rate_uses_a_rolling_window():
    m = _metrics(*[_order("order.initialized", f"O{i}", t, quantity=1.0)
                   for i, t in enumerate([900, 950, 1_100, 1_899, 1_900])])
    assert m["orders"]["max_created_in_any_1s"]["value"] == 4  # 1900 is a full second after 900


def test_prices_and_positions_are_kept_per_symbol():
    m = _metrics(
        _fill("A", 10.0, 100.0, 1.0), _fill("B", 30.0, 104.0, 1.0), _fill("C", 10.0, 110.0, 2.0),
        _fill("D", 5.0, 2.0, "SELL", symbol="XYZ"),
        _position(30.0, 0), _position(-5.0, 0, pid="P-2", symbol="XYZ"),
    )
    by = m["fills"]["by_symbol"]["value"]
    assert (by["AAPL"]["buy_avg_price"], by["AAPL"]["net_qty_from_fills"]) == (103.0, 30.0)
    assert (by["XYZ"]["buy_avg_price"], by["XYZ"]["net_qty_from_fills"]) == (None, -5.0)
    assert m["position"]["latest_net_qty"]["value"] == {"AAPL": 30.0, "XYZ": -5.0}


def test_unknown_fill_side_is_not_guessed():
    assert _unavailable(_metrics(_fill("A", 1.0, side=0.0))["fills"]["by_symbol"])


def test_time_in_position_and_net_quantity_at_the_end():
    m = _metrics(
        _position(100.0, 0), _position(0.0, 2_000), _position(-100.0, 5_000),
        _ev("strategy.stopped", 8_000, stop_reason="RPC stop request",
            leg_details=[{"leg_id": "A", "net_qty": -100.0}]),
    )
    assert m["position"]["time_in_position_s"]["value"] == {"AAPL": 5.0}
    assert m["position"]["net_qty_at_terminal_event"]["value"] == {"A": -100.0}
    assert m["ending"]["value"]["stop_reason"] == "RPC stop request"


def test_flat_run_has_a_real_zero_for_time_in_position():
    m = _metrics(_position(0.0, 0), _position(0.0, 1_000))
    assert m["position"]["time_in_position_s"]["value"] == {"AAPL": 0.0}


def test_unfinished_run_has_no_ending_or_final_quantity():
    m = _metrics(_position(100.0, 0), _ev("strategy.update", 3_000))
    assert _unavailable(m["ending"]) and _unavailable(m["position"]["net_qty_at_terminal_event"])
    assert m["position"]["time_in_position_s"]["value"] == {"AAPL": 3.0}


def test_negative_pnl_and_missing_unrealized():
    m = _metrics(*[_ev("strategy.update", i, realized_pnl=p, total_pnl=p, unrealized_pnl=0.0)
                   for i, p in enumerate([0.0, -10.0, -5.0])])["pnl"]["by_currency"]["value"]["unlabelled"]
    assert (m["last_realized"]["value"], m["realized_drawdown"]["value"]) == (-5.0, 10.0)
    for key in ("last_unrealized", "last_total", "total_drawdown"):
        assert _unavailable(m[key])


def test_empty_run():
    m = _metrics()
    assert m["fills"]["events"]["value"] == 0 and m["events"]["last_event_id"] is None
    for metric in (m["ending"], m["pnl"]["by_currency"], m["average_slippage"], m["bar_events"],
                   m["position"]["latest_net_qty"], m["position"]["time_in_position_s"],
                   m["event_stream"]["receipt_gaps"], m["event_stream"]["seq_out_of_order"],
                   m["reasoning"]["decide"], m["observe_decide_act_latency"], m["fills"]["by_symbol"]):
        assert _unavailable(metric)


def test_enveloped_events_work_like_flat_ones():
    flat = _fill("A", 5.0, 10.0)
    assert (_metrics(flat)["fills"] == _metrics((flat[0], None, {"data": flat[2]}))["fills"])


def test_same_events_give_identical_text():
    def build():
        return json.dumps(_metrics(
            _fill("B", 1.0, symbol="ZZZ"), _fill("A", 1.0),
            *[_ev("strategy.reasoning.act", i, reasoning={"message": t}) for i, t in enumerate("cab")],
        ), sort_keys=True)

    assert build() == build()
    assert json.loads(build())["reasoning"]["act"]["top_messages"] == [["a", 1], ["b", 1], ["c", 1]]


@pytest.mark.parametrize("event,expected", [
    ({"stop_reason": "RPC stop request"}, "STOPPED_UNKNOWN"),
    ({"stop_reason": None}, "STOPPED_UNKNOWN"),
    ({}, "STOPPED_UNKNOWN"),
    ({"stop_reason": "USER"}, "STOPPED_BY_USER"),
    ({"stop_reason": "RISK"}, "STOPPED_RISK"),
    ({"stop_reason": "ERROR"}, "FAILED"),
])
def test_stop_reasons(event, expected):
    assert agent._resolve_termination_type("strategy.stopped", json.dumps(event)) == expected


def test_real_failures_and_terminal_events_are_unchanged():
    assert agent._resolve_termination_type("strategy.failed", "{}") == "FAILED"
    assert agent._resolve_termination_type("strategy.completed", "{}") == "COMPLETED"
    assert set(agent._TERMINAL_EVENTS) == {
        "strategy.stopped", "strategy.failed", "strategy.completed", "strategy.expired"}


def test_unknown_stop_is_explained_to_the_model():
    assert "not evidence of a failure" in main._format_termination({"termination_type": "STOPPED_UNKNOWN"})
    assert main._format_termination({"termination_type": "FAILED"}) == "- Termination: FAILED"


def test_presets_do_not_assume_a_particular_strategy():
    for meta in main._ANALYSIS_PROMPTS.values():
        text = (main.PROMPTS_DIR / meta["file"]).read_text()
        assert "Computed Metrics" in text and "don't estimate" in text
        assert "slope" not in text and "sampling_period_seconds" not in text
