"""Order-safety checks, on their own and through the real submit workflow.
The orchestrator and AI are faked; nothing here sends a request."""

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
from environments import Environment  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from order_safety import (  # noqa: E402
    declares_max_loss, fixed_decimal_prices, market_rules, submit_problems, validator_errors,
)

ENV = {
    "usa": Environment("usa", "USA", "https://usa.invalid/api", "wss://x"),
    "nuam": Environment("nuam", "NUAM", "https://nuam.invalid/api", "wss://x"),
}


def _code(price='f"{px:.{p}f}"', params="max_loss: float = 1000.0", config=""):
    return f'''
class Config(LumitecStrategyConfig):
    max_loss: float = 1000.0
    {config}
class ConfigParams:
    {params}
class Demo(LumitecBaseStrategy):
    leg_schema = [{{"label": "Leg A", "side": None, "fixed_side": False}}]
    def go(self, px, p):
        return Price.from_str({price})
'''


GOOD = _code()
FIXED = _code('f"{px:.2f}"')


# ── Fixed price decimals ─────────────────────────────────────────────────

@pytest.mark.parametrize("call", [
    'Price.from_str(f"{px:.2f}")', 'Price.from_str(f"{px:.3f}")', 'Price.from_str(f"{px:.10F}")',
    'Price.from_str(f"{px:.0f}")', 'Price.from_str(f"{px + 1:,.2f}")', 'Price.from_str(f"{px:.{2}f}")',
    'Price.from_str(value=f"{px:.2f}")', 'objects.Price.from_str(f"{px:.2f}")',
    'Price.from_str(f"{px:.2f}" if up else f"{px:.{p}f}")', 'Price.from_str(f"{px:.2f}".strip())',
])
def test_fixed_decimals_are_found(call):
    assert fixed_decimal_prices(f"x = 1\ny = {call}\n") == [(2, f"y = {call}")]


def test_renamed_price_import_is_found():
    code = 'from nautilus_trader.model.objects import Price as Px\ny = Px.from_str(f"{x:.2f}")\n'
    assert [line for line, _ in fixed_decimal_prices(code)] == [2]


def test_every_line_is_reported():
    code = 'a = Price.from_str(f"{x:.2f}")\nb = 1\nc = Price.from_str(\n    f"{x:.4f}")\n'
    assert [line for line, _ in fixed_decimal_prices(code)] == [1, 4]


@pytest.mark.parametrize("call", [
    'Price.from_str(f"{px:.{p}f}")', 'Price.from_str(f"{px:.{quote.bid_price.precision}f}")',
    'Price.from_str(f"{px}")', 'log(f"{px:.2f}")', 'Quantity.from_str(f"{q:.0f}")',
    '# Price.from_str(f"{px:.2f}")', '"""Price.from_str(f"{px:.2f}")"""',
    # Known limits: these can't be detected
    "Price.from_str(str(round(px, 2)))", 'Price.from_str("{:.2f}".format(px))', "Price.from_str(text)",
])
def test_other_code_is_not_reported(call):
    assert fixed_decimal_prices(f"y = 1\n{call}\n") == []


@pytest.mark.parametrize("code,expected", [
    (GOOD, True),
    (_code(params="size: int = 1"), False),                  # only in Config
    ("class Other:\n    max_loss: float = 1.0\n", False),
    ("class ConfigParams:\n    # max_loss: float = 1.0\n    pass\n", False),
])
def test_max_loss_must_be_in_config_params(code, expected):
    assert declares_max_loss(code) is expected


# ── NUAM checks ──────────────────────────────────────────────────────────

def _request(**changes):
    return {
        "code": GOOD, "legs": [{"leg_id": "A", "symbol": "CALICHERAA"}, {"leg_id": "B", "symbol": "AGUAS-A"}],
        "strategy_params": {"max_loss": 500000},
        "start_time": "2026-12-01T12:30:00Z", "end_time": "2026-12-01T16:00:00-03:00",
        "max_loss_confirmation": {"amount": 500000, "currency": "CLP", "symbols": ["CALICHERAA", "AGUAS-A"]},
        **changes,
    }


