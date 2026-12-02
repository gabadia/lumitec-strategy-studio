"""
Checks made before an order can be sent, and the rule for when AI may rewrite
rejected code. Pure functions: no network, files or model calls.

The NUAM checks run before every submit attempt, including after each AI
rewrite. USA skips them, so its behavior doesn't change.

Limits: fixed_decimal_prices() only finds Price.from_str(f"...:.Nf"). It can't
see round(x, 2), str.format(), or a string formatted earlier, so traders still
need to review price code. Nothing here checks that a quote is recent or that
a price matches the instrument's minimum step.
"""
from __future__ import annotations

import ast
import math
import re
from datetime import datetime
from typing import Any

NUAM_CURRENCIES = ("CLP", "USD")
VALIDATOR_PHASES = {"syntax", "security", "structure", "risk", "runtime"}

_FIXED_DECIMALS = re.compile(r"\.\d+[fF]$")

_NUAM_MARKET_RULES = """MARKET RULES FOR THIS REQUEST (NUAM). These override any US example or default:
- Currency depends on the instrument (CLP or USD). Every money amount, including max_loss, is in the instrument's currency. Never assume dollars and never convert currencies.
- All legs must use the same currency.
- Never assume US symbols or US trading hours. Get symbols from self.legs, and use the base-class session helpers instead of hardcoded hours.
- Never hardcode a number of price decimals. Subscribe to quotes for every symbol you send limit orders for. Use quote.bid_price.precision from a live quote for the SAME symbol: Price.from_str(f"{value:.{precision}f}"). If there is no quote, do not order. Never use the currency's decimals, a MID bar or a midpoint for precision.
- Keep max_loss in both Config and ConfigParams. Its value in code is only a placeholder: the trader enters and confirms the real limit before every submit."""


def market_rules(environment_id: str) -> str:
    """Rules added to the USER message of AI code requests, so the cached
    system prompts stay the same for every environment. USA adds nothing: its
    environment also includes non-US supervisors, so it can't assume dollars."""
    return _NUAM_MARKET_RULES if environment_id == "nuam" else ""


def with_market_rules(user_message: str, environment_id: str) -> str:
    rules = market_rules(environment_id)
    return f"{rules}\n\n{user_message}" if rules else user_message


# ── Prices ───────────────────────────────────────────────────────────────

def _fixed_spec(spec: ast.expr | None) -> bool:
    """True for a spec like ".2f", including ".{2}f". False for ".{p}f"."""
    if not isinstance(spec, ast.JoinedStr):
        return False
    text = ""
    for part in spec.values:
        if isinstance(part, ast.FormattedValue):
            part = part.value
        if not isinstance(part, ast.Constant):
            return False  # decided at runtime
        text += str(part.value)
    return bool(_FIXED_DECIMALS.search(text))


def fixed_decimal_prices(code: str) -> list[tuple[int, str]]:
    """(line number, source line) for each Price.from_str() f-string with a
    fixed number of decimals. Raises SyntaxError if the code can't be parsed."""
    try:
        tree = ast.parse(code)
    except (ValueError, RecursionError, MemoryError) as exc:
        raise SyntaxError(str(exc)) from exc
    names = {"Price"} | {
        alias.asname for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
        for alias in node.names if alias.name == "Price" and alias.asname
    }
    found = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "from_str"):
            continue
        owner = node.func.value
        is_price = (isinstance(owner, ast.Name) and owner.id in names) or (
            isinstance(owner, ast.Attribute) and owner.attr == "Price")
        if not is_price:
            continue
        for arg in [*node.args, *(kw.value for kw in node.keywords)]:
            for part in ast.walk(arg):
                if isinstance(part, ast.FormattedValue) and _fixed_spec(part.format_spec):
                    found.add(part.lineno)
    lines = code.splitlines()
    return [(n, lines[n - 1].strip() if n <= len(lines) else "") for n in sorted(found)]


# ── Loss limit ───────────────────────────────────────────────────────────

