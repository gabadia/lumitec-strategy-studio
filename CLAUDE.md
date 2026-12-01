# Lumitec Strategy Studio

Web app where traders describe or paste a trading strategy and Claude drives the
lifecycle (generate → validate → submit → simulate). FastAPI backend (`:8089`) +
React/Vite frontend (`:5174`).

**Read [OPS_RUNBOOK.md](OPS_RUNBOOK.md) first** for current status, architecture,
API surface, and known open issues. It is the single source of truth; this file
only holds working rules. When you change behavior, add a Change Log row there.

## Hard rules

- **Never touch supervisor code** (`../order-strategy-system/`). Don't read, edit,
  or suggest changes to it. If something looks like a supervisor bug, re-read the
  Studio code: the problem is in the Studio.
- **Never `git commit` or `git push`** (here or in `lumitec-desk-cloud`) unless
  explicitly asked in the current turn. Working-tree edits are fine.
- **Plan approval is not a go-ahead.** After presenting a plan, get an explicit
  "proceed" from the user before editing files.
- **Ignore `lumitec-strategy-workspace/CLAUDE.md`.** It is unrelated to the Studio;
  Studio behavior is defined by this repo's code.
- **The Studio must not declare a simulation done on its own.** Only a terminal
  event (`strategy.completed`, `strategy.stopped`, `strategy.failed`) ends a run.

## Code conventions

- FastAPI routes must **not** include an `/api` prefix: the Vite proxy strips
  `/api` before forwarding to `:8089`.
- Parse JSON before comparing response fields (`resp.json().get("status") == "success"`);
  never substring-match serialized JSON.
- Strategy files the supervisor loads live in `data/strategies/shared/ECX_001/` and
  `data/strategies/<TRADER_ID>/`. Edit those, not copies under `lumitec-strategy-workspace/`.
- MCP (`:8002`) is control plane only (generate / test / reason). Execution ops
  (submit, start, stop, status, events) go through the orchestrator and event
  gateway via the backend, never through MCP tools.

## Commands

```bash
# Backend (FastAPI, :8089)
cd backend && source .venv/bin/activate && python main.py

# Frontend (Vite, :5174)
cd frontend && npm run dev

# Backend tests (pytest is installed in the venv, not in requirements.txt)
cd backend && source .venv/bin/activate && pytest tests
```