def _confirm(**changes):
    return {**_request()["max_loss_confirmation"], **changes}


@pytest.mark.parametrize("currency", ["CLP", "USD"])
def test_complete_nuam_request_is_allowed(currency):
    assert submit_problems("nuam", **_request(max_loss_confirmation=_confirm(currency=currency))) == []


@pytest.mark.parametrize("changes,message", [
    ({"legs": []}, "at least one leg"),
    ({"code": FIXED}, 'fixed number of price decimals: return Price.from_str(f"{px:.2f}")'),
    ({"code": _code(params="size: int = 1")}, "no max_loss setting"),
    ({"code": "def broken(:"}, "can't be checked (line 1)"),
    ({"start_time": ""}, "Enter a start time"),
    ({"start_time": None}, "Enter a start time"),
    ({"end_time": ""}, "Enter an end time"),
    ({"start_time": "2026-12-01T09:30:00"}, "with a time zone"),
    ({"end_time": "16:00"}, "full date and time"),
    ({"end_time": "2026-12-01"}, "with a time zone"),
    ({"end_time": "2026-12-01T12:30:00Z"}, "after the start"),
    ({"end_time": "2026-12-01T09:00:00-03:00"}, "after the start"),   # 12:00 UTC
    ({"strategy_params": {}}, "Enter max_loss"),
    ({"strategy_params": None}, "Enter max_loss"),
    ({"max_loss_confirmation": None}, "Confirm the max_loss amount"),
    ({"max_loss_confirmation": True}, "Confirm the max_loss amount"),
    ({"max_loss_confirmation": _confirm(currency="EUR")}, "CLP or USD"),
    ({"max_loss_confirmation": _confirm(currency=None)}, "CLP or USD"),
    ({"max_loss_confirmation": _confirm(amount=1000)}, "changed after"),
    ({"max_loss_confirmation": _confirm(amount="500000")}, "changed after"),
    ({"max_loss_confirmation": _confirm(symbols=["CALICHERAA"])}, "symbols changed"),
    ({"max_loss_confirmation": _confirm(symbols=["AGUAS-A", "CALICHERAA"])}, "symbols changed"),
    ({"max_loss_confirmation": {"amount": 500000, "currency": "CLP"}}, "symbols changed"),
])
def test_nuam_problems_are_reported_and_usa_is_not_blocked(changes, message):
    problems = submit_problems("nuam", **_request(**changes))
    assert message in "\n".join(problems), problems
    assert submit_problems("usa", **_request(**changes)) == []


@pytest.mark.parametrize("amount", [0, -1, True, "500", "", None, float("nan"), float("inf")])
def test_max_loss_must_be_a_number_above_zero(amount):
    problems = submit_problems("nuam", **_request(
        strategy_params={"max_loss": amount}, max_loss_confirmation=_confirm(amount=amount)))
    assert problems == ["max_loss must be a number above 0."]


def test_unconfirmed_generated_default_is_not_enough():
    default = float(agent._GENERATION_RISK_FIELD_DEFAULTS["max_loss"].split("=")[1])
    problems = submit_problems("nuam", **_request(
        strategy_params={"max_loss": default}, max_loss_confirmation=None))
    assert problems == ["Confirm the max_loss amount and currency before submitting."]


# ── Validator errors ─────────────────────────────────────────────────────

ERROR = {"code": "missing_method", "message": "on_stop is missing", "phase": "structure"}


@pytest.mark.parametrize("phase", ["syntax", "security", "structure", "risk", "runtime"])
def test_validator_errors_are_recognized(phase):
    errors = [{**ERROR, "phase": phase, "line": 3, "col": None, "detail": None}]
    assert validator_errors({"message": "failed", "errors": errors}) == errors


