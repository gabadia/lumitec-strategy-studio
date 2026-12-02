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
            main._db_path(SID).unlink(missing_ok=True)
            await main._init_strategy_db(SID, "# code", "usa", "USA-1")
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
    assert make_run([_update(0.0), _update(-10.0), _update(-30.0)])["stats"]["max_drawdown_by_currency"] == {"unlabelled": 30.0}
    assert make_run([_update(20.0), _update(0.0), _update(20.0)])["stats"]["max_drawdown_by_currency"] == {"unlabelled": 20.0}


def test_leg_and_position_pnl_do_not_affect_drawdown(make_run):
    stats = make_run([
        _update(100.0), ("leg.partial", {"realized_pnl": -500.0}),
        ("position.update", {"realized_pnl": -500.0}), _update(100.0)])["stats"]
    assert stats["max_drawdown_by_currency"] == {"unlabelled": 0.0}


def test_total_drawdown_needs_recorded_unrealized_pnl(make_run):
    ctx = make_run([_update(10.0), _update(5.0)])
    assert ctx["stats"]["max_drawdown_by_currency"] == {"unlabelled": 5.0}
    assert ctx["stats"]["max_total_drawdown_by_currency"] == {"unlabelled": None}
    assert "Max total-P&L drawdown: not available" in main._format_orientation_summary(ctx)

    ctx = make_run([_update(10.0), _update(10.0, -40.0)])
    assert ctx["stats"]["max_drawdown_by_currency"] == {"unlabelled": 0.0}
    assert ctx["stats"]["max_total_drawdown_by_currency"] == {"unlabelled": 40.0}


def test_empty_run_reports_missing_data_as_not_available(make_run):
    ctx = make_run([])
    assert ctx["stats"]["total_fills"] == 0 and ctx["stats"]["filled_qty"] == 0
    assert ctx["stats"]["max_drawdown_by_currency"] == {}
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


@pytest.mark.parametrize("sql,expected", [
    ("SELECT COUNT(*) n FROM events WHERE event_type='position.update'", 1),
    ("SELECT COUNT(*) n FROM events WHERE event_type IN ('strategy.update', 'order.fill')", 2),
    ("SELECT replace(event_type, '.', '_') n FROM events WHERE id=1", "order_fill"),
    ("SELECT 'create insert delete drop pragma attach' n", "create insert delete drop pragma attach"),
    ("WITH t AS (SELECT id FROM events) SELECT COUNT(*) n FROM t", 3),
    ("SELECT COUNT(*) n FROM (SELECT id FROM events) x JOIN events e ON e.id = x.id", 3),
    ("SELECT MAX(r) n FROM (SELECT ROW_NUMBER() OVER (ORDER BY id) r FROM events)", 3),
    ("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c WHERE x<5) SELECT MAX(x) n FROM c", 5),
    ("SELECT j.value n FROM events, json_each(events.raw, '$.list') j WHERE events.id=1 LIMIT 1", 7),
    ("SELECT value n FROM meta WHERE key='strategy_id'", SID),
    ("SELECT COUNT(*) n FROM EVENTS", 3),
    ("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c WHERE x<5) SELECT COUNT(*) n FROM c", 5),
])
def test_normal_read_queries_work(make_run, sql, expected):
    make_run([("order.fill", {"list": [7]}), ("position.update", {}), ("strategy.update", {})])
    assert _query(sql).get("rows") == [{"n": expected}], _query(sql)


@pytest.mark.parametrize("sql", [
    "DELETE FROM events", "UPDATE events SET raw='x'", "INSERT INTO meta VALUES ('a','b')",
    "REPLACE INTO meta VALUES ('strategy_id','b')", "DROP TABLE events", "ALTER TABLE events RENAME TO x",
    "CREATE TABLE x(a)", "CREATE TEMP TABLE x(a)", "PRAGMA writable_schema=1", "PRAGMA table_info(events)",
    "SELECT * FROM pragma_table_info('events')", "SELECT * FROM sqlite_master",
    "SELECT COUNT(*) FROM sqlite_master", "SELECT COUNT(*) FROM SQLITE_SCHEMA",
    "SELECT COUNT(*) FROM pragma_table_info('events')", "SELECT load_extension('x')",
    "VACUUM", "VACUUM INTO '{tmp}/copy.db'", "ATTACH DATABASE '{tmp}/other.db' AS o", "BEGIN IMMEDIATE",
    "WITH t AS (SELECT 1) DELETE FROM events", "SELECT 1; DELETE FROM events", "DELETE FROM events RETURNING id",
])
def test_changes_other_tables_and_files_are_blocked(make_run, tmp_path, sql):
    make_run([("order.fill", {})])
    before = main._db_path(SID).read_bytes()
    files = sorted(p.name for p in tmp_path.iterdir())
    result = _query(sql.replace("{tmp}", str(tmp_path)))
    assert set(result) == {"error"}, result
    assert main._db_path(SID).read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == files


def test_query_errors_explain_the_problem(make_run):
    make_run([])
    assert "events and meta tables only" in _query("DELETE FROM events")["error"]
    assert "no such column: nope" in _query("SELECT nope FROM events")["error"]
    for sql in ("", None, 5):
        assert "sql value is missing" in _query(sql)["error"]
    assert set(_query("-- nothing")) == {"error"}


def test_slow_and_oversized_queries_are_stopped(make_run, monkeypatch):
    make_run([])
    monkeypatch.setattr(main, "_QUERY_TIMEOUT_S", 0.1)
    slow = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) SELECT COUNT(*) FROM c"
    assert "longer than" in _query(slow)["error"]
    assert set(_query("SELECT zeroblob(100000000)")) == {"error"}


def test_binary_results_can_still_be_sent_to_the_model(make_run):
    make_run([])
    assert json.dumps(_query("SELECT x'00ff' b")["rows"]) == '[{"b": "<binary>"}]'


def test_strategy_id_cannot_reach_other_files(make_run):
    make_run([])
    assert asyncio.run(main._exec_events_query("../other", "SELECT 1")) == {"error": "Invalid strategy_id"}
