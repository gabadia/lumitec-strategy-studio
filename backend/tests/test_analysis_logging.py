"""/analyze-execution logs one numbers-only line per call (both providers),
without changing what the model is sent or what the user sees."""

import asyncio
import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace as NS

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
from fastapi.testclient import TestClient  # noqa: E402

SID = "Test-12345678-USA_001"
SECRET = "SECRET_MARKER"


def _claude(*blocks, stop="end_turn", cache_read=0, cache_write=None):
    return NS(content=list(blocks), stop_reason=stop, usage=NS(
        input_tokens=100, output_tokens=10,
        cache_read_input_tokens=cache_read, cache_creation_input_tokens=cache_write))


def _text(t):
    return NS(type="text", text=t)


def _tool(sql):
    return NS(type="tool_use", id="t1", name="query_events", input={"sql": sql})


def _gpt(content=None, sql=None, cached=40):
    calls = [NS(id="c1", function=NS(name="query_events", arguments=json.dumps({"sql": sql})))] if sql else None
    return NS(
        choices=[NS(message=NS(content=content, tool_calls=calls), finish_reason="tool_calls" if sql else "stop")],
        usage=NS(prompt_tokens=100, completion_tokens=10, prompt_tokens_details=NS(cached_tokens=cached)))


def _fake_create(responses):
    calls = []

    async def create(**kwargs):
        calls.append(kwargs)
        r = responses[min(len(calls) - 1, len(responses) - 1)]
        if isinstance(r, Exception):
            raise r
        return r

    return create, calls


@pytest.fixture
def run_db(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "RUNS_DIR", tmp_path)

    async def build():
        await main._init_strategy_db(SID, f"# {SECRET}", "usa", "USA-1")
        async with main.aiosqlite.connect(main._db_path(SID)) as db:
            await db.executemany(
                "INSERT INTO events (ts, event_type, raw) VALUES (?, ?, ?)",
                [(i, "order.fill", "{}") for i in range(201)])
            await db.commit()

    asyncio.run(build())


def _use_claude(monkeypatch, responses):
    create, calls = _fake_create(responses)
    monkeypatch.setattr(main, "_provider", lambda m: "anthropic")
    monkeypatch.setattr(main, "_anthropic", NS(messages=NS(create=create)))
    return calls


def _analyze(capsys, question=f"q {SECRET}", **extra):
    resp = TestClient(main.app).post(
        "/analyze-execution", json={"strategy_id": SID, "question": question, "model": "m", **extra})
    out = capsys.readouterr().out
    lines = [ln for ln in out.splitlines() if ln.startswith("[analysis] ")]
    assert len(lines) == 1
    assert SECRET not in lines[0]
    return resp.text, json.loads(lines[0][len("[analysis] "):])


def test_claude_counts_rounds_queries_tokens_and_truncation(run_db, monkeypatch, capsys):
    calls = _use_claude(monkeypatch, [
        _claude(_tool("SELECT id FROM events"), _tool("SELECT nope FROM events"), stop="tool_use", cache_write=7),
        _claude(_text("answer"), cache_read=5),
    ])
    body, log = _analyze(capsys, history=[{"role": "user", "content": SECRET}])

    assert "answer" in body and '"type": "done"' in body
    assert len(calls) == 2
    assert log["status"] == "ok" and log["kind"] == "custom" and log["history_messages"] == 1
    assert (log["model_calls"], log["query_rounds"], log["queries"]) == (2, 1, 2)
    assert (log["query_errors"], log["truncated_results"]) == (1, 1)
    assert (log["input_tokens"], log["output_tokens"]) == (200, 20)
    assert (log["cache_read_tokens"], log["cache_write_tokens"]) == (5, 7)
    assert log["last_stop_reason"] == "end_turn" and log["hit_round_limit"] is False