@pytest.mark.parametrize("detail", [
    None, "Supervisor NUAM-TEST-1: legs use different currencies", [], {}, [ERROR],
    {"message": "x"}, {"errors": []}, {"errors": None}, {"errors": "bad"}, {"errors": {}},
    {"errors": ["text"]}, {"errors": [{}]}, {"errors": [{**ERROR, "message": ""}]},
    {"errors": [{**ERROR, "code": 5}]}, {"errors": [{**ERROR, "phase": "currency"}]},
    {"errors": [{"message": "m", "phase": "risk"}]}, {"errors": [{**ERROR, "phase": ["risk"]}]},
    {"errors": [ERROR, "one bad item"]},
    {"errors": [{"loc": ["body", "legs"], "msg": "x", "type": "missing"}]},
])
def test_anything_else_is_not_a_validator_rejection(detail):
    assert validator_errors(detail) == []


# ── Through the real workflow ────────────────────────────────────────────

@pytest.fixture
def flow(monkeypatch):
    """Real submit workflow with a fake orchestrator and fake AI."""
    state = types.SimpleNamespace(sent=[], ai=[], responses=[(200, {"status": "success"})], fixed=GOOD)

    async def objective(code, auth_header=""):
        return "SIGNAL_DRIVEN"

    async def complete(model, system, user, json_mode=False):
        state.ai.append((system, user))
        return state.fixed

    class Response:
        def __init__(self, status, body):
            self.status_code, self._body = status, body
            self.text = body if isinstance(body, str) else json.dumps(body)

        def json(self):
            if isinstance(self._body, str):
                raise ValueError("not JSON")
            return self._body

    class Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None, headers=None, timeout=None):
            state.sent.append((url, json))
            return Response(*state.responses[min(len(state.sent), len(state.responses)) - 1])

    monkeypatch.setattr(agent, "_preview_objective", objective)
    monkeypatch.setattr(agent, "_complete", complete)
    monkeypatch.setattr(agent.httpx, "AsyncClient", Client)

    def run(environment="nuam", **changes):
        request = _request(**changes)

        async def go():
            return [e async for e in agent.run_resubmit_workflow(
                account_id="ACC", trader_id="T", supervisor_id="SUP", auth_header="",
                environment=ENV[environment], **request)]

        state.events = asyncio.run(go())
        assert not [e for e in state.events if e["type"] == "error"], state.events
        return state.events

    state.run = run
    state.text = lambda: "".join(e.get("delta", "") for e in state.events)
    state.submitted = lambda: any(e["type"] == "strategy_submitted" for e in state.events)
    return state


def _rejected(detail):
    return (422, {"detail": detail})


def test_allowed_request_is_sent_without_the_confirmation(flow):
    flow.run()
    assert flow.submitted()
    ((url, body),) = flow.sent
    assert url.startswith("https://nuam.invalid/")
    assert "confirm" not in json.dumps(body)
    assert [leg["symbol"] for leg in body["legs"]] == ["CALICHERAA", "AGUAS-A"]
    assert body["strategy_params"] == {"max_loss": 500000}
    assert (body["start_time"], body["end_time"]) == ("2026-12-01T12:30:00Z", "2026-12-01T16:00:00-03:00")


@pytest.mark.parametrize("changes", [
    {"code": FIXED}, {"start_time": None}, {"end_time": None}, {"strategy_params": {}},
    {"max_loss_confirmation": None}, {"code": _code(params="size: int = 1")},
    {"legs": [{"leg_id": "A", "symbol": " "}]}, {"legs": []},
])
def test_blocked_request_is_never_sent_announced_or_rewritten(flow, changes):
    flow.run(**changes)
    assert flow.sent == [] and flow.ai == []
    # No submit_strategy event, so no run record or event stream either
    assert not any(e["type"] == "tool_call" for e in flow.events)
    assert next(e for e in flow.events if e.get("id") == "submit_gate")["failed"]


def test_blocked_price_shows_its_line(flow):
    flow.run(code=FIXED)
    line = FIXED.splitlines().index('        return Price.from_str(f"{px:.2f}")') + 1
    assert f"Line {line} uses a fixed number" in flow.text() and "Fix Code" in flow.text()


def test_usa_keeps_its_current_behavior(flow):
    flow.run("usa", code=FIXED, start_time=None, end_time=None, strategy_params={}, max_loss_confirmation=None)
    assert flow.submitted()
    body = flow.sent[0][1]
    assert body["start_time"] and body["end_time"]
    start, end = (agent.datetime.fromisoformat(body[k]) for k in ("start_time", "end_time"))
    assert (end - start).total_seconds() == 6.5 * 3600  # NYSE session


