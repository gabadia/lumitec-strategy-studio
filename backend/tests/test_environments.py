"""Every orchestrator call goes to the environment it names, as that
environment's identity, and never falls back to USA. Nothing here makes a
real request."""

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

import auth  # noqa: E402
import main  # noqa: E402
from auth import Claims  # noqa: E402
from environments import available_environments, get_environment  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

USA_ID = {"account_id": "USA_001", "trader_id": "MEMO-DESK", "supervisor_ids": ["USA-1", "SPAIN-1"]}
NUAM_ID = {"account_id": "NUAM_001", "trader_id": "MEMO-DESK", "supervisor_ids": ["NUAM-TEST-1"]}
USERS = {
    "both@x.com": {"usa": USA_ID, "nuam": NUAM_ID},
    "nuam@x.com": {"nuam": NUAM_ID},
    "flat@x.com": USA_ID,
}
URLS = {
    "ORCHESTRATOR_URL": "https://usa.invalid/api/",
    "SSE_GATEWAY_URL": "wss://events-usa.invalid/",
    "NUAM_ORCHESTRATOR_URL": "https://nuam.invalid/api",
    "NUAM_SSE_GATEWAY_URL": "wss://events-nuam.invalid/",
}
SUPERVISOR = {"usa": "USA-1", "nuam": "NUAM-TEST-1"}
SID = "Demo-12345678-X"

ROUTES = [
    ("POST", "/stop"), ("POST", "/pause"), ("POST", "/resume"),
    ("PATCH", "/params"), ("GET", "/logs"), ("GET", ""),
]


def _path(suffix):
    return f"/strategies/{SID}" + (suffix or "/status")


class _Response:
    status_code = 200
    content = b"{}"
    text = "{}"

    def json(self):
        return {"ok": True}


@pytest.fixture
def sent(monkeypatch, tmp_path):
    """Two configured environments, a fake login (the bearer token is the
    email) and a fake HTTP client. Returns the list of upstream requests."""
    calls = []
    for name, value in URLS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("DEMO_USER_ENTITLEMENTS", json.dumps(USERS))
    monkeypatch.setattr(auth, "_DEMO_ENTITLEMENTS", auth._load_demo_entitlements())
    monkeypatch.setattr(main, "RUNS_DIR", tmp_path)

    async def claims(request):
        email = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if not email:
            raise HTTPException(status_code=401, detail="Missing bearer token")
        return Claims(sub="s", email=email, org_id=None)

    async def claims_and_token(request):
        return await claims(request), "TOKEN"

    class Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def __getattr__(self, method):
            async def call(url, **kwargs):
                calls.append((method.upper(), url, kwargs))
                return _Response()
            return call

    monkeypatch.setattr(main, "resolve_claims", claims)
    monkeypatch.setattr(main, "resolve_claims_and_token_allow_query", claims_and_token)
    monkeypatch.setattr(main.httpx, "AsyncClient", Client)
    return calls


def _call(method, suffix, user="both@x.com", **query):
    kwargs = {"json": {"p": 1}} if method == "PATCH" else {}
    headers = {"Authorization": f"Bearer {user}"} if user else {}
    return TestClient(main.app).request(method, _path(suffix), params=query, headers=headers, **kwargs)


# ── Configuration ────────────────────────────────────────────────────────

@pytest.mark.parametrize("missing", ["NUAM_ORCHESTRATOR_URL", "NUAM_SSE_GATEWAY_URL"])
@pytest.mark.parametrize("blank", [True, False])
def test_nuam_needs_both_urls(sent, monkeypatch, missing, blank):
    monkeypatch.setenv(missing, "  ") if blank else monkeypatch.delenv(missing)
    assert list(available_environments()) == ["usa"]
    with pytest.raises(HTTPException) as err:
        get_environment("nuam")
    assert err.value.status_code == 422
    assert "invalid/" not in err.value.detail  # no URLs in errors


@pytest.mark.parametrize("bad", [None, "", "USA", " usa", "spain", "https://evil.example"])
def test_unknown_environment_never_falls_back(sent, bad):
    with pytest.raises(HTTPException) as err:
        get_environment(bad)
    assert err.value.status_code == 422


def test_urls_are_not_in_the_repr(sent):
    assert "invalid" not in repr(get_environment("nuam"))


# ── Accounts ─────────────────────────────────────────────────────────────

def test_identities_are_separate_for_each_environment(sent):
    both = Claims(sub="s", email="BOTH@x.com", org_id=None)
    assert auth.resolve_trading_identity(both, "usa").account_id == "USA_001"
    nuam = auth.resolve_trading_identity(both, "nuam")
    assert (nuam.account_id, nuam.supervisor_ids) == ("NUAM_001", ["NUAM-TEST-1"])


@pytest.mark.parametrize("email,environment", [
    ("flat@x.com", "nuam"), ("nuam@x.com", "usa"), ("nobody@x.com", "usa"), ("", "usa")])
def test_missing_identity_is_403(sent, email, environment):
    with pytest.raises(HTTPException) as err:
        auth.resolve_trading_identity(Claims(sub="s", email=email, org_id=None), environment)
    assert err.value.status_code == 403


