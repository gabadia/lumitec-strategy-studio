"""Money stays in its own currency: never converted, combined, guessed or shown
with a default "$". Covers metrics, facts, /run-context and AI instructions."""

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

import agent  # noqa: E402
import main  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from run_facts import build_run_facts  # noqa: E402
from run_metrics import compute_run_metrics, currency_order, format_money  # noqa: E402

SID = "Test-12345678-X"
T0 = 1_796_138_622_000_000_000
TERMINAL = {"strategy.stopped", "strategy.completed", "strategy.failed"}
ABSENT = object()


def _pnl(realized, currency=ABSENT, unrealized=0.0, event="strategy.update"):
    raw = {"realized_pnl": realized, "unrealized_pnl": unrealized, "total_pnl": realized + unrealized}
    return event, raw if currency is ABSENT else {**raw, "currency": currency}


def _fill(symbol, qty, px, currency=ABSENT, side=1.0):
    order = {"client_order_id": f"O-{symbol}", "last_qty": qty, "last_px": px, "order_side": side, "position_id": symbol}
    return "order.fill", {"symbol": symbol, "order": order if currency is ABSENT else {**order, "currency": currency}}


def _position(symbol, qty):
    return "position.update", {"symbol": symbol, "position": {"position_id": symbol, "signed_qty": qty}}


def _metrics(*events):
    return compute_run_metrics(
        [{"id": i, "ts": i, "event_type": t, "raw": {"ts_event": T0 + i, **raw}}
         for i, (t, raw) in enumerate(events, start=1)], TERMINAL)


def _groups(*events):
    return _metrics(*events)["pnl"]["by_currency"]["value"]


def _values(group):
    return {name: metric["value"] for name, metric in group.items()}


def _facts(*events):
    result = build_run_facts(_metrics(*events), "STOPPED_UNKNOWN", "")
    assert "$" not in json.dumps(result)
    return result


def _rows(result, section):
    return {f["label"]: f["value"] for f in result["facts"] if f["section"] == section}


def _warning(result, code):
    return next((w for w in result["warnings"] if w["code"] == code), None)


STOP = ("strategy.stopped", {"stop_reason": "x"})


# ── Formatting ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("value,currency,text", [
    (12345.4, "CLP", "CLP 12,345"), (-1200, "CLP", "-CLP 1,200"), (0.5, "CLP", "CLP 1"), (0, "CLP", "CLP 0"),
    (5210, "USD", "USD 5,210.00"), (-5, "USD", "-USD 5.00"), (0.125, "USD", "USD 0.13"), (1.005, "USD", "USD 1.01"), (0.5, "COP", "COP 1"), (-0.001, "USD", "USD 0.00"),
    (1234.5, None, "1,234.50"), (-1.5, "", "-1.50"), (1234.5, "unlabelled", "1,234.50"), (1234.5, "MIXED", "1,234.50"),
    (12.5, "XYZ", "12.5 XYZ"), (1e6, "XYZ1", "1,000,000 XYZ1"),
])
def test_format_money(value, currency, text):
    assert format_money(value, currency) == text


def test_unlabelled_group_is_listed_last():
    assert currency_order({"unlabelled", "USD", "CLP"}) == ["CLP", "USD", "unlabelled"]


# ── P&L ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("currency", ["CLP", "USD"])
def test_one_currency(currency):
    group = _values(_groups(_pnl(0.0, currency), _pnl(-30.0, currency), _pnl(5.0, currency))[currency])
    assert (group["last_realized"], group["realized_drawdown"]) == (5.0, 30.0)


def test_currencies_are_never_combined():
    groups = _groups(
        _pnl(1_000_000, "CLP"), _pnl(50.0, "USD"), _pnl(900_000, "CLP"), _pnl(40.0, "USD"), _pnl(45.0, "USD"))
    assert list(groups) == ["CLP", "USD"]
    assert (groups["CLP"]["last_realized"]["value"], groups["CLP"]["realized_drawdown"]["value"]) == (900_000, 100_000)
    assert (groups["USD"]["last_realized"]["value"], groups["USD"]["realized_drawdown"]["value"]) == (45, 10)
    assert (groups["CLP"]["last_realized"]["n"], groups["USD"]["last_realized"]["n"]) == (2, 3)
    assert "source" in groups["CLP"]["last_realized"]


