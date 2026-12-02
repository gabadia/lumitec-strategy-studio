"""
Identity for Lumitec Strategy Studio, against the real deployed Cognito
user pool shared with lumitec-desk-cloud / lumitec-desk-ui.

Verifies the bearer JWT (Studio's own Cognito app client) in the
Authorization header, then resolves the caller's trading identity —
account_id / trader_id / entitled supervisor_ids — from a small,
admin-maintained map (DEMO_USER_ENTITLEMENTS). That map is NOT the
source of truth for entitlement enforcement (the real orchestrator's
DynamoDB entitlements table is, and it re-checks on every submit) — it
only tells Studio what to put in the submit payload for a known user.
There is no live lookup endpoint for this yet (that's a future
admin/management application's job); until then, adding a new demo user
means adding them here AND to the entitlements table via
lumitec-desk-cloud/scripts/seed_entitlement.py.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
import jwt
from jwt.algorithms import RSAAlgorithm
from fastapi import HTTPException, Request

from environments import ENVIRONMENT_IDS

COGNITO_USER_POOL_ID = os.getenv("COGNITO_USER_POOL_ID", "")
COGNITO_REGION = os.getenv("COGNITO_REGION", "")
COGNITO_APP_CLIENT_ID = os.getenv("COGNITO_APP_CLIENT_ID", "")

# Allowed difference between this machine's clock and Cognito's. If this clock
# is even a little behind, a brand-new token looks like it was issued in the
# future, and the first requests after login get a 401. PyJWT also applies
# this to expiry, so keep it small.
CLOCK_SKEW_SECONDS = 10


@dataclass(frozen=True)
class Claims:
    sub: str
    email: str
    org_id: str | None
    groups: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class TradingIdentity:
    account_id: str
    trader_id: str
    supervisor_ids: list[str]


def _parse_identity(where: str, entry: Any) -> TradingIdentity:
    if not isinstance(entry, dict):
        raise RuntimeError(f"DEMO_USER_ENTITLEMENTS: {where} must be a JSON object")
    for name in ("account_id", "trader_id"):
        if not isinstance(entry.get(name), str) or not entry[name].strip():
            raise RuntimeError(f"DEMO_USER_ENTITLEMENTS: {where} needs a non-empty {name}")
    supervisors = entry.get("supervisor_ids")
    if (not isinstance(supervisors, list) or not supervisors
            or not all(isinstance(s, str) and s.strip() for s in supervisors)):
        raise RuntimeError(f"DEMO_USER_ENTITLEMENTS: {where} needs a non-empty list of supervisor_ids")
    return TradingIdentity(entry["account_id"], entry["trader_id"], list(supervisors))


def _load_demo_entitlements() -> dict[str, dict[str, TradingIdentity]]:
    """DEMO_USER_ENTITLEMENTS is a JSON object keyed by email. Each user has
    one identity per environment:
      {"user@example.com": {
        "usa":  {"account_id": "...", "trader_id": "...", "supervisor_ids": ["USA-1"]},
        "nuam": {"account_id": "...", "trader_id": "...", "supervisor_ids": ["NUAM-TEST-1"]}}}
    The older flat format still works and means USA only:
      {"user@example.com": {"account_id": "...", "trader_id": "...", "supervisor_ids": [...]}}
    Anything else stops startup, so a typo can't change where orders go.
    """
    raw = os.getenv("DEMO_USER_ENTITLEMENTS", "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"DEMO_USER_ENTITLEMENTS is not valid JSON: {exc}")
    if not isinstance(parsed, dict):
        raise RuntimeError("DEMO_USER_ENTITLEMENTS must be a JSON object keyed by email")

    result: dict[str, dict[str, TradingIdentity]] = {}
    for email, entry in parsed.items():
        if not isinstance(entry, dict) or not entry:
            raise RuntimeError(f"DEMO_USER_ENTITLEMENTS: {email} must be a non-empty JSON object")
        if {"account_id", "trader_id", "supervisor_ids"} & set(entry):
            if set(entry) & set(ENVIRONMENT_IDS):
                raise RuntimeError(f"DEMO_USER_ENTITLEMENTS: {email} mixes the flat and per-environment formats")
            identities = {"usa": _parse_identity(email, entry)}
        else:
            unknown = sorted(set(entry) - set(ENVIRONMENT_IDS))
            if unknown:
                raise RuntimeError(f"DEMO_USER_ENTITLEMENTS: {email} has unknown environments: {', '.join(unknown)}")
            identities = {env: _parse_identity(f"{email} / {env}", value) for env, value in entry.items()}
        result[email.lower()] = identities
    return result


_DEMO_ENTITLEMENTS = _load_demo_entitlements()


def trading_identities(claims: Claims) -> dict[str, TradingIdentity]:
    """The user's identities by environment ID (empty if they have none)."""
    return dict(_DEMO_ENTITLEMENTS.get(claims.email.lower(), {}))


