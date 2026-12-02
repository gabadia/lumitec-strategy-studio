"""
Lumitec Strategy Studio — Multi-model agentic workflow.

Phase 1  — strategy generation  (configurable model, text-only)
Phase 2  — validation fix loop  (configurable model, stateless per iteration)
Phase 3  — submit to Orchestrator REST API (after frontend review + resubmit validation)

Monitoring is handled via SSE relay in main.py (no agent involvement).

Requires OPENAI_API_KEY in .env.
"""
from __future__ import annotations

import ast
import asyncio
import json
import os
import re
import time
import uuid
from dataclasses import dataclass, field, asdict
from contextlib import aclosing
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import AsyncIterator, Any

import anthropic
import httpx
from dotenv import load_dotenv

from environments import Environment
from order_safety import submit_problems, validator_errors, with_market_rules
from run_metrics import format_money

load_dotenv(override=True)

# ─── API keys ────────────────────────────────────────────────────────────────
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
OPENAI_API_KEY    = os.getenv("OPENAI_API_KEY", "")
# Same env var main.py uses for the real /strategies/publish call — this module
# reuses it rather than introducing a second name for the same server.
STRATEGY_SERVER_URL = os.getenv("STRATEGY_SERVER_URL", "http://localhost:8001")
# Mirrors main.py's STRATEGY_SERVER_PUBLISH_PATH: STRATEGY_SERVER_URL's base path
# already ends in /strategies for the real deployment (API Gateway base path
# mapping) but not for local dev (bare host:port) — same env var, different
# suffix needed depending on which. Override in .env; do not hardcode either
# variant here.
STRATEGY_SERVER_PREVIEW_PATH = os.getenv("STRATEGY_SERVER_PREVIEW_PATH", "/strategies/preview")

# ─── Static capability manifest (replaces MCP tool discovery) ────────────────
STUDIO_TOOLS = [
    "generate_strategy",
    "validate_strategy",
    "run_test_scenarios",
    "analyze_execution",
    "query_run_events",
]

# ─── Prompt paths ────────────────────────────────────────────────────────────
_PROMPTS_DIR = os.path.join(os.path.dirname(__file__), "prompts")
STRATEGY_STRUCTURE_PROMPT_PATH   = os.getenv("STRATEGY_STRUCTURE_PROMPT_PATH",   os.path.join(_PROMPTS_DIR, "strategy_structure.md"))
STRATEGY_GENERATION_PROMPT_PATH  = os.getenv("STRATEGY_GENERATION_PROMPT_PATH",  os.path.join(_PROMPTS_DIR, "strategy_generation.md"))
VALIDATION_LOOP_PROMPT_PATH      = os.getenv("VALIDATION_LOOP_PROMPT_PATH",      os.path.join(_PROMPTS_DIR, "validation_loop.md"))
STRATEGY_TESTING_PROMPT_PATH     = os.getenv("STRATEGY_TESTING_PROMPT_PATH",     os.path.join(_PROMPTS_DIR, "strategy_testing.md"))
STRATEGY_REASONING_PROMPT_PATH   = os.getenv("STRATEGY_REASONING_PROMPT_PATH",   os.path.join(_PROMPTS_DIR, "strategy_reasoning.md"))
SIMULATION_MONITOR_PROMPT_PATH   = os.getenv("SIMULATION_MONITOR_PROMPT_PATH",   os.path.join(_PROMPTS_DIR, "simulation_monitor.md"))

# ─── Models ──────────────────────────────────────────────────────────────────
CLAUDE_MODEL       = "claude-sonnet-5"
OPENAI_FAST_MODEL  = "gpt-4o-mini"
OPENAI_SMART_MODEL = "gpt-4o"

DEFAULT_GENERATE_MODEL = "claude-sonnet-5"
DEFAULT_VALIDATE_MODEL = "gpt-4o-mini"
DEFAULT_MONITOR_MODEL  = "gpt-4o-mini"

AVAILABLE_MODELS = [
    "claude-opus-5",
    "claude-sonnet-5",
    "claude-haiku-4-5-20251001",
    "gpt-4o",
    "gpt-4o-mini",
]


def _provider(model: str) -> str:
    """Return 'anthropic' or 'openai' based on model name prefix."""
    return "anthropic" if model.startswith("claude") else "openai"

# ─── Limits ──────────────────────────────────────────────────────────────────
MAX_TOKENS              = 8096
MAX_RETRIES             = 5
RETRY_BASE_DELAY        = 60
MAX_VALIDATION_ATTEMPTS = 3
MAX_SIMULATION_POLLS    = 60  # kept for reference, no longer used in agent

# ─── Local market-data lifecycle validation ─────────────────────────────────
_QUOTE_SUB_RE = re.compile(r"subscribe_market_data\s*\([^)]*subscribe_quotes\s*=\s*True", re.IGNORECASE | re.DOTALL)
# unsubscribe_market_data()'s real keyword args are unsubscribe_quotes/unsubscribe_trades
# (see lumitec/strategy/base.py) — NOT subscribe_quotes/subscribe_trades. Matching the
# subscribe-side keyword here used to make this check pass for code that would actually
# TypeError at runtime, while rejecting code that correctly called unsubscribe_quotes=True.
_QUOTE_UNSUB_RE = re.compile(r"unsubscribe_market_data\s*\([^)]*unsubscribe_quotes\s*=\s*True", re.IGNORECASE | re.DOTALL)
_BAR_SUB_RE = re.compile(r"subscribe_market_data_bars\s*\(", re.IGNORECASE)
_BAR_UNSUB_RE = re.compile(r"unsubscribe_market_data_bars\s*\(", re.IGNORECASE)

# ─── Clients ─────────────────────────────────────────────────────────────────
_anthropic = anthropic.AsyncAnthropic(api_key=ANTHROPIC_API_KEY)

_openai = None
if OPENAI_API_KEY:
    try:
        import openai as _openai_module
        _openai = _openai_module.AsyncOpenAI(api_key=OPENAI_API_KEY)
    except ImportError:
        pass


# ─── Prompt loading ───────────────────────────────────────────────────────────

def _read_file(path: str, fallback: str = "") -> str:
    if os.path.exists(path):
        return open(path).read()
    return fallback


def _load_generation_system() -> str:
    """Phase 1 — Generation: structural rules + generation instructions."""
    parts = []
    structure = _read_file(STRATEGY_STRUCTURE_PROMPT_PATH)
    parts.append(structure if structure else "You are a Lumitec strategy developer.")
    gen_prompt = _read_file(STRATEGY_GENERATION_PROMPT_PATH)
    if gen_prompt:
        parts.append(gen_prompt)
    return "\n\n---\n\n".join(parts)


def _load_editing_system() -> str:
    """Phase 1 — Editing: structural rules + targeted-edit instructions.
    Used on the Fix Code path (existing_code + intent). No full generation process."""
    structure = _read_file(STRATEGY_STRUCTURE_PROMPT_PATH)
    base = structure if structure else "You are a Lumitec strategy developer."
    return (
        base
        + "\n\n---\n\n"
        "## TARGETED EDIT MODE — SEARCH/REPLACE OUTPUT\n\n"
        "You are making a surgical edit to an existing strategy. Rules:\n\n"
        "1. Apply ONLY the specific change described in the trader's request.\n"
        "2. Do NOT redesign, restructure, rename classes, or regenerate the strategy from scratch.\n"
        "3. Preserve ALL existing logic, class names, method signatures, imports, parameters, "
        "and risk controls — unless explicitly asked to change them.\n"
        "4. Do NOT add new features, refactor, or improve anything not mentioned in the request.\n\n"
        "OUTPUT FORMAT — use SEARCH/REPLACE blocks, NOT the full file:\n\n"
        "<<<<<<< SEARCH\n"
        "<exact lines from the existing strategy to be replaced>\n"
        "=======\n"
        "<new replacement lines>\n"
        ">>>>>>> REPLACE\n\n"
        "Rules for blocks:\n"
        "- Use one block per contiguous changed section.\n"
        "- The SEARCH section MUST be an EXACT copy of the lines from the existing strategy "
        "(same indentation, same spacing, same content).\n"
        "- Multiple blocks are allowed for changes in different parts of the file.\n"
        "- Do NOT output the entire file. Do NOT wrap output in ```python fences.\n"
        "- To add or change an import, use a separate block covering only the import lines.\n\n"
        "FALLBACK: If the change touches more than 8 distinct sections of the file, "
        "OR if you are unsure about the exact existing text, "
        "return the complete modified file in a single ```python block instead of using blocks."
    )


def _load_fixing_system() -> str:
    """Phase 2 — Fixing: validation loop instructions only."""
    return _read_file(
        VALIDATION_LOOP_PROMPT_PATH,
        "Fix the validation error in the strategy code. Return corrected code only.",
    )


def _load_testing_system() -> str:
    """Phase 2b — Test scenario generation."""
    return _read_file(STRATEGY_TESTING_PROMPT_PATH, "Generate test scenarios for this strategy as JSON.")