@pytest.mark.parametrize("missing", [ABSENT, None, "", "  "])
def test_missing_currency_uses_the_last_known_one(missing):
    groups = _groups(_pnl(0.0, missing), _pnl(5.0, "CLP"), _pnl(0.0, missing), _pnl(7.0, missing))
    assert list(groups) == ["CLP", "unlabelled"]
    assert groups["unlabelled"]["last_realized"]["n"] == 1
    # Zeros are kept: without the second one, there would be no drawdown
    assert _values(groups["CLP"])["realized_drawdown"] == 5.0
    assert groups["CLP"]["last_realized"]["n"] == 3


def test_leg_and_fill_currencies_do_not_label_strategy_pnl():
    groups = _groups(_fill("A", 1, 1.0, "USD"), ("leg.partial", {"currency": "USD", "realized_pnl": 9.0}), _pnl(5.0))
    assert list(groups) == ["unlabelled"]


def test_currency_from_a_strategy_event_without_pnl_is_used():
    assert list(_groups(("strategy.open", {"currency": "CLP"}), _pnl(5.0))) == ["CLP"]


def test_enveloped_events_work_like_flat_ones():
    event, raw = _pnl(5.0, "CLP")
    assert _groups((event, {"data": raw})) == _groups((event, raw))


def test_mixed_is_excluded_until_a_currency_appears_again():
    pnl = _metrics(
        _pnl(10.0, "USD"), _pnl(999.0, "MIXED"), _pnl(888.0), _pnl(777.0, None), _pnl(4.0, "USD"), _pnl(6.0))["pnl"]
    group = pnl["by_currency"]["value"]["USD"]
    assert list(pnl["by_currency"]["value"]) == ["USD"]
    assert (group["last_realized"]["value"], group["last_realized"]["n"]) == (6.0, 3)
    assert group["realized_drawdown"]["value"] == 6.0
    assert (pnl["excluded_mixed"]["value"], pnl["excluded_mixed"]["n"], pnl["by_currency"]["n"]) == (3, 6, 3)


def test_only_mixed_or_no_pnl_is_not_available_rather_than_zero():
    only_mixed = _metrics(_pnl(0.0, "MIXED"), _pnl(5.0))["pnl"]
    assert only_mixed["by_currency"]["value"] is None and "MIXED" in only_mixed["by_currency"]["not_available"]
    assert only_mixed["excluded_mixed"]["value"] == 2
    none = _metrics()["pnl"]
    assert none["by_currency"]["value"] is None and "MIXED" not in none["by_currency"]["not_available"]
    assert none["excluded_mixed"]["value"] == 0


def test_the_unrealized_rule_applies_to_each_currency():
    groups = _groups(
        _pnl(10.0, "USD"), _pnl(5.0, "USD"), _pnl(100.0, "CLP"), _pnl(100.0, "CLP", unrealized=-40.0))
    assert _values(groups["CLP"])["total_drawdown"] == 40.0
    assert _values(groups["CLP"])["last_unrealized"] == -40.0
    for key in ("last_unrealized", "last_total", "total_drawdown"):
        assert groups["USD"][key]["value"] is None and groups["USD"][key]["not_available"]


# ── Slippage and fills ───────────────────────────────────────────────────

def test_slippage_uses_each_events_own_currency():
    def slip(value, **raw):
        return "order.fill", {"slippage": value, **raw}

    metric = _metrics(
        slip(1.0, currency="USD"), slip(3.0, currency="USD"), slip(50.0, order={"currency": "CLP"}),
        slip(0.0), slip(9.0, currency="MIXED"), _pnl(1.0, "USD"), slip(4.0))["average_slippage"]
    assert metric["value"] == {
        "CLP": {"average": 50.0, "n": 1}, "USD": {"average": 2.0, "n": 2}, "unlabelled": {"average": 2.0, "n": 2}}
    assert (metric["n"], metric["excluded_mixed"]) == (5, 1)


def test_slippage_with_only_mixed_values_is_not_available():
    metric = _metrics(("order.fill", {"slippage": 1.0, "currency": "MIXED"}))["average_slippage"]
    assert metric["value"] is None and "MIXED" in metric["not_available"]


def test_fill_prices_keep_their_symbols_currency():
    fills = _metrics(
        _fill("CHILE", 10, 100.125, "CLP"), _fill("SPY", 1, 700.5, "USD"), _fill("OLD", 1, 5.0),
        _fill("PART", 1, 1.0, "USD"), _fill("PART", 1, 3.0))["fills"]["by_symbol"]["value"]
    assert {s: v["currency"] for s, v in fills.items()} == {"CHILE": "CLP", "SPY": "USD", "OLD": None, "PART": None}
    assert fills["CHILE"]["buy_avg_price"] == 100.125   # not rounded to CLP's 0 decimals
    assert fills["PART"]["buy_avg_price"] == 2.0