@pytest.mark.parametrize("entry", [
    {**USA_ID, "nuam": NUAM_ID}, {"spain": USA_ID}, {}, [], {"usa": []},
    {"usa": {**USA_ID, "account_id": ""}}, {"usa": {**USA_ID, "supervisor_ids": []}},
    {"usa": {**USA_ID, "supervisor_ids": "USA-1"}}, {"account_id": "USA_001"},
])
def test_badly_formed_accounts_stop_startup(monkeypatch, entry):
    monkeypatch.setenv("DEMO_USER_ENTITLEMENTS", json.dumps({"a@x.com": entry}))
    with pytest.raises(RuntimeError):
        auth._load_demo_entitlements()


# ── GET /environments ────────────────────────────────────────────────────

def _environments(user):
    headers = {"Authorization": f"Bearer {user}"} if user else {}
    return TestClient(main.app).get("/environments", headers=headers)


def test_environments_lists_only_what_the_user_can_use(sent, monkeypatch):
    both = _environments("both@x.com")
    assert both.json()["environments"] == [
        {"id": "usa", "label": "USA", **USA_ID}, {"id": "nuam", "label": "NUAM", **NUAM_ID}]
    assert "invalid" not in both.text and "://" not in both.text
    ids = lambda user: [e["id"] for e in _environments(user).json()["environments"]]  # noqa: E731
    assert (ids("flat@x.com"), ids("nuam@x.com"), ids("nobody@x.com")) == (["usa"], ["nuam"], [])
    monkeypatch.delenv("NUAM_SSE_GATEWAY_URL")
    assert (ids("both@x.com"), ids("nuam@x.com")) == (["usa"], [])
    assert _environments(None).status_code == 401


# ── Control routes ───────────────────────────────────────────────────────

@pytest.mark.parametrize("environment", ["usa", "nuam"])
@pytest.mark.parametrize("method,suffix", ROUTES)
def test_control_routes_use_the_named_environment(sent, method, suffix, environment):
    supervisor = SUPERVISOR[environment]
    r = _call(method, suffix, environment=environment, supervisor_id=supervisor)
    assert r.status_code == 200, r.text
    (sent_method, url, kwargs), = sent
    assert sent_method == method
    assert url == f"https://{environment}.invalid/api/v1/supervisors/{supervisor}/strategies/{SID}{suffix}"
    assert kwargs["headers"] == {"Authorization": "Bearer both@x.com"}


@pytest.mark.parametrize("method,suffix", ROUTES)
def test_control_routes_reject_bad_requests_before_sending(sent, monkeypatch, method, suffix):
    def status(user="both@x.com", **query):
        return _call(method, suffix, user, **query).status_code

    assert status(supervisor_id="USA-1") == 422
    assert status(environment="", supervisor_id="USA-1") == 422
    assert status(environment="spain", supervisor_id="USA-1") == 422
    assert status(environment="https://evil.example", supervisor_id="USA-1") == 422
    assert status(user=None, environment="usa", supervisor_id="USA-1") == 401
    assert status(user="nuam@x.com", environment="usa", supervisor_id="USA-1") == 403
    assert status(user="flat@x.com", environment="nuam", supervisor_id="NUAM-TEST-1") == 403
    # a supervisor from the other environment
    assert status(environment="nuam", supervisor_id="USA-1") == 403
    assert status(environment="usa", supervisor_id="NUAM-TEST-1") == 403
    monkeypatch.delenv("NUAM_ORCHESTRATOR_URL")
    assert status(environment="nuam", supervisor_id="NUAM-TEST-1") == 422
    assert sent == []


# ── Resubmit ─────────────────────────────────────────────────────────────

def _resubmit(user="both@x.com", **overrides):
    body = {"code": "x", "legs": [], "environment": "usa", "supervisor_id": "USA-1", **overrides}
    headers = {"Authorization": f"Bearer {user}"} if user else {}
    return TestClient(main.app).post(
        "/resubmit-strategy", json={k: v for k, v in body.items() if v is not None}, headers=headers)


@pytest.mark.parametrize("environment,account", [("usa", "USA_001"), ("nuam", "NUAM_001")])
def test_resubmit_uses_that_environments_identity_and_url(sent, monkeypatch, environment, account):
    captured = {}

    async def workflow(**kwargs):
        captured.update(kwargs)
        yield {"type": "done"}

    monkeypatch.setattr(main, "run_resubmit_workflow", workflow)
    r = _resubmit(environment=environment, supervisor_id=SUPERVISOR[environment])
    assert r.status_code == 200
    assert (captured["account_id"], captured["supervisor_id"]) == (account, SUPERVISOR[environment])
    assert captured["environment"].orchestrator_url == f"https://{environment}.invalid/api"


def test_resubmit_rejects_bad_requests_before_starting(sent, monkeypatch):
    def workflow(**kwargs):
        raise AssertionError("must not start")

    monkeypatch.setattr(main, "run_resubmit_workflow", workflow)
    assert _resubmit(environment=None).status_code == 422
    assert _resubmit(environment="spain").status_code == 422
    assert _resubmit(user=None).status_code == 401
    assert _resubmit(user="nuam@x.com").status_code == 403
    assert _resubmit(environment="nuam").status_code == 403  # USA-1 isn't a NUAM supervisor
    monkeypatch.delenv("NUAM_ORCHESTRATOR_URL")
    assert _resubmit(environment="nuam", supervisor_id="NUAM-TEST-1").status_code == 422