def _load_reasoning_system() -> str:
    """Phase 4 — Evaluate behavior."""
    return _read_file(STRATEGY_REASONING_PROMPT_PATH, "Reason through the scenario and return pass/fail with issues.")


def _load_monitor_system() -> str:
    """Phase 4 — Monitoring: simulation monitor instructions."""
    return _read_file(
        SIMULATION_MONITOR_PROMPT_PATH,
        "Monitor the trading strategy simulation and report status as JSON.",
    )


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _content_to_str(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if hasattr(item, "text"):
                parts.append(item.text)
            elif isinstance(item, dict):
                parts.append(item.get("text", json.dumps(item)))
            else:
                parts.append(str(item))
        return "\n".join(parts)
    if hasattr(content, "text"):
        return content.text
    return json.dumps(content)


def _extract_code_from_text(text: str) -> str | None:
    """Return strategy code from Claude output.

    Accepts fenced Python blocks, other fenced code blocks that parse as Python,
    and finally plain code output with optional surrounding prose.
    """

    def _looks_like_python(src: str) -> bool:
        try:
            ast.parse(src)
            return True
        except SyntaxError:
            return False

    def _strip_fence(src: str) -> str:
        src = src.strip()
        if src.startswith("```"):
            src = re.sub(r'^```[\w+-]*\s*\n?', '', src)
            src = re.sub(r'\n?```\s*$', '', src)
        return src.strip()

    def _best_parseable_prefix(src: str) -> str | None:
        src = src.strip()
        if not src:
            return None
        if _looks_like_python(src):
            return src

        lines = src.splitlines()
        if not lines:
            return None

        start_idx = 0
        for idx, line in enumerate(lines):
            stripped = line.strip()
            if not stripped:
                continue
            if re.match(r'^(from\s+\w+|import\s+\w+|class\s+\w+|def\s+\w+|async\s+def\s+\w+|@|if\s|for\s|while\s|try\s*:|except\b|with\s|elif\b|else\b|return\b|pass\b|raise\b)', stripped):
                start_idx = idx
                break

        for end_idx in range(len(lines), start_idx, -1):
            candidate = "\n".join(lines[start_idx:end_idx]).strip()
            if _looks_like_python(candidate):
                # Refuse to strip more than 15% of the lines.
                # A larger drop almost always means mid-file truncation rather than
                # trailing prose; silently returning a truncated strategy would let
                # the validator pass broken code without any warning.
                if end_idx >= len(lines) * 0.85:
                    return candidate
                return None  # looks truncated — let the caller fall back safely
        return None

    # Prefer the last fenced block because Claude may show examples before the final answer.
    fenced_blocks = re.findall(r'```(?:python|py|python3)?\s*\n(.*?)```', text, re.DOTALL | re.IGNORECASE)
    for block in reversed(fenced_blocks):
        candidate = _strip_fence(block)
        parsed = _best_parseable_prefix(candidate)
        if parsed:
            return parsed
        if any(kw in candidate for kw in ('class ', 'def ', 'import ')):
            return candidate

    # Fallback: any fenced block that parses as Python, even if unlabeled.
    generic_blocks = re.findall(r'```\s*\n(.*?)```', text, re.DOTALL)
    for block in reversed(generic_blocks):
        candidate = _strip_fence(block)
        parsed = _best_parseable_prefix(candidate)
        if parsed:
            return parsed

    # Final fallback: the entire response may already be plain code with no fences.
    candidate = text.strip()
    candidate = _strip_fence(candidate)
    parsed = _best_parseable_prefix(candidate)
    if parsed:
        return parsed

    # As a last resort, try to extract from the first strategy-like class onward.
    class_match = re.search(r'(^|\n)(class\s+\w+\s*\(LumitecBaseStrategy\).*?)$', text, re.DOTALL)
    if class_match:
        candidate = text[class_match.start(2):].strip()
        parsed = _best_parseable_prefix(candidate)
        if parsed:
            return parsed

    return None


# ── SEARCH/REPLACE diff engine ────────────────────────────────────────────────
# Regex matches the 7-char marker format used in the editing system prompt.
_SR_BLOCK_RE = re.compile(
    r'<{7}\s*SEARCH\r?\n(.*?)\r?\n={7}\r?\n(.*?)\r?\n>{7}\s*REPLACE',
    re.DOTALL,
)


def _apply_search_replace(original: str, llm_output: str) -> tuple[str, int, int]:
    """Apply SEARCH/REPLACE blocks from *llm_output* onto *original*.

    Each block has the form::

        <<<<<<< SEARCH
        <exact lines to find>
        =======
        <replacement lines>
        >>>>>>> REPLACE

    Matching strategy (tried in order for each block):
    1. Exact string match.
    2. Trailing-whitespace-normalised match — strips trailing spaces/tabs from
       every line before comparing, then splices the result back at the correct
       line range.  This handles the common case where the LLM adds or removes
       trailing whitespace in its SEARCH section.

    All blocks are attempted regardless of individual failures so the caller
    gets an accurate count.  The result accumulates only the blocks that
    matched; if any block fails the caller should fall back to full-file
    extraction and discard the partial result.

    Returns ``(result_code, n_applied, n_total)``.
    - n_total == 0  → no blocks present → fall back to full-file extraction.
    - n_applied == n_total → full success.
    - n_applied <  n_total → partial; caller should fall back.
    """
    blocks = _SR_BLOCK_RE.findall(llm_output)
    if not blocks:
        return original, 0, 0

    def _norm(s: str) -> str:
        """Strip trailing whitespace per line; normalise line endings to LF."""
        return "\n".join(line.rstrip() for line in s.splitlines())

    result = original
    applied = 0
    for search_raw, replace_raw in blocks:
        # Strip only leading/trailing blank lines; preserve internal indentation.
        search_text = search_raw.strip("\n").strip("\r")
        replace_text = replace_raw.strip("\n").strip("\r")

        # ── 1. Exact match ──────────────────────────────────────────────────
        if search_text in result:
            result = result.replace(search_text, replace_text, 1)
            applied += 1
            continue

        # ── 2. Trailing-whitespace-normalised match ─────────────────────────
        norm_search = _norm(search_text)
        norm_result = _norm(result)
        if norm_search and norm_search in norm_result:
            idx = norm_result.index(norm_search)
            prefix_lines = norm_result[:idx].count("\n")
            search_line_count = norm_search.count("\n") + 1
            src_lines = result.splitlines(keepends=False)
            before_parts = src_lines[:prefix_lines]
            after_parts  = src_lines[prefix_lines + search_line_count:]
            segments: list[str] = []
            if before_parts:
                segments.append("\n".join(before_parts))
            segments.append(replace_text)
            if after_parts:
                segments.append("\n".join(after_parts))
            result = "\n".join(segments)
            applied += 1
            continue

        # ── No match — continue to try remaining blocks ─────────────────────
        # (We still attempt the rest so n_applied reflects the true count.)

    return result, applied, len(blocks)


_GENERATION_RISK_FIELDS = (
    "max_position",
    "max_loss",
    "max_active_orders_per_side",
    "max_order_rate_per_second",
)


def _generation_scaffold_issues(code: str) -> list[str]:
    issues: list[str] = []
    if not code.strip():
        issues.append("strategy code is empty")
        return issues

    if "Strategy created using Lumitec's Strategy Studio version" not in code:
        issues.append("missing module header with Strategy Studio version line")

    config_match = re.search(r'^class\s+Config\(LumitecStrategyConfig\):', code, re.MULTILINE)
    params_match = re.search(r'^@dataclass\(frozen=True\)\s*\nclass\s+ConfigParams:', code, re.MULTILINE)
    strategy_match = re.search(r'^class\s+\w+\(LumitecBaseStrategy\):', code, re.MULTILINE)

    if not config_match:
        issues.append("missing top-level Config class")
    if not params_match:
        issues.append("missing ConfigParams dataclass")
    if not strategy_match:
        issues.append("missing strategy class")

    if config_match and params_match and config_match.start() > params_match.start():
        issues.append("Config must appear before ConfigParams")
    if params_match and strategy_match and params_match.start() > strategy_match.start():
        issues.append("ConfigParams must appear before the strategy class")

    for field_name in _GENERATION_RISK_FIELDS:
        if not re.search(rf'^\s*{field_name}\s*:\s*', code, re.MULTILINE):
            issues.append(f"missing required risk field {field_name}")

    for method_name in ("from_config", "merged", "validate"):
        if f"def {method_name}(" not in code:
            issues.append(f"ConfigParams missing {method_name}()")

    return issues


_GENERATION_RISK_FIELD_DEFAULTS = {
    "max_position": "int = 100",
    "max_loss": "float = 1000.0",
    "max_active_orders_per_side": "int = 1",
    "max_order_rate_per_second": "float = 1.0",
}

_STUDIO_VERSION_LINE = "Strategy created using Lumitec's Strategy Studio version X.\n"


def _insert_after_class_header(code: str, header_re: str, field_lines: str) -> str:
    """Insert `field_lines` as the first statements in the class matching `header_re`."""
    m = re.search(header_re, code, re.MULTILINE)
    if not m:
        return code
    line_end = code.index("\n", m.end()) + 1
    return code[:line_end] + field_lines + code[line_end:]


def _patch_generation_scaffold(code: str, issues: list[str]) -> str:
    """Deterministically fix the mechanical scaffold gaps an LLM repair pass failed to add:
    the version-header line and the fixed set of required risk fields. Does not attempt to
    fix structural issues (missing/misordered classes, missing methods) — those still need
    an LLM rewrite."""
    if any("missing module header" in i for i in issues) and \
            "Strategy created using Lumitec's Strategy Studio version" not in code:
        stripped = code.lstrip()
        lead = len(code) - len(stripped)
        inserted = False
        for quote in ('"""', "'''"):
            if stripped.startswith(quote):
                at = lead + len(quote)
                code = code[:at] + "\n" + _STUDIO_VERSION_LINE + code[at:]
                inserted = True
                break
        if not inserted:
            code = f'"""\n{_STUDIO_VERSION_LINE}"""\n\n' + code

    missing_fields = [
        f for f in _GENERATION_RISK_FIELDS
        if f"missing required risk field {f}" in issues
    ]
    if missing_fields:
        field_lines = "".join(
            f"    {f}: {_GENERATION_RISK_FIELD_DEFAULTS[f]}\n" for f in missing_fields
        )
        code = _insert_after_class_header(
            code, r'^class\s+Config\(LumitecStrategyConfig\):', field_lines
        )
        code = _insert_after_class_header(
            code, r'^@dataclass\(frozen=True\)\s*\nclass\s+ConfigParams:', field_lines
        )

    return code


async def _preview_objective(code: str, auth_header: str = "") -> str | None:
    """
    Resolve a strategy's declared 'objective' via strategy_server's
    POST /strategies/preview — the same Validator-backed extraction
    publish_strategy itself uses, not a locally re-implemented parser. This
    used to be a regex (`objective\\s*=\\s*StrategyObjective\\.(\\w+)`) that
    silently defaulted to "SIGNAL_DRIVEN" whenever it didn't match
    (including for every annotated `objective: StrategyObjective = ...`
    declaration) — a specific, plausible-looking wrong answer with no signal
    it was a guess. Returns None, honestly, when the value can't be
    resolved (network failure, invalid strategy, etc.) rather than
    fabricating one — callers must treat None as "not yet known," not
    "assume SIGNAL_DRIVEN."
    """
    url = f"{STRATEGY_SERVER_URL.rstrip('/')}{STRATEGY_SERVER_PREVIEW_PATH}"
    headers = {"Authorization": auth_header} if auth_header else {}
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(url, json={"code": code}, headers=headers)
        if response.status_code != 200:
            return None
        return response.json().get("objective")
    except Exception:
        return None


def _declared_symbol(code: str) -> str | None:
    """The default a strategy explicitly declares as `symbol: str = "..."` in
    Config/ConfigParams. None if there isn't one or the classes disagree.
    Never guessed from other text: "CHANGE LOG" could become ticker LOG."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    found = set()
    for cls in tree.body:
        if not isinstance(cls, ast.ClassDef) or cls.name not in ("Config", "ConfigParams"):
            continue
        for node in cls.body:
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == "symbol":
                value = node.value.value if isinstance(node.value, ast.Constant) else None
                if not isinstance(value, str) or not value.strip():
                    return None
                found.add(value.strip().upper())
    return found.pop() if len(found) == 1 else None


async def _extract_metadata(code: str, environment_id: str, auth_header: str = "") -> dict:
    """Extract class name, objective, symbol, legs, and safety constraints."""
    # Class name
    m = re.search(r'class\s+(\w+)\s*\(LumitecBaseStrategy\)', code)
    class_name = m.group(1) if m else "UnknownStrategy"

    objective = await _preview_objective(code, auth_header=auth_header)

    # Constraints from ConfigParams defaults
    constraints: dict[str, float] = {}
    for fname in ('max_position', 'max_loss', 'max_active_orders_per_side', 'max_order_rate_per_second'):
        m = re.search(rf'{fname}\s*[=:]\s*([\d.]+)', code)
        if m:
            constraints[fname] = float(m.group(1))

    # Legs from leg_schema if present
    # Respect fixed_side — if fixed_side is False or side is None, leg is user-selectable (submit as "BUY" default)
    # but validate_legs will accept any side so we must not specify a fixed side that contradicts it
    legs: list[dict] = []
    lm = re.search(r'leg_schema\s*=\s*(\[.*?\])', code, re.DOTALL)
    if lm:
        try:
            entries = re.findall(r'\{[^}]+\}', lm.group(1))
            for i, entry in enumerate(entries):
                side_match = re.search(r'"side"\s*:\s*(?:"(BUY|SELL)"|None|null)', entry, re.IGNORECASE)
                fixed_match = re.search(r'"fixed_side"\s*:\s*(True|False|true|false)', entry, re.IGNORECASE)
                fixed_side = fixed_match and fixed_match.group(1).lower() == 'true' if fixed_match else False
                if side_match and side_match.group(1) and fixed_side:
                    side = side_match.group(1).upper()
                else:
                    side = "BUY"  # user-selectable — default to BUY for submission
                leg_id = chr(ord('A') + i)
                legs.append({"leg_id": leg_id, "symbol": "", "quantity": 100, "side": side, "tif": "DAY"})
        except Exception:
            pass
    if not legs:
        legs = [{"leg_id": "A", "symbol": "", "quantity": 100, "side": "BUY", "tif": "DAY"}]

    # One declared symbol can't say which of several legs it belongs to.
    # Blank means the user must enter it; _phase_submit rejects blanks.
    # NUAM always starts blank: a default in code (such as AAPL) is usually a
    # US symbol, and it isn't the trader's choice.
    symbol = _declared_symbol(code) if len(legs) == 1 and environment_id == "usa" else None
    if symbol:
        legs[0]["symbol"] = symbol

    return {
        "class_name": class_name,
        "objective": objective,
        "symbol": symbol,
        "legs": legs,
        "constraints": constraints,
    }


async def _parse_submission(code: str, environment_id: str, auth_header: str = "") -> dict:
    """
    Parse the submission schema from strategy code:
    - legs: from leg_schema (with symbol placeholder per leg)
    - params: ConfigParams fields with name, type, and current default value
    """
    metadata = await _extract_metadata(code, environment_id, auth_header=auth_header)

    # Parse ConfigParams fields
    params: list[dict] = []
    m = re.search(r'class ConfigParams[^:]*:(.*?)(?=\n[ \t]*(?:class |def |@|\Z))', code, re.DOTALL)
    if m:
        body = m.group(1)
        for line in body.splitlines():
            fm = re.match(r'[ \t]+(\w+)\s*:\s*([\w\[\], ]+?)\s*=\s*(.+)', line.rstrip())
            if not fm:
                continue
            name, type_str = fm.group(1).strip(), fm.group(2).strip()
            # Strip inline comment before parsing the default value
            default_raw = re.sub(r'\s*#.*$', '', fm.group(3)).strip()
            if name.startswith('_'):
                continue
            base_type = type_str.split('[')[0].strip().lower()
            try:
                if base_type == 'int':
                    value: object = int(default_raw)
                    field_type = 'int'
                elif base_type == 'float':
                    value = float(default_raw)
                    field_type = 'float'
                elif base_type == 'bool':
                    value = default_raw.strip().lower() == 'true'
                    field_type = 'bool'
                else:
                    value = default_raw.strip('"\'')
                    field_type = 'str'
            except (ValueError, AttributeError):
                value = default_raw.strip('"\'')
                field_type = 'str'
            if name == "max_loss" and environment_id != "usa":
                # The code's default (often the generated 1000.0) has no
                # currency. The trader must enter the limit themselves.
                value = ""
            params.append({"name": name, "type": field_type, "value": value})

    return {
        "class_name": metadata["class_name"],
        "legs": metadata["legs"],
        "params": params,
    }


def _clean_openai_code(text: str) -> str:
    text = text.strip()
    if text.startswith("```python"):
        text = text[9:]
    elif text.startswith("```"):
        text = text[3:]
    if text.endswith("```"):
        text = text[:-3]
    return text.strip()


def _get_strategy_method_source(code: str, method_name: str) -> str | None:
    """Return source text for method on the LumitecBaseStrategy subclass, if present."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return None

    strategy_class = None
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        for base in node.bases:
            if isinstance(base, ast.Name) and base.id == "LumitecBaseStrategy":
                strategy_class = node
                break
            if isinstance(base, ast.Attribute) and base.attr == "LumitecBaseStrategy":
                strategy_class = node
                break
        if strategy_class:
            break

    if not strategy_class:
        return None

    lines = code.splitlines()
    for node in strategy_class.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == method_name:
            if node.end_lineno is None:
                return None
            return "\n".join(lines[node.lineno - 1 : node.end_lineno])
    return None


def _check_market_data_lifecycle(code: str) -> list[str]:
    """Return lifecycle policy violations for quote/bar subscribe-unsubscribe symmetry."""
    errors: list[str] = []
    if not code:
        return errors

    quote_sub_present = bool(_QUOTE_SUB_RE.search(code))
    bar_sub_present = bool(_BAR_SUB_RE.search(code))

    if not (quote_sub_present or bar_sub_present):
        return errors

    on_stop_src = _get_strategy_method_source(code, "on_stop")
    if not on_stop_src:
        errors.append("on_stop is missing while market-data subscriptions are present")
        return errors

    if quote_sub_present and not _QUOTE_UNSUB_RE.search(on_stop_src):
        errors.append("Quote subscription found but matching quote unsubscription missing in on_stop")

    if bar_sub_present and not _BAR_UNSUB_RE.search(on_stop_src):
        errors.append("Bar subscription found but matching bar unsubscription missing in on_stop")

    return errors


# ─── Unified LLM helpers ─────────────────────────────────────────────────────

async def _stream_text(model: str, system: str, user: str, max_tokens: int = 16000, extended_output: bool = False) -> AsyncIterator[str]:
    """Yield text deltas from either Anthropic or OpenAI.

    extended_output=True adds the Anthropic 'output-128k-2025-02-19' beta to raise
    the output ceiling to ~64 K tokens for generation of large strategy files.
    Falls back silently to standard mode if the beta is rejected by the API.
    """
    if _provider(model) == "anthropic":
        kwargs: dict = dict(
            model=model,
            max_tokens=max_tokens,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}],
        )
        if extended_output:
            kwargs["betas"] = ["output-128k-2025-02-19"]
        try:
            async with _anthropic.messages.stream(**kwargs) as s:
                async for delta in s.text_stream:
                    yield delta
        except Exception as exc:
            if extended_output and ("beta" in str(exc).lower() or "betas" in str(exc).lower() or "400" in str(exc)):
                # Beta not available for this account/model — retry without it
                kwargs.pop("betas", None)
                async with _anthropic.messages.stream(**kwargs) as s:
                    async for delta in s.text_stream:
                        yield delta
            else:
                raise
    else:
        if not _openai:
            raise RuntimeError("No OpenAI API key configured")
        stream = await _openai.chat.completions.create(
            model=model, max_tokens=max_tokens,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            stream=True, temperature=0.1,
        )
        async for chunk in stream:
            delta = chunk.choices[0].delta.content if chunk.choices else None
            if delta:
                yield delta