@pytest.mark.parametrize("currencies", [("USD", "CLP"), ("MIXED", "MIXED")])
def test_one_symbol_in_several_currencies_has_no_average_price(currencies):
    events = [_fill("X", 10, 5.0, currencies[0]), _fill("X", 4, 900.0, currencies[1], side=2.0)]
    fill = _metrics(*events)["fills"]["by_symbol"]["value"]["X"]
    assert (fill["buy_avg_price"], fill["sell_avg_price"], fill["currency"]) == (None, None, None)
    assert fill["net_qty_from_fills"] == 6.0  # quantities are still valid
    assert "more than one currency" in _rows(_facts(*events), "Fills")["X bought"]


# ── Facts and warnings ───────────────────────────────────────────────────

def test_usd_amounts_are_labelled_usd():
    result = _facts(_pnl(309.37, "USD"), _fill("AAPL", 100, 350.1, "USD", 2.0), _position("AAPL", -100.0), STOP)
    assert _rows(result, "P&L")["Realized (USD)"] == "USD 309.37"
    assert "P&L is USD 309.37." in _warning(result, "pnl_excludes_open_position")["detail"]
    assert _rows(result, "Fills")["AAPL sold"] == "100 at 350.1000 USD average"


def test_each_currency_has_its_own_rows():
    rows = _rows(_facts(_pnl(0.0), _pnl(12345.4, "CLP"), _pnl(5.0, "USD"), _pnl(2.0, "USD")), "P&L")
    assert (rows["Realized (CLP)"], rows["Realized (USD)"]) == ("CLP 12,345", "USD 2.00")
    assert (rows["Realized drawdown (CLP)"], rows["Realized drawdown (USD)"]) == ("CLP 0", "USD 3.00")
    assert rows["Realized (no currency)"] == "0.00"
    assert "Realized" not in rows and len(rows) == 15


def test_older_runs_without_a_currency_show_plain_numbers():
    result = _facts(_pnl(309.37), _fill("AAPL", 1, 350.1))
    assert _rows(result, "P&L")["Realized"] == "309.37"
    assert _rows(result, "Fills")["AAPL bought"] == "1 at 350.1000 average"
    assert "USD" not in json.dumps(result)


def test_mixed_currencies_give_a_warning_and_are_never_shown():
    result = _facts(_pnl(10.0, "USD"), _pnl(987654.0, "MIXED"), _pnl(987654.0))
    assert "2 of 3" in _warning(result, "mixed_currency")["detail"]
    assert _warning(result, "mixed_currency")["severity"] == "warning"
    assert "987" not in json.dumps(result)
    assert _rows(result, "P&L")["Left out (mixed currencies)"] == "2 event(s)"
    assert _warning(_facts(_pnl(10.0, "USD")), "mixed_currency") is None


def test_only_mixed_pnl_shows_not_available():
    rows = _rows(_facts(_pnl(5.0, "MIXED")), "P&L")
    assert rows["Realized"].startswith("Not available") and "MIXED" in rows["Realized"]


TWO = [_fill("CHILE", 10, 5.0, "CLP"), _position("CHILE", 10.0), _fill("SPY", 1, 700.0, "USD")]


def test_open_position_warning_only_covers_the_open_currency():
    detail = _warning(
        _facts(_pnl(0.0), _pnl(900.0, "CLP"), _pnl(5.0, "USD"), *TWO, _position("SPY", 1.0),
               _fill("SPY", 1, 700.0, "USD", 2.0), _position("SPY", 0.0), STOP),
        "pnl_excludes_open_position")["detail"]
    assert "P&L is CLP 900." in detail and "USD" not in detail


def test_open_position_warning_checks_unrealized_pnl_for_each_currency():
    events = [_pnl(900.0, "CLP", unrealized=-50.0), _pnl(5.0, "USD"), *TWO, _position("SPY", 1.0), STOP]
    detail = _warning(_facts(*events), "pnl_excludes_open_position")["detail"]
    assert "P&L is USD 5.00." in detail and "CLP" not in detail


def test_open_position_with_an_unknown_currency_covers_every_labelled_currency():
    result = _facts(_pnl(0.0), _pnl(900.0, "CLP"), _pnl(5.0, "USD"), _fill("X", 1, 5.0), _position("X", 1.0), STOP)
    assert "P&L is CLP 900; USD 5.00." in _warning(result, "pnl_excludes_open_position")["detail"]


# ── /run-context and AI instructions ─────────────────────────────────────

