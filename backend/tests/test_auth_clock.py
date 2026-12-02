"""A small clock difference must not reject a brand-new login (the first
request after login got a 401 on 2026-12-01). Real problems still do. Uses a
throwaway key; nothing contacts Cognito."""

import asyncio
import json
import sys
import time
from pathlib import Path

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import auth  # noqa: E402
from fastapi import HTTPException  # noqa: E402

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
ISSUER = "https://cognito-idp.us-east-1.amazonaws.com/pool"


@pytest.fixture(autouse=True)
def cognito(monkeypatch):
    async def get_key(kid):
        return json.loads(RSAAlgorithm.to_jwk(KEY.public_key()))

    monkeypatch.setattr(auth._jwks_cache, "get_key", get_key)
    monkeypatch.setattr(auth, "COGNITO_REGION", "us-east-1")
    monkeypatch.setattr(auth, "COGNITO_USER_POOL_ID", "pool")
    monkeypatch.setattr(auth, "COGNITO_APP_CLIENT_ID", "studio")


def _verify(issued=-5, expires=3600, key=KEY, **claims):
    now = int(time.time())
    token = jwt.encode(
        {"sub": "s", "iss": ISSUER, "aud": "studio", "token_use": "id",
         "iat": now + issued, "exp": now + expires, **claims},
        key, algorithm="RS256", headers={"kid": "k"})
    return asyncio.run(auth._verify_cognito_jwt(token))


@pytest.mark.parametrize("seconds_ahead", [0, 3, 8])
def test_new_token_is_accepted_when_this_clock_is_slightly_behind(seconds_ahead):
    assert _verify(issued=seconds_ahead)["sub"] == "s"


@pytest.mark.parametrize("bad", [
    {"issued": 60},                         # too far in the future
    {"issued": -3600, "expires": -60},      # really expired
    {"key": OTHER_KEY},
    {"iss": "https://evil.example"},
    {"aud": "another-app"},
    {"token_use": "refresh"},
])
def test_real_problems_are_still_rejected(bad):
    with pytest.raises(HTTPException) as err:
        _verify(**bad)
    assert err.value.status_code == 401