async def _complete(model: str, system: str, user: str, json_mode: bool = False) -> str:
    """Single non-streaming completion from either provider. Returns full text."""
    if _provider(model) == "anthropic":
        sys_blocks = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
        if json_mode:
            sys_blocks.append({
                "type": "text",
                "text": "Respond with valid JSON only. No markdown fences, no explanation.",
            })
        resp = await _anthropic.messages.create(
            model=model, max_tokens=8096, system=sys_blocks,
            messages=[{"role": "user", "content": user}],
        )
        text = resp.content[0].text
        if json_mode:
            # Strip accidental markdown fences
            text = re.sub(r'^```(?:json)?\s*\n?', '', text.strip())
            text = re.sub(r'\n?```\s*$', '', text)
        return text
    else:
        if not _openai:
            raise RuntimeError("No OpenAI API key configured")
        kwargs: dict = dict(
            model=model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=0.0,
        )
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        resp = await _openai.chat.completions.create(**kwargs)
        return resp.choices[0].message.content or ""


def _iso(dt: datetime) -> str:
    """Convert a timezone-aware datetime to a UTC ISO 8601 string (Z suffix)."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ─── Simulation state ─────────────────────────────────────────────────────────

@dataclass
class SimulationState:
    position: int = 0
    realized_pnl: float = 0.0
    unrealized_pnl: float = 0.0
    total_fills: int = 0
    total_orders_submitted: int = 0
    total_orders_cancelled: int = 0
    total_orders_rejected: int = 0
    open_orders: dict = field(default_factory=dict)
    fills: list = field(default_factory=list)
    violations: list = field(default_factory=list)
    terminated: bool = False
    termination_reason: str | None = None
    termination_type: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


# ─── Phase 1: Generation ─────────────────────────────────────────────────────

async def _phase_claude_generate(
    intent: str,
    existing_code: str | None,
    strategy_name: str | None,
    system_prompt: str,
    generate_model: str,
    environment_id: str,
    turn: int = 1,
) -> AsyncIterator[dict]:
    """
    Stream any configured model to generate strategy code.
    Yields SSE events.
    Yields {"type": "_code_ready", "code": str, "intent_text": str} at the end.
    """
    if existing_code:
        label = strategy_name or "this strategy"
        if intent:
            # Fix Code path — surgical diff output
            user_content = (
                f"Trader's requested change: **{intent}**\n\n"
                f"Existing strategy ({label}):\n"
                f"```python\n{existing_code}\n```\n\n"
                "Respond with SEARCH/REPLACE blocks only — do NOT return the entire file. "
                "The SEARCH section must be an exact, verbatim copy of the lines you are replacing."
            )
        else:
            # Scaffold repair / review — full review allowed
            user_content = (
                f"Here is an existing strategy named **{label}**.\n\n"
                f"```python\n{existing_code}\n```\n\n"
                "Review this strategy following the 5-step generation process in your system prompt. "
                "Output the final (possibly improved) code in a ```python block."
            )
    else:
        user_content = (
            f"{intent}\n\n"
            "Follow the 5-step strategy generation process defined in your system prompt. "
            "When you have the final implementation (Step 4), output it in a ```python code block."
        )

    user_content = with_market_rules(user_content, environment_id)

    full_text = ""
    yield {"type": "thinking", "turn": turn, "model": generate_model}

    # Use extended output (64 K tokens) for Anthropic models — generation of large
    # strategy files can easily exceed the standard 8 K output token limit.
    # Falls back to standard mode automatically if the beta is unavailable.
    _extended = _provider(generate_model) == "anthropic"
    try:
        async for delta in _stream_text(generate_model, system_prompt, user_content,
                                        max_tokens=32000, extended_output=_extended):
            full_text += delta
            yield {"type": "text_delta", "delta": delta, "turn": turn, "model": generate_model}
    except Exception as exc:
        yield {"type": "error", "message": f"Generation failed ({generate_model}): {exc}"}
        return

    yield {"type": "turn_complete", "turn": turn, "stop_reason": "end_turn"}

    # ── Resolve final code ────────────────────────────────────────────────────
    # On the fix path (existing_code + intent) the LLM is instructed to return
    # SEARCH/REPLACE blocks rather than the full file.  Try that first; if the
    # output contains no blocks (or the LLM fell back to a full ```python block)
    # we fall through to the standard full-file extractor.
    is_fix_path = bool(existing_code and intent)
    applied_via_diff = False

    if is_fix_path:
        patched, n_applied, n_total = _apply_search_replace(existing_code, full_text)  # type: ignore[arg-type]
        if n_total > 0:
            if n_applied == n_total:
                # All blocks matched — validate the result parses as Python
                try:
                    ast.parse(patched)
                    code = patched
                    applied_via_diff = True
                    yield {
                        "type": "text_delta",
                        "delta": (
                            f"\n✏️ Applied {n_applied} SEARCH/REPLACE block"
                            f"{'s' if n_applied != 1 else ''} successfully.\n"
                        ),
                        "turn": turn,
                    }
                except SyntaxError:
                    # Patch produced invalid Python — warn and fall through
                    yield {
                        "type": "text_delta",
                        "delta": "\n⚠️ Diff produced invalid Python — falling back to full-file extraction.\n",
                        "turn": turn,
                    }
            else:
                # Partial match — some SEARCH sections didn't match even after normalisation
                yield {
                    "type": "text_delta",
                    "delta": (
                        f"\n⚠️ {n_applied}/{n_total} SEARCH/REPLACE blocks matched — "
                        "falling back to full-file extraction.\n"
                    ),
                    "turn": turn,
                }

    if not applied_via_diff:
        code = _extract_code_from_text(full_text) or existing_code or ""

    # ── Truncation guard (full-file path only) ────────────────────────────────
    # Skipped when the result was assembled from SEARCH/REPLACE blocks because
    # in that case we constructed the output ourselves — there is nothing to truncate.
    if not applied_via_diff and existing_code and code and code != existing_code:
        orig_line_count = len(existing_code.splitlines())
        new_line_count  = len(code.splitlines())
        line_ratio = new_line_count / max(orig_line_count, 1)

        # Collect method names in both versions
        _meth_re = re.compile(r'^\s+(?:async )?def (\w+)\(self', re.MULTILINE)
        orig_methods    = set(_meth_re.findall(existing_code))
        new_methods     = set(_meth_re.findall(code))
        missing_methods = orig_methods - new_methods

        # Truncation: output grew → cannot be a token-limit cut, skip method check.
        # Output shrank < 75% → hard revert regardless of method diff.
        # Output shrank 75-100% AND multiple methods vanished → likely truncation.
        is_truncated = line_ratio < 0.75 or (line_ratio < 1.0 and len(missing_methods) > 2)
        if is_truncated:
            detail = f"{new_line_count} lines vs {orig_line_count} original"
            if missing_methods:
                detail += f"; missing methods: {', '.join(sorted(missing_methods)[:6])}"
            yield {
                "type": "text_delta",
                "delta": (
                    f"\n\u26a0\ufe0f **Output truncated \u2014 reverting to original** ({detail}).\n\n"
                    "The LLM likely hit its output token limit before finishing the file.\n"
                    "The original strategy has been kept intact. To work around this:\n"
                    "\u2022 Split the change into smaller steps (one method at a time).\n"
                    "\u2022 Use a more specific, targeted instruction.\n"
                    "\u2022 Try a model with a higher output-token limit (e.g. Claude Opus).\n"
                ),
                "turn": turn,
            }
            code = existing_code  # revert — do not corrupt the strategy

    yield {"type": "_code_ready", "code": code, "intent_text": full_text}


# ─── Phase 2: OpenAI validation loop ─────────────────────────────────────────

async def _phase_openai_validate(
    code: str,
    validation_system: str,
    turn_offset: int,
    fix_model: str,
    environment_id: str,
    validation_profile: str = "prod",
) -> AsyncIterator[dict]:
    """
    Local pre-check + LLM fix loop, run during generation before the user has
    reviewed legs/params/time window. Only checks that are free and local
    (no network call) run here — e.g. market-data lifecycle shape.

    Full validation now happens only at actual submit time, against the real
    orchestrator (see _phase_submit's submit-then-retry loop) — there is no
    standalone HTTP validate endpoint in the real deployment to call earlier
    than that (the validator Lambda is only reachable via IAM-restricted
    invoke, from inside the orchestrator/strategy_server Lambdas).

    Yields SSE events.
    Yields {"type": "_validation_done", "passed": bool, "code": str} at the end.
    """
    last_error = ""
    for attempt in range(MAX_VALIDATION_ATTEMPTS):
        turn = turn_offset + attempt + 1

        yield {"type": "tool_executing", "name": "validate_strategy", "turn": turn}
        local_errors = _check_market_data_lifecycle(code)
        if local_errors:
            failed = True
            duration_ms = 0
            content = "Errors:\n" + "\n".join(f"- [market_data_lifecycle] {msg}" for msg in local_errors)
        else:
            failed = False
            duration_ms = 0
            content = "Local pre-check passed. Full validation runs at submit time."

        yield {
            "type": "tool_result",
            "id": f"val_{attempt}",
            "name": "validate_strategy",
            "content": content[:2000],
            "duration_ms": duration_ms,
            "turn": turn,
            "failed": failed,
        }

        if not failed:
            yield {"type": "_validation_done", "passed": True, "code": code}
            return

        last_error = content

        # Validation failed — emit errors as visible text
        yield {
            "type": "text_delta",
            "delta": f"\n**Validation attempt {attempt + 1} failed:**\n```\n{content[:1000]}\n```\n",
            "turn": turn,
        }

        yield {"type": "thinking", "turn": turn, "model": fix_model}

        try:
            fixed_text = await _complete(
                fix_model, validation_system,
                with_market_rules(
                    f"CURRENT CODE:\n```python\n{code}\n```\n\n"
                    f"VALIDATION ERROR:\n{content}\n\n"
                    "Return the corrected Python code only.",
                    environment_id,
                ),
            )
            fixed = _clean_openai_code(fixed_text)
            if fixed:
                code = fixed
                # Emit tool_call so App.tsx updates the code panel
                yield {
                    "type": "tool_call",
                    "id": f"fix_{attempt}",
                    "name": "validate_strategy",
                    "input": {"code": code},
                    "turn": turn,
                }
        except Exception as exc:
            yield {"type": "tool_error", "id": f"fix_{attempt}", "name": "openai_fix",
                   "error": str(exc), "duration_ms": 0, "turn": turn}
            yield {"type": "_validation_done", "passed": False, "code": code}
            return

    yield {"type": "_validation_done", "passed": False, "code": code, "last_error": last_error}


# ─── Phase 2b: Test scenario generation ──────────────────────────────────────

async def _phase_generate_test_scenarios(
    code: str,
    intent: str,
    testing_system: str,
    model: str,
    turn: int,
) -> AsyncIterator[dict]:
    """
    Use the testing model to generate structured test scenarios from the strategy code.
    Yields SSE events.
    Yields {"type": "_scenarios_ready", "scenarios": list} at the end.
    """
    yield {"type": "thinking", "turn": turn, "model": model}
    user = (
        f"Strategy intent: {intent[:500]}\n\n"
        f"Strategy code:\n```python\n{code}\n```\n\n"
        "Generate test scenarios as JSON."
    )
    try:
        raw = await _complete(model, testing_system, user, json_mode=True)
        data = json.loads(raw)
        scenarios = data.get("scenarios", [])
    except Exception as exc:
        yield {"type": "text_delta", "delta": f"\n**Test scenario generation failed:** {exc}\n", "turn": turn}
        yield {"type": "_scenarios_ready", "scenarios": []}
        return

    yield {
        "type": "text_delta",
        "delta": f"\n**Generated {len(scenarios)} test scenario(s):** " +
                 ", ".join(s.get("name", f"scenario_{i}") for i, s in enumerate(scenarios)) + "\n",
        "turn": turn,
    }
    yield {"type": "_scenarios_ready", "scenarios": scenarios}


# ─── Phase 2c: Scenario reasoning test ───────────────────────────────────────

async def _phase_reason_test_scenarios(
    code: str,
    scenarios: list,
    reasoning_system: str,
    model: str,
    turn: int,
) -> AsyncIterator[dict]:
    """
    For each scenario, ask the model to reason through the strategy's behaviour and return pass/fail.
    Yields SSE events.
    Yields {"type": "_reasoning_done", "passed": bool, "failures": list[str]} at the end.
    """
    failures: list[str] = []

    for i, scenario in enumerate(scenarios):
        scenario_turn = turn + i
        name = scenario.get("name", f"scenario_{i}")
        yield {"type": "thinking", "turn": scenario_turn, "model": model}

        # Fill the [code] and [scenario] placeholders from the prompt template
        user = (
            reasoning_system
            .replace("[code]", f"```python\n{code}\n```")
            .replace("[scenario]", json.dumps(scenario, indent=2))
        )
        # If placeholders weren't present (bare prompt), fall back to inline format
        if "[code]" not in reasoning_system and "[scenario]" not in reasoning_system:
            user = (
                f"Strategy code:\n```python\n{code}\n```\n\n"
                f"Scenario:\n{json.dumps(scenario, indent=2)}\n\n"
                + reasoning_system
            )

        try:
            result = await _complete(model, "", user)
        except Exception as exc:
            yield {"type": "text_delta", "delta": f"\n**Reasoning failed for {name}:** {exc}\n", "turn": scenario_turn}
            continue

        passed = "pass" in result.lower() and "fail" not in result.lower()
        status = "PASS" if passed else "FAIL"
        yield {
            "type": "text_delta",
            "delta": f"\n**[{status}] {name}**\n{result}\n",
            "turn": scenario_turn,
        }
        if not passed:
            failures.append(f"{name}: {result[:300]}")

    all_passed = len(failures) == 0
    yield {"type": "_reasoning_done", "passed": all_passed, "failures": failures}


# ─── Phase 3: Submit ──────────────────────────────────────────────────────────

def _unnest_config_classes(code: str) -> str:
    """
    If GPT nested Config or ConfigParams inside the strategy class, extract them
    to top-level so the supervisor can find them.
    """
    lines = code.splitlines()

    # Find the strategy class line (class Foo(LumitecBaseStrategy):)
    strategy_start = None
    for i, line in enumerate(lines):
        if re.match(r'^class \w+\(LumitecBaseStrategy\)', line):
            strategy_start = i
            break

    if strategy_start is None:
        return code  # nothing to fix

    # Find nested Config and ConfigParams blocks inside the strategy class
    # They appear as "    class Config..." or "    @dataclass...\n    class ConfigParams..."
    extracted: list[str] = []
    new_lines: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        # Detect nested class definitions inside strategy (indented with 4 spaces)
        if i > strategy_start and re.match(r'^    class (Config\(LumitecStrategyConfig\)|ConfigParams)', line):
            # Collect the full indented block
            block = []
            # Check if there's a decorator line just before (e.g. @dataclass)
            if new_lines and new_lines[-1].strip().startswith('@'):
                decorator = new_lines.pop()
                block.append(decorator.strip())
            block.append(line.strip())
            i += 1
            while i < len(lines) and (lines[i].startswith('        ') or lines[i].strip() == ''):
                block.append(lines[i][4:] if lines[i].startswith('    ') else lines[i])
                i += 1
            extracted.append('\n'.join(block))
            continue
        new_lines.append(line)
        i += 1

    if not extracted:
        return code  # no nesting found

    # Insert extracted classes before the strategy class
    result: list[str] = []
    for j, line in enumerate(new_lines):
        if j == strategy_start:
            for block in extracted:
                result.append(block)
                result.append('')
        result.append(line)

    print(f"[unnest] extracted {len(extracted)} nested class(es) to top-level", flush=True)
    return '\n'.join(result)


_DEV_VALIDATION_PROFILES = {"dev", "development", "research"}


def _normalize_validation_profile(profile: str | None) -> str:
    """Map a caller-supplied validation profile onto the validator's two profiles.

    ``dev`` / ``development`` / ``research`` (case-insensitive) all mean the
    permissive ``development`` profile; anything else (including ``prod`` and the
    ``None``/omitted default) maps to ``production``.
    """
    if profile and profile.strip().lower() in _DEV_VALIDATION_PROFILES:
        return "development"
    return "production"


async def _phase_submit(
    code: str,
    metadata: dict,
    start_iso: str,
    end_iso: str,
    uid8: str,
    turn: int,
    account_id: str,
    trader_id: str,
    supervisor_id: str,
    auth_header: str,
    environment: Environment,
    strategy_params: dict | None = None,
    validation_profile: str = "prod",
    max_loss_confirmation: dict | None = None,
) -> AsyncIterator[dict]:
    """
    Constructs the submit payload and submits to this environment's Orchestrator.

    The submit_strategy tool_call is yielded BEFORE each request. The caller
    saves the run record then, and closes this generator if it can't, so that
    request is never sent. Don't move the request above that yield.

    There is no standalone HTTP validate endpoint against real infra (the
    validator Lambda is only reachable via IAM-restricted invoke, from
    inside the orchestrator/strategy_server Lambdas) — the orchestrator's
    own submit endpoint validates inline_code submissions server-side and
    returns 422 with structured errors BEFORE anything reaches the
    supervisor, so a failed attempt has no side effects. If a 422 has the
    validator's own errors, this feeds them to the LLM fix prompt and
    resubmits, up to MAX_VALIDATION_ATTEMPTS times. Any other 422 stops here,
    with no rewrite and no retry.

    Order-safety checks (see order_safety.py) run before every attempt, so
    AI-rewritten code is checked too. max_loss_confirmation is only for those
    checks and is never sent to the orchestrator.

    Yields SSE events.
    Yields {"type": "_submit_done", "success": bool, "strategy_id": str|None} at the end.
    """
    # Auto-fix: extract nested Config/ConfigParams to top-level if GPT nested them
    code = _unnest_config_classes(code)

    local_errors = _check_market_data_lifecycle(code)
    if local_errors:
        gate_content = "Errors:\n" + "\n".join(f"- [market_data_lifecycle] {msg}" for msg in local_errors)
        yield {
            "type": "tool_result",
            "id": "submit_gate",
            "name": "validate_strategy",
            "content": gate_content[:2000],
            "duration_ms": 0,
            "turn": turn,
            "failed": True,
        }
        yield {
            "type": "text_delta",
            "delta": f"\n**Cannot submit — validation failed:**\n```\n{gate_content[:1500]}\n```",
            "turn": turn,
        }
        yield {"type": "_submit_done", "success": False, "strategy_id": None}
        return

    if not metadata.get("objective"):
        gate_content = (
            "Could not resolve this strategy's objective — the strategy_server "
            "preview call failed or returned no objective. Check strategy_server "
            "connectivity before retrying; the orchestrator rejects a submission "
            "with no resolved objective."
        )
        yield {
            "type": "tool_result",
            "id": "submit_gate",
            "name": "validate_strategy",
            "content": gate_content,
            "duration_ms": 0,
            "turn": turn,
            "failed": True,
        }
        yield {
            "type": "text_delta",
            "delta": f"\n**Cannot submit — {gate_content}**",
            "turn": turn,
        }
        yield {"type": "_submit_done", "success": False, "strategy_id": None}
        return

    missing = [
        str(leg.get("leg_id") or "?") for leg in metadata["legs"]
        if not str(leg.get("symbol") or "").strip()
    ]
    if missing:
        gate_content = f"Enter a symbol in LEGS for: {', '.join(missing)}. Nothing was submitted."
        yield {
            "type": "tool_result",
            "id": "submit_gate",
            "name": "validate_strategy",
            "content": gate_content,
            "duration_ms": 0,
            "turn": turn,
            "failed": True,
        }
        yield {
            "type": "text_delta",
            "delta": f"\n**Cannot submit — {gate_content}**",
            "turn": turn,
        }
        yield {"type": "_submit_done", "success": False, "strategy_id": None}
        return

    class_name = metadata["class_name"]
    strategy_id = f"{class_name}-{uid8}-{account_id}"
    headers = {"Authorization": auth_header} if auth_header else {}
    fixing_system = _load_fixing_system()
    submit_url = f"{environment.orchestrator_url}/v1/supervisors/{supervisor_id}/strategies/submit"

    for attempt in range(MAX_VALIDATION_ATTEMPTS):
        attempt_turn = turn + attempt

        # Extract and move Config before the strategy class if GPT emitted it out of order
        has_config = 'class Config(LumitecStrategyConfig)' in code
        config_pos = code.find('class Config(LumitecStrategyConfig)')
        strategy_pos = code.find('class ' + class_name)
        if has_config and config_pos > strategy_pos:
            config_match = re.search(r'(class Config\(LumitecStrategyConfig\).*?)(?=\n\n|\nclass |\Z)', code, re.DOTALL)
            if config_match:
                config_block = config_match.group(1)
                code = code[:config_match.start()] + code[config_match.end():]
                strategy_match = re.search(r'\nclass ' + re.escape(class_name), code)
                if strategy_match:
                    code = code[:strategy_match.start()] + '\n\n' + config_block + code[strategy_match.start():]

        problems = submit_problems(
            environment.id,
            code=code,
            legs=metadata["legs"],
            strategy_params=strategy_params,
            start_time=start_iso,
            end_time=end_iso,
            max_loss_confirmation=max_loss_confirmation,
        )
        if problems:
            when = " after the AI rewrite" if attempt else ""
            gate_content = f"{environment.label} safety checks failed{when}. This attempt wasn't sent:\n" + "\n".join(
                f"- {problem}" for problem in problems)
            yield {
                "type": "tool_result",
                "id": "submit_gate",
                "name": "validate_strategy",
                "content": gate_content[:2000],
                "duration_ms": 0,
                "turn": attempt_turn,
                "failed": True,
            }
            yield {
                "type": "text_delta",
                "delta": f"\n**Cannot submit:**\n```\n{gate_content[:2000]}\n```",
                "turn": attempt_turn,
            }
            yield {"type": "_submit_done", "success": False, "strategy_id": None}
            return

        config = {
            "strategy_name": class_name,
            "strategy_class": class_name,
            "strategy_id": strategy_id,
            "submission_method": "inline_code",
            "account_id": account_id,
            "trader_id": trader_id,
            "supervisor_id": supervisor_id,
            "objective": metadata["objective"],
            "code": code,
            "correlation_id": f"studio-submit-{uid8}-{attempt}",
            "duration_minutes": 10,
            "order_mode": "single",
            "log_trades": False,
            "log_quotes": True,
            "strategy_params": strategy_params or {},
            "legs": metadata["legs"],
            "start_time": start_iso,
            "end_time": end_iso,
            "validation_profile": _normalize_validation_profile(validation_profile),
        }

        # Emit tool_call so App.tsx updates step indicator and code panel
        yield {
            "type": "tool_call",
            "id": f"submit_{attempt}",
            "name": "submit_strategy",
            "input": config,
            "turn": attempt_turn,
        }

        yield {"type": "tool_executing", "name": "submit_strategy", "turn": attempt_turn}
        t0 = time.monotonic()
        try:
            print(f"[submit] attempt={attempt} environment={environment.id} strategy_id={strategy_id} supervisor_id={supervisor_id} POST {submit_url}", flush=True)
            async with httpx.AsyncClient() as client:
                response = await client.post(submit_url, json=config, headers=headers, timeout=30.0)
            duration_ms = int((time.monotonic() - t0) * 1000)
            content = response.text
            print(f"[submit] HTTP {response.status_code} content={content[:300]}", flush=True)
        except Exception as exc:
            duration_ms = int((time.monotonic() - t0) * 1000)
            print(f"[submit] EXCEPTION: {exc}", flush=True)
            yield {"type": "tool_error", "id": f"submit_{attempt}", "name": "submit_strategy",
                   "error": str(exc), "duration_ms": duration_ms, "turn": attempt_turn}
            yield {"type": "_submit_done", "success": False, "strategy_id": None}
            return

        if response.status_code == 422:
            try:
                err_body = response.json()
                err_body = err_body.get("detail", err_body) if isinstance(err_body, dict) else err_body
            except Exception:
                err_body = {"message": content[:1000]}
            errors = validator_errors(err_body)
            if errors:
                error_content = "Errors:\n" + "\n".join(f"- [{e['phase']}] {e['message']}" for e in errors)
            elif isinstance(err_body, str):
                error_content = err_body
            else:
                # Not a format we know, so show all of it
                error_content = json.dumps(err_body, ensure_ascii=False, default=str)

            yield {
                "type": "tool_result",
                "id": f"submit_{attempt}",
                "name": "submit_strategy",
                "content": error_content[:2000],
                "duration_ms": duration_ms,
                "turn": attempt_turn,
                "failed": True,
            }

            if not errors:
                # Rewriting code can't fix this, and could break a valid strategy
                yield {
                    "type": "text_delta",
                    "delta": (
                        "\n**Submit rejected (HTTP 422). The code wasn't changed and this wasn't retried:**\n"
                        f"```\n{error_content[:1500]}\n```"
                    ),
                    "turn": attempt_turn,
                }
                yield {"type": "_submit_done", "success": False, "strategy_id": None}
                return

            if attempt == MAX_VALIDATION_ATTEMPTS - 1:
                yield {
                    "type": "text_delta",
                    "delta": f"\n**Submit failed after {MAX_VALIDATION_ATTEMPTS} attempts — validation errors:**\n```\n{error_content[:1500]}\n```",
                    "turn": attempt_turn,
                }
                yield {"type": "_submit_done", "success": False, "strategy_id": None}
                return

            yield {
                "type": "text_delta",
                "delta": f"\n**Submit attempt {attempt + 1} failed validation:**\n```\n{error_content[:1000]}\n```\n",
                "turn": attempt_turn,
            }
            yield {"type": "thinking", "turn": attempt_turn, "model": DEFAULT_VALIDATE_MODEL}
            try:
                fixed_text = await _complete(
                    DEFAULT_VALIDATE_MODEL, fixing_system,
                    with_market_rules(
                        f"CURRENT CODE:\n```python\n{code}\n```\n\n"
                        f"VALIDATION ERROR (from submission attempt {attempt + 1}):\n{error_content}\n\n"
                        "Return the corrected Python code only.",
                        environment.id,
                    ),
                )
                fixed = _clean_openai_code(fixed_text)
                if fixed:
                    # The fix loop's patch can itself re-nest Config/ConfigParams
                    # (e.g. adding a missing Config class indented inside the
                    # strategy class) — _unnest_config_classes only ran once,
                    # before this loop started, so without re-running it here a
                    # newly-nested class goes uncaught and every remaining
                    # attempt resubmits the same still-broken code.
                    code = _unnest_config_classes(fixed)
                    yield {
                        "type": "tool_call",
                        "id": f"fix_{attempt}",
                        "name": "validate_strategy",
                        "input": {"code": code},
                        "turn": attempt_turn,
                    }
            except Exception as exc:
                yield {"type": "tool_error", "id": f"fix_{attempt}", "name": "openai_fix",
                       "error": str(exc), "duration_ms": 0, "turn": attempt_turn}
                yield {"type": "_submit_done", "success": False, "strategy_id": None}
                return
            continue

        # Parse response to check success — avoid string matching on JSON formatting
        try:
            resp_json = response.json()
            submit_ok = response.status_code in (200, 201) and resp_json.get("status") == "success"
        except Exception:
            submit_ok = False

        yield {
            "type": "tool_result",
            "id": f"submit_{attempt}",
            "name": "submit_strategy",
            "content": content[:2000],
            "duration_ms": duration_ms,
            "turn": attempt_turn,
            "failed": not submit_ok,
        }

        if submit_ok:
            yield {"type": "strategy_submitted", "strategy_id": strategy_id}
            yield {"type": "_submit_done", "success": True, "strategy_id": strategy_id}
        else:
            yield {
                "type": "text_delta",
                "delta": f"\n**Submit failed:**\n```\n{content[:1500]}\n```\n",
                "turn": attempt_turn,
                "model": "GPT",
            }
            yield {"type": "_submit_done", "success": False, "strategy_id": None}
        return


# ─── Phase 4: OpenAI simulation monitor ──────────────────────────────────────

_TERMINAL_EVENTS = {
    "strategy.stopped":   None,       # termination_type resolved via stop_reason
    "strategy.failed":    "FAILED",
    "strategy.completed": "COMPLETED",
    "strategy.expired":   "EXPIRED",
}

# Maps stop_reason field (from FORCED_STOP event) to enriched termination_type.
# MANUAL is the retired legacy value — treat same as COMPLETED.
_STOP_REASON_TO_TYPE = {
    "COMPLETED": "COMPLETED",
    "USER":      "STOPPED_BY_USER",
    "RISK":      "STOPPED_RISK",
    "SYSTEM":    "STOPPED_SYSTEM",
    "TIME":      "STOPPED_SESSION_END",
    "ERROR":     "FAILED",
    "MANUAL":    "COMPLETED",   # retired — legacy events only
}


def _extract_stop_reason(content: str) -> str | None:
    """Extract stop_reason value from a raw stream_events string."""
    m = re.search(r'"stop_reason"\s*:\s*"([^"]+)"', content)
    if not m:
        m = re.search(r"stop_reason[=:\s]+([A-Z]+)", content)
    return m.group(1).upper() if m else None


def _resolve_termination_type(terminal_str: str, content: str) -> str:
    """Return enriched termination_type for a detected terminal event."""
    if terminal_str == "strategy.stopped":
        stop_reason = _extract_stop_reason(content)
        # A missing or unrecognized reason isn't evidence of a failure, or of a
        # user stop. Real failures arrive as strategy.failed or reason ERROR.
        return _STOP_REASON_TO_TYPE.get(stop_reason or "", "STOPPED_UNKNOWN")
    return _TERMINAL_EVENTS[terminal_str] or "FAILED"


# ─── Orchestrator ─────────────────────────────────────────────────────────────

async def run_strategy_workflow(
    intent: str,
    environment: Environment,
    strategy_name: str | None = None,
    existing_code: str | None = None,
    workflow_mode: str = "fast",
    generate_model: str | None = None,
    validate_model: str | None = None,
    monitor_model: str | None = None,
    validation_profile: str = "prod",
    auth_header: str = "",
) -> AsyncIterator[dict]:
    """
    Main entry point. Yields SSE-ready dicts.

    workflow_mode:
      "fast" → Phase 1 → 2 → 5  (generate, validate, submit)
      "full" → Phase 1 → 2 → 3 → 4 → 5  (+ test scenarios + evaluate behavior)
    Monitoring is handled by the SSE relay in main.py after strategy_submitted.
    """
    gen_model = generate_model or DEFAULT_GENERATE_MODEL
    val_model = validate_model or DEFAULT_VALIDATE_MODEL

    is_fix_path       = bool(existing_code and intent.strip())
    phase1_system     = _load_editing_system() if is_fix_path else _load_generation_system()
    claude_system     = _load_generation_system()  # always full generation for scaffold repair
    validation_system = _load_fixing_system()
    testing_system    = _load_testing_system()
    reasoning_system  = _load_reasoning_system()

    try:
        yield {"type": "tools_ready", "tools": STUDIO_TOOLS, "count": len(STUDIO_TOOLS)}

        uid8 = uuid.uuid4().hex[:8]

        # ── Phase 1: Generate ──────────────────────────────────────
        code = existing_code or ""
        intent_text = intent
        claude_turn = 0

        # Run Phase 1 when:
        #   - no existing_code  → generate from scratch
        #   - existing_code + intent → Fix Code path: LLM applies the fix description to the code
        # Skip when existing_code but no intent → pass code straight to validation as-is
        if not existing_code or intent.strip():
            async for event in _phase_claude_generate(
                intent, existing_code, strategy_name, phase1_system, gen_model, environment.id, turn=1
            ):
                if event["type"] == "_code_ready":
                    code        = event["code"]
                    intent_text = event["intent_text"]
                    claude_turn = 1
                else:
                    yield event

        if not code:
            yield {"type": "error", "message": "Failed to extract strategy code from Claude output"}
            return

        scaffold_issues = _generation_scaffold_issues(code)
        if scaffold_issues:
            repair_intent = (
                "The previous draft is missing required strategy scaffold elements. "
                "Rewrite the complete file so it includes the exact required header, "
                "top-level Config class, top-level ConfigParams dataclass, and all mandatory risk fields. "
                "Preserve the strategy logic where possible, but return the full corrected file. "
                f"Missing items: {'; '.join(scaffold_issues)}"
            )
            repaired_code = ""
            async for event in _phase_claude_generate(
                repair_intent, code, strategy_name, claude_system, gen_model, environment.id, turn=2
            ):
                if event["type"] == "_code_ready":
                    repaired_code = event["code"]
                    intent_text = event["intent_text"]
                    claude_turn = 2
                else:
                    yield event

            if repaired_code:
                repaired_issues = _generation_scaffold_issues(repaired_code)
                if repaired_issues:
                    repaired_code = _patch_generation_scaffold(repaired_code, repaired_issues)
                    repaired_issues = _generation_scaffold_issues(repaired_code)
                if repaired_issues:
                    yield {
                        "type": "error",
                        "message": (
                            "Generated strategy is missing required scaffold after repair: "
                            + "; ".join(repaired_issues)
                        ),
                    }
                    return
                code = repaired_code
            else:
                yield {"type": "error", "message": "Failed to repair missing strategy scaffold"}
                return

        metadata = await _extract_metadata(code, environment.id, auth_header=auth_header)

        # ── Phase 2: Validate + fix ────────────────────────────────
        validated = False
        last_error = ""
        async for event in _phase_openai_validate(
            code, validation_system, turn_offset=claude_turn, fix_model=val_model,
            environment_id=environment.id,
            validation_profile=validation_profile,
        ):
            if event["type"] == "_validation_done":
                validated  = event["passed"]
                code       = event["code"]
                last_error = event.get("last_error", "")
            else:
                yield event

        summary_turn = claude_turn + MAX_VALIDATION_ATTEMPTS + 1

        if not validated:
            msg = "Validation failed after maximum attempts. Cannot submit."
            if last_error:
                msg += f"\n\nLast error:\n```\n{last_error[:1500]}\n```"
            yield {"type": "text_delta", "delta": msg, "turn": summary_turn}
            yield {"type": "turn_complete", "turn": summary_turn, "stop_reason": "end_turn"}
            yield {"type": "done"}
            return

        # ── Phase 3: Test scenarios (full only) ────────────────────
        scenarios: list = []
        test_turn = summary_turn + 1
        print(f"[workflow] mode={workflow_mode} validated={validated} proceeding to phase 3", flush=True)
        if workflow_mode == "full":
            async for event in _phase_generate_test_scenarios(
                code, intent_text, testing_system, val_model, test_turn
            ):
                if event["type"] == "_scenarios_ready":
                    scenarios = event["scenarios"]
                else:
                    yield event

        # ── Phase 4: Evaluate behavior (full only) ─────────────────
        reasoning_turn = test_turn + 1
        print(f"[workflow] phase 4: scenarios={len(scenarios)}", flush=True)
        if workflow_mode == "full" and scenarios:
            async for event in _phase_reason_test_scenarios(
                code, scenarios, reasoning_system, val_model, reasoning_turn
            ):
                if event["type"] != "_reasoning_done":
                    yield event

        # ── Phase 5: Emit params_ready — frontend handles explicit submission ─
        # strategy_params must always be explicitly provided by the caller;
        # we never silently infer them. Parse the code here and hand the
        # defaults to the frontend so the user can review/edit before submit.
        params_turn = (reasoning_turn + 1) if workflow_mode == "full" else (summary_turn + 1)
        parsed = await _parse_submission(code, environment.id, auth_header=auth_header)
        yield {
            "type": "params_ready",
            "code": code,
            "class_name": parsed["class_name"],
            "legs": parsed["legs"],
            "params": parsed["params"],
            "turn": params_turn,
        }
        yield {"type": "turn_complete", "turn": params_turn, "stop_reason": "end_turn"}
        yield {"type": "done"}

    except BaseException as exc:
        import traceback
        traceback.print_exc()
        root = exc
        while isinstance(root, BaseExceptionGroup):
            root = root.exceptions[0]
        yield {"type": "error", "message": f"{type(root).__name__}: {root}"}


# ─── Resubmit workflow (skip generation + validation) ────────────────────────

async def run_resubmit_workflow(
    code: str,
    legs: list[dict],
    strategy_params: dict,
    account_id: str,
    trader_id: str,
    supervisor_id: str,
    auth_header: str,
    environment: Environment,
    monitor_model: str | None = None,
    start_time: str | None = None,
    end_time: str | None = None,
    validation_profile: str = "prod",
    max_loss_confirmation: dict | None = None,
) -> AsyncIterator[dict]:
    """
    Re-submit flow: submits to the real Orchestrator, which validates
    inline_code submissions server-side (see _phase_submit's submit-then-retry
    loop — there is no separate pre-submit validate call against real infra).
    Skips Phase 1 (generation) — uses the code already in the editor.
    """

    # NYSE hours are only a default for USA. Anywhere else, a missing time stays
    # blank, so the order-safety checks reject it instead of guessing.
    start_iso, end_iso = start_time or "", end_time or ""
    if environment.id == "usa":
        ET = ZoneInfo("America/New_York")
        today_et = datetime.now(ET).date()
        start_iso = start_iso or _iso(datetime(today_et.year, today_et.month, today_et.day, 9, 30, 0, tzinfo=ET))
        end_iso = end_iso or _iso(datetime(today_et.year, today_et.month, today_et.day, 16, 0, 0, tzinfo=ET))
    uid8 = uuid.uuid4().hex[:8]

    try:
        metadata = await _extract_metadata(code, environment.id, auth_header=auth_header)
        metadata["legs"] = legs  # user-supplied legs override extracted ones

        local_errors = _check_market_data_lifecycle(code)
        if local_errors:
            _val_content = "Errors:\n" + "\n".join(f"- [market_data_lifecycle] {msg}" for msg in local_errors)
            yield {
                "type": "tool_result",
                "id": "resubmit_val",
                "name": "validate_strategy",
                "content": _val_content[:2000],
                "duration_ms": 0,
                "turn": 1,
                "failed": True,
            }
            yield {
                "type": "text_delta",
                "delta": f"\n**Resubmit blocked — validation failed:**\n```\n{_val_content[:1500]}\n```",
                "turn": 1,
            }
            yield {"type": "turn_complete", "turn": 1, "stop_reason": "end_turn"}
            yield {"type": "done"}
            return

        yield {"type": "text_delta", "delta": "**Resubmitting with updated legs and parameters…**\n", "turn": 1}

        # Submit via Orchestrator REST API — validates server-side, auto-fix
        # retries on 422 (see _phase_submit)
        strategy_id = None
        # aclosing: if the caller closes this workflow, close the submit phase
        # right away too, before it can send anything.
        async with aclosing(_phase_submit(
            code, metadata, start_iso, end_iso, uid8, turn=1,
            account_id=account_id, trader_id=trader_id, supervisor_id=supervisor_id,
            auth_header=auth_header,
            environment=environment,
            strategy_params=strategy_params,
            validation_profile=validation_profile,
            max_loss_confirmation=max_loss_confirmation,
        )) as submit_events:
            async for event in submit_events:
                if event["type"] == "_submit_done":
                    strategy_id = event["strategy_id"] if event["success"] else None
                else:
                    yield event

        if not strategy_id:
            yield {"type": "text_delta", "delta": "Resubmission failed.", "turn": 1}
            yield {"type": "turn_complete", "turn": 1, "stop_reason": "end_turn"}
            yield {"type": "done"}
            return

        # Workflow ends here — monitoring is handled via SSE relay in main.py
        yield {"type": "turn_complete", "turn": 1, "stop_reason": "end_turn"}
        yield {"type": "done"}

    except GeneratorExit:
        raise  # the caller closed us; yielding an error here would break that
    except BaseException as exc:
        import traceback
        traceback.print_exc()
        root = exc
        while isinstance(root, BaseExceptionGroup):
            root = root.exceptions[0]
        yield {"type": "error", "message": f"{type(root).__name__}: {root}"}


def _default_summary(state: dict) -> str:
    return (
        f"Simulation complete. "
        f"Final position: {state.get('position', 0)}. "
        f"Realized P&L: {format_money(state.get('realized_pnl', 0.0), state.get('currency'))}. "
        f"Total fills: {state.get('total_fills', 0)}. "
        f"Termination: {state.get('termination_type', 'unknown')}."
    )


# Termination types that represent a clean stop — any open_orders remaining in
# the final state are stale (the supervisor cancels them as part of the stop
# sequence, but those events arrive after strategy.stopped and are never polled).
_CLEAN_TERMINATION_TYPES = {"COMPLETED", "STOPPED_BY_USER", "STOPPED_SESSION_END", "STOPPED_SYSTEM"}


def _prepare_final_state(state: dict) -> dict:
    """
    Return a copy of final monitor state ready for the summary LLM.
    For clean terminations, clear open_orders — they are stale because the
    supervisor's order cancellations arrive after strategy.stopped and the
    polling loop has already exited.
    """
    s = dict(state)
    if s.get("termination_type") in _CLEAN_TERMINATION_TYPES:
        s["open_orders"] = {}
    return s


_SUMMARY_SYSTEM_PROMPT = """Write a concise 3-5 sentence summary of a live trading strategy simulation.

Rules:
- Be specific: name the strategy, quote fill counts, prices, and P&L figures exactly as given.
- Do NOT mention open_orders — by the time the strategy stops, all orders have been cancelled or expired by the supervisor.
- Interpret termination_type correctly:
    COMPLETED          → strategy finished its own objective cleanly — positive outcome
    STOPPED_BY_USER    → operator stopped the strategy externally — neutral, not an error
    STOPPED_SESSION_END → session window expired, supervisor hard-stopped the strategy — expected
    STOPPED_SYSTEM     → supervisor stopped the strategy as part of a controlled sequence — not an error
    STOPPED_RISK       → a risk limit fired and stopped the strategy — describe which limit from the reason field
    FAILED             → something went wrong — describe the error
- Realized P&L of 0 on an execution strategy (TWAP, peg, etc.) is normal — these strategies are not P&L-seeking.
- Do not speculate about future activity. The strategy has stopped."""