@pytest.fixture
def saved_run(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "RUNS_DIR", tmp_path)

    def save_events(*events):
        async def build():
            main._db_path(SID).unlink(missing_ok=True)
            await main._init_strategy_db(SID, "# code", "nuam", "NUAM-TEST-1")
            async with main.aiosqlite.connect(main._db_path(SID)) as db:
                await db.executemany(
                    "INSERT INTO events (ts, event_type, raw) VALUES (?, ?, ?)",
                    [(i, t, json.dumps(raw)) for i, (t, raw) in enumerate(events)])
                await db.commit()

        asyncio.run(build())

    return save_events


EVENTS = [
    _pnl(0.0), _pnl(1000.0, "CLP", unrealized=-10.0), _pnl(700.0, "CLP"), _pnl(5.0, "USD"), _pnl(9.0, "MIXED"),
    ("order.fill", {"slippage": 0.25, "currency": "USD"}),
]


def test_run_context_has_values_for_each_currency_and_no_combined_ones(saved_run):
    saved_run(*EVENTS)
    body = TestClient(main.app).get(f"/strategies/{SID}/run-context").json()
    stats = body["stats"]
    assert stats["max_drawdown_by_currency"] == {"CLP": 300.0, "USD": 0.0, "unlabelled": 0.0}
    assert stats["max_total_drawdown_by_currency"] == {"CLP": 290.0, "USD": None, "unlabelled": None}
    assert stats["avg_slippage_by_currency"] == {"USD": 0.25}
    assert stats["pnl_events_excluded_mixed"] == 1
    for old in ("avg_slippage", "max_drawdown", "max_total_drawdown"):
        assert old not in stats
    assert set(body["metrics"]["pnl"]["by_currency"]["value"]) == {"CLP", "USD", "unlabelled"}


def test_both_ai_summaries_label_each_currency(saved_run):
    saved_run(*EVENTS)
    ctx = asyncio.run(main._build_run_context(SID))
    for build in (main._format_orientation_summary, main._format_context_for_llm):
        text = build(ctx).split("## Execution Stats")[1].split("\n\n")[0]
        assert "$" not in text
        assert "realized-P&L drawdown: CLP 300; USD 0.00; 0.00 (no currency) (recorded" in text
        assert "total-P&L drawdown: CLP 290; USD: not available; no currency: not available" in text
        assert "Avg slippage: 0.2500 USD" in text
        assert "P&L events left out (MIXED, or no currency after MIXED): 1" in text


def test_summaries_say_not_available_when_everything_is_mixed(saved_run):
    saved_run(_pnl(5.0, "MIXED"))
    text = main._format_orientation_summary(asyncio.run(main._build_run_context(SID)))
    assert "Max realized-P&L drawdown: not available" in text


def test_both_ai_routes_get_the_currency_rules(saved_run, monkeypatch):
    saved_run(*EVENTS)
    systems = []

    async def answer(model, system, *args, **kwargs):
        systems.append(system)
        yield "ok"

    async def analyze(strategy_id, model, system, user, stats):
        systems.append(system)
        yield "ok"

    monkeypatch.setattr(main, "_stream_text", answer)
    monkeypatch.setattr(main, "_stream_with_query_tool", analyze)
    client = TestClient(main.app)
    assert "ok" in client.post("/ask-run", json={"question": "q", "context": "CONTEXT"}).text
    assert "ok" in client.post("/analyze-execution", json={"strategy_id": SID, "question": "q"}).text

    assert len(systems) == 2
    for system in systems:
        for rule in ("Never convert, add, net", "Never use \"$\"", "Never guess a currency", "MIXED means",
                     "not its currency"):
            assert rule in system
    assert "CONTEXT" in systems[0]
    assert "use pnl.by_currency" in systems[1] and "pnl.excluded_mixed" in systems[1]


@pytest.mark.parametrize("kind", ["performance", "latency", "behavior"])
def test_presets_keep_currencies_separate(kind):
    text = (main.PROMPTS_DIR / main._ANALYSIS_PROMPTS[kind]["file"]).read_text()
    assert "Never convert or combine currencies" in text and "$" not in text


def test_no_assumed_dollars_in_unused_monitor_code():
    assert "$" not in (main.PROMPTS_DIR / "simulation_monitor.md").read_text()
    assert "$" not in agent._SUMMARY_SYSTEM_PROMPT
    assert "P&L: 5.00." in agent._default_summary({"realized_pnl": 5.0})
    assert "P&L: CLP 5." in agent._default_summary({"realized_pnl": 5.0, "currency": "CLP"})