@pytest.mark.parametrize("environment", ["usa", "nuam"])
def test_validator_errors_allow_one_rewrite_and_retry(flow, environment):
    flow.responses = [_rejected({"errors": [ERROR]}), (200, {"status": "success"})]
    flow.run(environment)
    assert flow.submitted() and len(flow.sent) == 2 and len(flow.ai) == 1
    assert "on_stop is missing" in flow.ai[0][1]


@pytest.mark.parametrize("rewrite,message", [
    (FIXED, "fixed number"), (_code(params="size: int = 1"), "no max_loss setting"),
    (GOOD + "def broken(:\n", "can't be checked"),
])
def test_nuam_checks_run_again_after_an_ai_rewrite(flow, rewrite, message):
    flow.responses = [_rejected({"errors": [ERROR]}), (200, {"status": "success"})]
    flow.fixed = rewrite
    flow.run()
    assert len(flow.sent) == 1 and not flow.submitted()
    assert "after the AI rewrite" in flow.text() and message in flow.text()


def test_usa_does_not_block_fixed_decimals_after_a_rewrite(flow):
    flow.responses = [_rejected({"errors": [ERROR]}), (200, {"status": "success"})]
    flow.fixed = FIXED
    flow.run("usa")
    assert flow.submitted() and len(flow.sent) == 2


@pytest.mark.parametrize("environment", ["usa", "nuam"])
@pytest.mark.parametrize("response,shown", [
    (_rejected("account_id and trader_id are required"), "account_id and trader_id"),
    (_rejected("Supervisor NUAM-TEST-1: legs use different currencies"), "different currencies"),
    (_rejected({"message": "failed", "errors": []}), "failed"),
    (_rejected({"errors": [{"msg": "unknown format"}]}), "unknown format"),
    (_rejected([{"loc": ["body"], "msg": "field required"}]), "field required"),
    ((422, "plain text reply"), "plain text reply"),
    ((422, {"message": "no detail"}), "no detail"),
])
def test_any_other_422_is_shown_with_no_rewrite_or_retry(flow, environment, response, shown):
    flow.responses = [response]
    flow.run(environment)
    assert len(flow.sent) == 1 and flow.ai == [] and not flow.submitted()
    assert shown in flow.text() and "wasn't retried" in flow.text()
    assert not any(e.get("name") == "validate_strategy" and e["type"] == "tool_call" for e in flow.events)


# ── AI requests ──────────────────────────────────────────────────────────

def test_market_rules_are_only_added_for_nuam():
    rules = market_rules("nuam")
    for text in ("CLP or USD", "same currency", "US symbols", "US trading hours", "Never assume dollars",
                 "quote.bid_price.precision", "do not order"):
        assert text in rules
    assert market_rules("usa") == ""


def _generate(monkeypatch, environment, **kwargs):
    """Run the generation workflow; returns the (system, user) of each AI call."""
    calls, replies = [], list(kwargs.pop("replies"))

    async def stream(model, system, user, **options):
        calls.append((system, user))
        yield f"```python\n{replies.pop(0)}\n```"

    async def complete(model, system, user, json_mode=False):
        calls.append((system, user))
        return GOOD

    async def objective(code, auth_header=""):
        return "SIGNAL_DRIVEN"

    monkeypatch.setattr(agent, "_stream_text", stream)
    monkeypatch.setattr(agent, "_complete", complete)
    monkeypatch.setattr(agent, "_preview_objective", objective)
    for name, value in kwargs.pop("patch", {}).items():
        monkeypatch.setattr(agent, name, value)

    async def go():
        return [e async for e in agent.run_strategy_workflow(environment=ENV[environment], **kwargs)]

    return calls, asyncio.run(go())


