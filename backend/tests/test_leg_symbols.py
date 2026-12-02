"""LEGS symbols are never guessed, and a blank one can never be submitted.
Removing an unused symbol param would have made the form pick LOG from "CHANGE LOG"."""

import asyncio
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
from environments import Environment  # noqa: E402

ONE = 'leg_schema = [{"label": "Leg A", "side": None, "fixed_side": False}]'
TWO = 'leg_schema = [{"label": "A", "side": None}, {"label": "B", "side": None}]'


def _code(schema=ONE, config="", params=""):
    return f'''"""CHANGE LOG: TWAP and MTM notes"""
class Config(LumitecStrategyConfig):
    size: int = 1
    {config}
class ConfigParams:
    size: int = 1
    {params}
class Demo(LumitecBaseStrategy):
    {schema}
    x = "OPEN"
'''


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    async def objective(code, auth_header=""):
        return "SIGNAL_DRIVEN"

    class NoClient:
        def __init__(self, *a, **k):
            raise AssertionError("must not make a request")

    monkeypatch.setattr(agent, "_preview_objective", objective)
    monkeypatch.setattr(agent.httpx, "AsyncClient", NoClient)


def _symbols(code):
    return [leg["symbol"] for leg in asyncio.run(agent._parse_submission(code, "usa"))["legs"]]


def test_symbol_is_blank_not_guessed_from_other_text():
    assert _symbols(_code()) == [""]
    assert _symbols(_code(schema="")) == [""]
    assert _symbols("not python ( LOG") == [""]


def test_declared_symbol_is_used_for_a_single_leg():
    line = 'symbol: str = "msft"'
    assert _symbols(_code(config=line, params=line)) == ["MSFT"]
    assert _symbols(_code(params=line)) == ["MSFT"]


def test_ambiguous_symbols_are_left_blank():
    msft, aapl = 'symbol: str = "MSFT"', 'symbol: str = "AAPL"'
    assert _symbols(_code(config=msft, params=aapl)) == [""]
    assert _symbols(_code(schema=TWO, config=msft, params=msft)) == ["", ""]
    assert _symbols(_code(params="symbol: str = DEFAULT")) == [""]


@pytest.mark.parametrize("symbol", ["", "   ", None])
def test_blank_symbol_is_never_submitted(symbol):
    async def go():
        return [e async for e in agent.run_resubmit_workflow(
            code=_code(), strategy_params={}, account_id="A", trader_id="T", supervisor_id="S", auth_header="",
            environment=Environment("usa", "USA", "http://unused.invalid", "ws://unused.invalid"),
            legs=[{"leg_id": "A", "symbol": "AAPL"}, {"leg_id": "B", "symbol": symbol}])]

    events = asyncio.run(go())
    gate = next(e for e in events if e.get("id") == "submit_gate")
    assert gate["failed"] and "LEGS for: B." in gate["content"]
    assert not any(e["type"] in ("strategy_submitted", "tool_call", "error") for e in events)