def resolve_trading_identity(claims: Claims, environment_id: str) -> TradingIdentity:
    """The user's identity in this environment, or 403. Never uses another
    environment's identity. The orchestrator still makes the final decision."""
    identity = trading_identities(claims).get(environment_id)
    if identity is None:
        raise HTTPException(
            status_code=403,
            detail=(
                f"'{claims.email}' is not set up for trading in environment '{environment_id}'. "
                "Ask an admin to add it to DEMO_USER_ENTITLEMENTS and grant "
                "entitlements via seed_entitlement.py."
            ),
        )
    return identity


class _JWKSCache:
    """Caches the Cognito user pool's signing keys, refreshed hourly or on a
    kid miss (covers Cognito's periodic key rotation)."""

    def __init__(self) -> None:
        self._keys: dict[str, Any] = {}
        self._fetched_at = 0.0

    async def get_key(self, kid: str) -> dict:
        if not self._keys or time.monotonic() - self._fetched_at > 3600:
            await self._refresh()
        key = self._keys.get(kid)
        if key is None:
            await self._refresh()
            key = self._keys.get(kid)
        if key is None:
            raise HTTPException(status_code=401, detail="Unknown token signing key")
        return key

    async def _refresh(self) -> None:
        if not COGNITO_USER_POOL_ID or not COGNITO_REGION:
            raise HTTPException(
                status_code=500,
                detail="Cognito auth is not configured (COGNITO_USER_POOL_ID/COGNITO_REGION missing)",
            )
        url = (
            f"https://cognito-idp.{COGNITO_REGION}.amazonaws.com/"
            f"{COGNITO_USER_POOL_ID}/.well-known/jwks.json"
        )
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url)
            resp.raise_for_status()
        self._keys = {k["kid"]: k for k in resp.json()["keys"]}
        self._fetched_at = time.monotonic()


_jwks_cache = _JWKSCache()


async def _verify_cognito_jwt(token: str) -> dict:
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=401, detail=f"Malformed token: {exc}")

    kid = header.get("kid")
    if not kid:
        raise HTTPException(status_code=401, detail="Token missing key id")

    jwk = await _jwks_cache.get_key(kid)
    public_key = RSAAlgorithm.from_jwk(jwk)

    issuer = f"https://cognito-idp.{COGNITO_REGION}.amazonaws.com/{COGNITO_USER_POOL_ID}"
    try:
        claims = jwt.decode(
            token,
            key=public_key,
            algorithms=["RS256"],
            issuer=issuer,
            leeway=CLOCK_SKEW_SECONDS,
            # Cognito ID tokens carry the client id in `aud`; access tokens
            # carry it in `client_id` instead — checked explicitly below.
            options={"verify_aud": False},
        )
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=401, detail=f"Invalid token: {exc}")

    if claims.get("token_use") not in ("id", "access"):
        raise HTTPException(status_code=401, detail="Unsupported token_use")

    if COGNITO_APP_CLIENT_ID:
        client_id = claims.get("aud") or claims.get("client_id")
        if client_id != COGNITO_APP_CLIENT_ID:
            raise HTTPException(status_code=401, detail="Token was not issued for Studio's app client")

    return claims


def _claims_from_jwt(raw: dict) -> Claims:
    return Claims(
        sub=raw["sub"],
        email=raw.get("email", ""),
        org_id=raw.get("custom:organization_id"),
        groups=list(raw.get("cognito:groups") or []),
    )


def _extract_bearer_token(request: Request) -> str | None:
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        return auth_header[len("Bearer "):].strip()
    return None


async def _verified(token: str | None) -> tuple[Claims, str]:
    if not token:
        raise HTTPException(status_code=401, detail="Missing bearer token")
    raw_claims = await _verify_cognito_jwt(token)
    return _claims_from_jwt(raw_claims), token


async def resolve_claims(request: Request) -> Claims:
    claims, _token = await _verified(_extract_bearer_token(request))
    return claims


async def resolve_claims_and_token(request: Request) -> tuple[Claims, str]:
    """Verify the caller's bearer JWT (Authorization header only) and return
    the parsed claims plus the raw token — the raw token is needed by the
    strategy-events relay to forward the caller's own identity upstream to
    the fanout in cloud mode (see main.py's api_strategy_events /
    _iter_websocket_events)."""
    return await _verified(_extract_bearer_token(request))


async def resolve_claims_and_token_allow_query(request: Request) -> tuple[Claims, str]:
    """Like resolve_claims_and_token, but also accepts the token as a
    `token` query param. ONLY for GET /strategies/{id}/events, which the
    browser reaches via EventSource — that API can't set an Authorization
    header. Query-param tokens are more exposure-prone than headers (access
    logs, browser history, proxies), so no other route should use this."""
    token = _extract_bearer_token(request) or request.query_params.get("token")
    return await _verified(token)
