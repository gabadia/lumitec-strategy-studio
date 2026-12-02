"""
_extract_metadata's 'objective' field must come from strategy_server's
POST /strategies/preview (the same Validator-backed extraction publish uses),
not a locally re-implemented regex. This is regression coverage for that:
the old regex (`objective\\s*=\\s*StrategyObjective\\.(\\w+)`) missed annotated
declarations entirely and silently defaulted to "SIGNAL_DRIVEN" on any miss —
a specific, plausible-looking wrong answer with no signal it was a guess.
"""

import asyncio
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

if "anthropic" not in sys.modules:
    anthropic_stub = types.ModuleType("anthropic")

    class AsyncAnthropic:
        def __init__(self, *args, **kwargs):
            pass

    anthropic_stub.AsyncAnthropic = AsyncAnthropic
    sys.modules["anthropic"] = anthropic_stub

import agent  # noqa: E402


class _FakeResponse:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body

    def json(self):
        return self._body


class _FakeAsyncClient:
    """Captures the single POST _preview_objective makes and returns a canned reply."""

    captured: dict = {}
    reply = _FakeResponse(200, {"objective": "SIGNAL_DRIVEN"})
    raise_exc: Exception | None = None

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, json=None, headers=None):
        _FakeAsyncClient.captured = {"url": url, "json": json, "headers": headers}
        if _FakeAsyncClient.raise_exc:
            raise _FakeAsyncClient.raise_exc
        return _FakeAsyncClient.reply


def _install(monkeypatch, *, reply=None, raise_exc=None):
    monkeypatch.setattr(agent, "httpx", agent.httpx)  # sanity — module stays the real httpx
    monkeypatch.setattr(agent.httpx, "AsyncClient", _FakeAsyncClient)
    _FakeAsyncClient.captured = {}
    _FakeAsyncClient.reply = reply or _FakeResponse(200, {"objective": "SIGNAL_DRIVEN"})
    _FakeAsyncClient.raise_exc = raise_exc


ANNOTATED_CODE = """
class Probe(LumitecBaseStrategy):
    objective: StrategyObjective = StrategyObjective.TARGET_QTY
"""


def test_preview_objective_returns_bare_value_and_forwards_code(monkeypatch):
    _install(monkeypatch, reply=_FakeResponse(200, {"objective": "TARGET_QTY"}))

    result = asyncio.run(agent._preview_objective(ANNOTATED_CODE, auth_header="Bearer tok-123"))

    assert result == "TARGET_QTY"
    assert "StrategyObjective." not in result
    assert _FakeAsyncClient.captured["json"] == {"code": ANNOTATED_CODE}
    assert _FakeAsyncClient.captured["headers"] == {"Authorization": "Bearer tok-123"}
    assert _FakeAsyncClient.captured["url"].endswith("/strategies/preview")


def test_preview_objective_returns_none_on_non_200(monkeypatch):
    _install(monkeypatch, reply=_FakeResponse(422, {"detail": "syntax error"}))

    result = asyncio.run(agent._preview_objective("not valid python(", auth_header=""))

    assert result is None


def test_preview_objective_returns_none_on_network_error(monkeypatch):
    _install(monkeypatch, raise_exc=ConnectionError("strategy_server unreachable"))

    result = asyncio.run(agent._preview_objective(ANNOTATED_CODE, auth_header=""))

    assert result is None


def test_preview_objective_omits_auth_header_when_absent(monkeypatch):
    _install(monkeypatch)

    asyncio.run(agent._preview_objective(ANNOTATED_CODE, auth_header=""))

    assert _FakeAsyncClient.captured["headers"] == {}


def test_extract_metadata_uses_preview_result_not_regex(monkeypatch):
    # Annotated declaration — the old regex would have missed this and
    # silently defaulted to "SIGNAL_DRIVEN". The mocked preview endpoint
    # reports the correct value regardless of source style, since real
    # resolution now happens server-side.
    _install(monkeypatch, reply=_FakeResponse(200, {"objective": "TARGET_QTY"}))

    metadata = asyncio.run(agent._extract_metadata(ANNOTATED_CODE, "usa"))

    assert metadata["objective"] == "TARGET_QTY"
    assert metadata["class_name"] == "Probe"


def test_extract_metadata_objective_is_none_not_fabricated_on_failure(monkeypatch):
    _install(monkeypatch, reply=_FakeResponse(500, {}))

    metadata = asyncio.run(agent._extract_metadata(ANNOTATED_CODE, "usa"))

    # Must NOT silently become "SIGNAL_DRIVEN" (the old regex's fallback).
    assert metadata["objective"] is None