def declares_max_loss(code: str) -> bool:
    """True if the top-level ConfigParams class declares max_loss."""
    for node in ast.parse(code).body:
        if isinstance(node, ast.ClassDef) and node.name == "ConfigParams":
            return any(
                isinstance(field, ast.AnnAssign) and isinstance(field.target, ast.Name)
                and field.target.id == "max_loss" for field in node.body)
    return False


def _positive_amount(value: Any) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value > 0)


def _max_loss_problems(legs: list[dict], strategy_params: dict, confirmation: Any) -> list[str]:
    if "max_loss" not in strategy_params:
        return ["Enter max_loss. NUAM submits need a loss limit."]
    amount = strategy_params["max_loss"]
    if not _positive_amount(amount):
        return ["max_loss must be a number above 0."]
    if not isinstance(confirmation, dict):
        return ["Confirm the max_loss amount and currency before submitting."]
    if confirmation.get("currency") not in NUAM_CURRENCIES:
        return [f"Confirm the max_loss currency: {' or '.join(NUAM_CURRENCIES)}."]
    if not _positive_amount(confirmation.get("amount")) or confirmation["amount"] != amount:
        return ["max_loss changed after it was confirmed. Confirm it again."]
    if confirmation.get("symbols") != [leg.get("symbol") for leg in legs]:
        return ["The symbols changed after max_loss was confirmed. Confirm it again."]
    return []


# ── Trading window ───────────────────────────────────────────────────────

def _time_with_zone(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None and parsed.utcoffset() is not None else None


def _window_problems(start: Any, end: Any) -> list[str]:
    start_time, end_time = _time_with_zone(start), _time_with_zone(end)
    problems = []
    for article, label, value, parsed in (("a", "start", start, start_time), ("an", "end", end, end_time)):
        if not value:
            problems.append(f"Enter {article} {label} time. NUAM has no default trading hours.")
        elif parsed is None:
            problems.append(f"The {label} time must be a full date and time with a time zone.")
    if start_time and end_time and end_time <= start_time:
        problems.append("The end time must be after the start time.")
    return problems


# ── All checks ───────────────────────────────────────────────────────────

def submit_problems(
    environment_id: str,
    *,
    code: str,
    legs: list[dict],
    strategy_params: dict | None,
    start_time: Any,
    end_time: Any,
    max_loss_confirmation: Any,
) -> list[str]:
    """Why this submit must not be sent (empty if it's allowed). Only NUAM has
    extra checks; blank symbols are rejected everywhere, before this runs."""
    if environment_id != "nuam":
        return []

    problems = [] if legs else ["Add at least one leg with a symbol."]
    problems += _window_problems(start_time, end_time)
    problems += _max_loss_problems(legs, strategy_params or {}, max_loss_confirmation)
    try:
        if not declares_max_loss(code):
            problems.append("This strategy's ConfigParams has no max_loss setting, so it can't be submitted to NUAM.")
        prices = fixed_decimal_prices(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        line = getattr(exc, "lineno", None)
        problems.append(f"The code can't be checked{f' (line {line})' if line else ''}: {exc}")
        return problems
    problems += [
        f"Line {number} uses a fixed number of price decimals: {text}"
        for number, text in prices
    ]
    if prices:
        problems.append(
            "Use Fix Code to take the decimals from a live quote for the same symbol, then review the result.")
    return problems


# ── Validator errors ─────────────────────────────────────────────────────

def validator_errors(detail: Any) -> list[dict]:
    """The validator's errors, or [] if this isn't a validator rejection.

    AI may only rewrite code for these. Any other 422 (access, symbols, mixed
    currencies, bad fields) can't be fixed by changing code, and a rewrite
    could damage a valid strategy. One badly formed item rejects the list.
    """
    errors = detail.get("errors") if isinstance(detail, dict) else None
    if not isinstance(errors, list) or not errors:
        return []
    for error in errors:
        if not isinstance(error, dict):
            return []
        if not all(isinstance(error.get(key), str) and error[key].strip() for key in ("code", "message", "phase")):
            return []
        if error["phase"] not in VALIDATOR_PHASES:
            return []
    return errors