def test_claude_round_limit_is_logged_and_final_call_counted(run_db, monkeypatch, capsys):
    tool = _claude(_tool("SELECT COUNT(*) FROM events"), stop="tool_use")
    calls = _use_claude(monkeypatch, [tool] * 20 + [_claude(_text("final answer"))])
    body, log = _analyze(capsys)

    assert "final answer" in body
    assert len(calls) == log["model_calls"] == 21
    assert log["query_rounds"] == log["queries"] == 20
    assert log["hit_round_limit"] is True


def test_openai_usage_is_normalized(run_db, monkeypatch, capsys):
    create, _ = _fake_create([_gpt(sql="SELECT COUNT(*) FROM events"), _gpt(content="answer")])
    monkeypatch.setattr(main, "_provider", lambda m: "openai")
    monkeypatch.setattr(main, "_openai", NS(chat=NS(completions=NS(create=create))))
    body, log = _analyze(capsys)

    assert "answer" in body
    assert (log["model_calls"], log["query_rounds"], log["queries"]) == (2, 1, 1)
    # prompt_tokens (100) includes the 40 cached tokens on each call
    assert (log["input_tokens"], log["cache_read_tokens"], log["output_tokens"]) == (120, 80, 20)
    assert log["last_stop_reason"] == "stop"


def test_model_error_is_logged_without_its_message(run_db, monkeypatch, capsys):
    _use_claude(monkeypatch, [RuntimeError(f"boom {SECRET}")])
    body, log = _analyze(capsys)

    assert "boom" in body  # the user still sees the error
    assert log["status"] == "error" and log["model_calls"] == 0


def test_client_disconnect_is_logged_as_cancelled(run_db, monkeypatch, capsys):
    _use_claude(monkeypatch, [_claude(_text("one"), _text("two"))])

    async def go():
        resp = await main.analyze_execution(
            main.AnalyzeExecutionRequest(strategy_id=SID, question="q", model="m"))
        it = resp.body_iterator
        await it.__anext__()
        try:
            await it.aclose()
        except RuntimeError:
            pass  # existing behavior: the generator yields "done" while closing

    asyncio.run(go())
    out = capsys.readouterr().out
    assert '"status": "cancelled"' in out


@pytest.mark.parametrize("kind", ["performance", "latency", "behavior"])
def test_preset_questions_are_labelled(kind):
    text = (main.PROMPTS_DIR / main._ANALYSIS_PROMPTS[kind]["file"]).read_text()
    assert main._analysis_kind(text) == kind


@pytest.mark.parametrize("reason", ["max_tokens", "model_context_window_exceeded"])
def test_cut_off_claude_answer_warns_and_is_logged_incomplete(run_db, monkeypatch, capsys, reason):
    _use_claude(monkeypatch, [_claude(_text("partial"), stop=reason)])
    body, log = _analyze(capsys)

    assert body.index("partial") < body.index("cut off") < body.index('"type": "done"')
    assert log["status"] == "incomplete"


def test_cut_off_with_no_visible_text_still_warns(run_db, monkeypatch, capsys):
    _use_claude(monkeypatch, [_claude(stop="max_tokens")])
    body, log = _analyze(capsys)
    assert "cut off" in body and log["status"] == "incomplete"


def test_cut_off_final_answer_after_round_limit_warns(run_db, monkeypatch, capsys):
    tool = _claude(_tool("SELECT COUNT(*) FROM events"), stop="tool_use")
    _use_claude(monkeypatch, [tool] * 20 + [_claude(_text("partial"), stop="max_tokens")])
    body, log = _analyze(capsys)
    assert "cut off" in body and log["status"] == "incomplete" and log["hit_round_limit"] is True


def test_cut_off_openai_answer_warns(run_db, monkeypatch, capsys):
    resp = _gpt(content="partial")
    resp.choices[0].finish_reason = "length"
    create, _ = _fake_create([resp])
    monkeypatch.setattr(main, "_provider", lambda m: "openai")
    monkeypatch.setattr(main, "_openai", NS(chat=NS(completions=NS(create=create))))
    body, log = _analyze(capsys)
    assert "cut off" in body and log["status"] == "incomplete"