@pytest.mark.parametrize("environment", ["usa", "nuam"])
@pytest.mark.parametrize("case", ["generate", "fix code", "scaffold repair", "local fix"])
def test_every_ai_code_request_gets_the_rules_in_its_user_message(monkeypatch, environment, case):
    options = {"intent": "INTENT", "replies": [GOOD, GOOD], "patch": {"_generation_scaffold_issues": lambda code: []}}
    expected = 1
    if case == "fix code":
        options["existing_code"] = GOOD
    elif case == "scaffold repair":
        issues = [["missing header"], []]
        options["patch"]["_generation_scaffold_issues"] = lambda code: issues.pop(0)
        expected = 2
    elif case == "local fix":
        errors = [["bad"], []]
        options["patch"]["_check_market_data_lifecycle"] = lambda code: errors.pop(0) if errors else []
        expected = 2
    calls, events = _generate(monkeypatch, environment, **options)

    assert len(calls) == expected, events
    for system, user in calls:
        assert ("MARKET RULES" in user) is (environment == "nuam")
        assert "MARKET RULES" not in system  # system prompts stay shared
    assert next(e for e in events if e["type"] == "params_ready")["class_name"] == "Demo"


def test_submit_fix_gets_the_rules_in_its_user_message(flow):
    flow.responses = [_rejected({"errors": [ERROR]}), (200, {"status": "success"})]
    flow.run("nuam")
    system, user = flow.ai[0]
    assert "MARKET RULES" in user and "MARKET RULES" not in system


# ── Form defaults ────────────────────────────────────────────────────────

@pytest.fixture
def client(monkeypatch):
    async def objective(code, auth_header=""):
        return "SIGNAL_DRIVEN"

    monkeypatch.setattr(agent, "_preview_objective", objective)
    monkeypatch.setenv("NUAM_ORCHESTRATOR_URL", "https://nuam.invalid")
    monkeypatch.setenv("NUAM_SSE_GATEWAY_URL", "wss://nuam.invalid")
    return TestClient(main.app)


def test_form_defaults_depend_on_the_environment(client):
    code = _code(config='symbol: str = "AAPL"')

    def parsed(environment):
        body = client.post("/parse-strategy", json={"code": code, "environment": environment}).json()
        return [leg["symbol"] for leg in body["legs"]], {p["name"]: p["value"] for p in body["params"]}

    assert parsed("usa") == (["AAPL"], {"max_loss": 1000.0})
    assert parsed("nuam") == ([""], {"max_loss": ""})


@pytest.mark.parametrize("path,body", [("/parse-strategy", {"code": GOOD}), ("/run-strategy", {"intent": "x"})])
def test_metadata_routes_need_an_available_environment(client, monkeypatch, path, body):
    def workflow(**kwargs):
        raise AssertionError("must not start")

    monkeypatch.setattr(main, "run_strategy_workflow", workflow)
    assert client.post(path, json=body).status_code == 422
    assert client.post(path, json={**body, "environment": "spain"}).status_code == 422
    monkeypatch.delenv("NUAM_ORCHESTRATOR_URL")
    assert client.post(path, json={**body, "environment": "nuam"}).status_code == 422


# ── Prompts ──────────────────────────────────────────────────────────────

PROMPTS = Path(agent.__file__).parent / "prompts"
CODE_PROMPTS = ["constraints.md", "validation_loop.md", "strategy_generation.md", "strategy_structure.md"]


@pytest.mark.parametrize("name", CODE_PROMPTS)
def test_code_prompts_use_the_quotes_precision(name):
    text = (PROMPTS / name).read_text()
    assert "bid_price.precision" in text
    assert "are `decimal.Decimal`" not in text


def test_prompt_examples_marked_correct_would_pass_the_price_check():
    blocks = [
        block.split("```")[0]
        for name in CODE_PROMPTS for block in (PROMPTS / name).read_text().split("```python\n")[1:]
    ]
    checked = 0
    for block in blocks:
        good = block.split("# WRONG")[0]
        if "Price.from_str" not in good:
            continue
        checked += 1
        assert ":.2f" not in good and "{precision}f" in good and "quote is None" in good
    assert checked >= 2


def test_rules_against_symbol_settings_are_kept():
    assert "Never add a `symbol`" in (PROMPTS / "strategy_structure.md").read_text()
    assert "never add a symbol field" in (PROMPTS / "strategy_generation.md").read_text()
