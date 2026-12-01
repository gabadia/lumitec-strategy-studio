"""Run stats and query results given to the analysis model must be accurate,
and missing data must read as "not available" rather than 0."""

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

SID = "Test-12345678-USA_001"


@pytest.fixture
def make_run(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "RUNS_DIR", tmp_path)

    def make(events):
        async def build():
            await main._init_strategy_db(SID, "# code")
            async with main.aiosqlite.connect(main._db_path(SID)) as db:
                await db.executemany(
                    "INSERT INTO events (ts, event_type, raw) VALUES (?, ?, ?)",
                    [(i, t, json.dumps(raw)) for i, (t, raw) in enumerate(events)])
                await db.commit()
            return await main._build_run_context(SID)

        return asyncio.run(build())

    return make


def _fill(qty):
    return ("order.fill", {"order": {"client_order_id": "O-1", "last_qty": qty}})


def _update(realized, unrealized=0.0):
    return ("strategy.update", {
        "realized_pnl": realized, "unrealized_pnl": unrealized, "total_pnl": realized + unrealized})


def _query(sql):
    return asyncio.run(main._exec_events_query(SID, sql))


def test_partial_fills_are_counted_separately_from_quantity(make_run):
    # leg.filled is derived from order fills and must not be counted again
    stats = make_run([_fill(93.0), _fill(7.0), ("leg.filled", {}), ("leg.partial", {})])["stats"]
    assert stats["total_fills"] == 2
    assert stats["filled_qty"] == 100.0


@pytest.mark.parametrize("event", [
    ("order_filled", {"last_qty": 5}),
    ("order.filled", {"data": {"last_qty": "5"}}),
    ("order.fill", {"data": {"order": {"last_qty": 5}}}),
])
def test_other_fill_names_and_shapes(make_run, event):
    stats = make_run([event])["stats"]
    assert (stats["total_fills"], stats["filled_qty"]) == (1, 5.0)


def test_missing_fill_quantity_is_not_a_partial_sum(make_run):
    ctx = make_run([_fill(100.0), _fill(None)])
    assert ctx["stats"]["total_fills"] == 2
    assert ctx["stats"]["filled_qty"] is None
    assert "Filled quantity: not available" in main._format_orientation_summary(ctx)


def test_realized_drawdown_keeps_zero_and_negative_values(make_run):
    # Skipping zeros would give 20 here (starting from -10) and 0 below.
    assert make_run([_update(0.0), _update(-10.0), _update(-30.0)])["stats"]["max_drawdown"] == 30.0
    assert make_run([_update(20.0), _update(0.0), _update(20.0)])["stats"]["max_drawdown"] == 20.0


def test_leg_and_position_pnl_do_not_affect_drawdown(make_run):
    stats = make_run([
        _update(100.0), ("leg.partial", {"realized_pnl": -500.0}),
        ("position.update", {"realized_pnl": -500.0}), _update(100.0)])["stats"]
    assert stats["max_drawdown"] == 0.0


def test_total_drawdown_needs_recorded_unrealized_pnl(make_run):
    ctx = make_run([_update(10.0), _update(5.0)])
    assert ctx["stats"]["max_drawdown"] == 5.0
    assert ctx["stats"]["max_total_drawdown"] is None
    assert "Max total-P&L drawdown: not available" in main._format_orientation_summary(ctx)

    ctx = make_run([_update(10.0), _update(10.0, -40.0)])
    assert ctx["stats"]["max_drawdown"] == 0.0
    assert ctx["stats"]["max_total_drawdown"] == 40.0


def test_empty_run_reports_missing_data_as_not_available(make_run):
    ctx = make_run([])
    assert ctx["stats"]["total_fills"] == 0 and ctx["stats"]["filled_qty"] == 0
    assert ctx["stats"]["max_drawdown"] is None
    text = main._format_orientation_summary(ctx)
    for label in ("Avg slippage", "Max realized-P&L drawdown", "Max total-P&L drawdown"):
        assert f"{label}: not available" in text


def test_orientation_lists_every_event_type_in_a_stable_order(make_run):
    names = [f"type.{i:02d}" for i in range(14)]
    # Only the stats: the metrics also include event IDs, which differ between builds
    first = main._format_stat_lines(make_run([(n, {}) for n in names])["stats"])
    second = main._format_stat_lines(make_run([(n, {}) for n in reversed(names)])["stats"])
    assert all(n in "\n".join(first) for n in names)
    assert first == second


@pytest.mark.parametrize("n,returned,truncated", [
    (0, 0, False), (199, 199, False), (200, 200, False), (201, 200, True)])
def test_query_reports_truncation_exactly(make_run, n, returned, truncated):
    make_run([("order.fill", {})] * n)
    result = _query("SELECT id FROM events")
    assert result["row_count"] == len(result["rows"]) == returned
    assert result["truncated"] is truncated


def test_failed_queries_return_an_error_not_rows(make_run):
    make_run([])
    assert set(_query("SELECT nope FROM events")) == {"error"}
    assert set(_query("DELETE FROM events")) == {"error"}


def test_a_column_named_error_is_not_a_failed_query(make_run):
    make_run([_fill(1.0)])
    stats = main._new_analysis_stats()
    main._record_query(stats, _query("SELECT event_type AS error FROM events"))
    assert (stats["queries"], stats["query_errors"]) == (1, 0)


def test_tool_description_uses_real_event_names():
    assert "order.fill" in main._QUERY_TOOL_DESC and "truncated" in main._QUERY_TOOL_DESC
    assert "order_filled" not in main._QUERY_TOOL_DESC