def test_complete_answer_has_no_warning(run_db, monkeypatch, capsys):
    _use_claude(monkeypatch, [_claude(_text("answer"))])
    body, log = _analyze(capsys)
    assert "cut off" not in body and log["status"] == "ok"


def test_model_gets_metrics_and_is_told_to_use_them(run_db, monkeypatch, capsys):
    calls = _use_claude(monkeypatch, [_claude(_text("answer"))])
    _analyze(capsys)
    system = calls[0]["system"]
    assert "Use them as given" in system and "not_available" in system
    assert "Never subtract one from the other" in system
    metrics = system.split("## Computed Metrics (JSON)\n")[1].split("\n\n")[0]
    assert json.loads(metrics)["fills"]["events"]["value"] == 201


BAD = "SELECT nope FROM events"
GOOD = "SELECT COUNT(*) FROM events"


def test_claude_stops_after_repeated_failed_queries(run_db, monkeypatch, capsys):
    bad = _claude(_tool(BAD), stop="tool_use")
    calls = _use_claude(monkeypatch, [bad] * 4 + [_claude(_text("final answer"))])
    body, log = _analyze(capsys)

    assert len(calls) == log["model_calls"] == 5
    assert log["query_errors"] == 4 and log["stopped_on_query_errors"] is True
    assert log["hit_round_limit"] is False and log["status"] == "ok"
    assert body.index("queries in a row failed") < body.index("final answer")
    assert "tools" not in calls[-1]
    assert "Don't guess" in calls[-1]["messages"][-1]["content"]
    # every tool call must have its result before the final request
    assert calls[-1]["messages"][-2]["content"][0]["type"] == "tool_result"


def test_a_successful_query_resets_the_failure_count(run_db, monkeypatch, capsys):
    bad = _claude(_tool(BAD), _tool(BAD), _tool(BAD), stop="tool_use")
    good = _claude(_tool(GOOD), stop="tool_use")
    _use_claude(monkeypatch, [bad, good, bad, _claude(_text("answer"))])
    _, log = _analyze(capsys)
    assert log["query_errors"] == 6 and log["stopped_on_query_errors"] is False


def test_a_round_that_ends_with_a_successful_query_continues(run_db, monkeypatch, capsys):
    mixed = _claude(*[_tool(BAD)] * 5, _tool(GOOD), stop="tool_use")
    _use_claude(monkeypatch, [mixed, _claude(_text("answer"))])
    _, log = _analyze(capsys)
    assert log["query_errors"] == 5 and log["stopped_on_query_errors"] is False


def test_openai_stops_after_repeated_failed_queries(run_db, monkeypatch, capsys):
    create, calls = _fake_create([_gpt(sql=BAD)] * 4 + [_gpt(content="final answer")])
    monkeypatch.setattr(main, "_provider", lambda m: "openai")
    monkeypatch.setattr(main, "_openai", NS(chat=NS(completions=NS(create=create))))
    body, log = _analyze(capsys)

    assert len(calls) == log["model_calls"] == 5
    assert log["stopped_on_query_errors"] is True and "final answer" in body
    assert "tools" not in calls[-1]


def test_cut_off_answer_after_failed_queries_is_still_flagged(run_db, monkeypatch, capsys):
    bad = _claude(_tool(BAD), stop="tool_use")
    _use_claude(monkeypatch, [bad] * 4 + [_claude(_text("partial"), stop="max_tokens")])
    body, log = _analyze(capsys)
    assert log["status"] == "incomplete" and "cut off" in body


def test_model_is_told_which_position_to_use(run_db, monkeypatch, capsys):
    calls = _use_claude(monkeypatch, [_claude(_text("answer"))])
    _analyze(capsys)
    assert "use position.latest_net_qty" in calls[0]["system"]
