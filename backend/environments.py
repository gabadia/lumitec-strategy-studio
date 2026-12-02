"""
The trading environments Studio can use: one orchestrator plus one event
stream each.

Callers choose an environment by ID, never by URL. Studio forwards the user's
login token to these URLs, so accepting one from the browser could send that
token somewhere else. There is no default: a missing or unknown ID is an
error, because falling back to USA could send a NUAM request to the wrong
orchestrator.

The strategy registry (publish, browse, preview) is shared, so it isn't here.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from fastapi import HTTPException

ENVIRONMENT_IDS = ("usa", "nuam")
_LABELS = {"usa": "USA", "nuam": "NUAM"}


@dataclass(frozen=True)
class Environment:
    id: str
    label: str
    # repr=False keeps URLs out of logs and error messages
    orchestrator_url: str = field(repr=False)
    events_url: str = field(repr=False)


def _setting(name: str) -> str:
    return os.getenv(name, "").strip()


def available_environments() -> dict[str, Environment]:
    """Configured environments by ID. NUAM needs both of its URLs."""
    result = {
        "usa": Environment(
            "usa", _LABELS["usa"],
            (_setting("ORCHESTRATOR_URL") or "http://localhost:8000").rstrip("/"),
            _setting("SSE_GATEWAY_URL") or "http://localhost:9001",
        ),
    }
    nuam_orchestrator, nuam_events = _setting("NUAM_ORCHESTRATOR_URL"), _setting("NUAM_SSE_GATEWAY_URL")
    if nuam_orchestrator and nuam_events:
        result["nuam"] = Environment("nuam", _LABELS["nuam"], nuam_orchestrator.rstrip("/"), nuam_events)
    return result


def get_environment(environment_id: str | None) -> Environment:
    """The environment with exactly this ID, or 422. Never falls back."""
    environment = available_environments().get(environment_id or "")
    if environment is not None:
        return environment
    if environment_id in ENVIRONMENT_IDS:
        detail = f"Environment '{environment_id}' isn't available: its URLs aren't configured"
    else:
        detail = f"environment must be one of: {', '.join(ENVIRONMENT_IDS)}"
    raise HTTPException(status_code=422, detail=detail)
