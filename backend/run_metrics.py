"""Deterministic metrics for one saved strategy run.

Pure functions: no database, network or model calls. The same events always
produce the same result, so every analysis sees the same numbers.

Rules:
- Missing data is {"value": None, "not_available": reason}, never 0.
- Every available metric carries its source and sample size (n).
- Two clocks, never mixed: `ts_event` (supervisor, ns) is used for order and
  position timing; `ts` (Studio receipt, ms) only for gaps between received
  events. The two clocks can differ by seconds.
- Prices and positions are per symbol; combining symbols is meaningless.
- Money is grouped by currency, and never converted or added across currencies.
  Amounts with no known currency go in their own "unlabelled" group. MIXED
  amounts (legs in different currencies) are excluded and counted.
"""
from __future__ import annotations

import ast
import statistics
from collections import Counter, defaultdict
from decimal import ROUND_HALF_UP, Decimal

FILL_EVENT_TYPES = {"order.fill", "order.filled", "order_filled"}

_ORDER_EVENT_KINDS = {
    "order.initialized": "created",
    "order.accepted": "accepted",
    "order.rejected": "rejected",
    "order.denied": "rejected",
    "order.canceled": "canceled",
    "order.cancelled": "canceled",
    "order.cancel_rejected": "cancel_rejected",
    "order.expired": "expired",
    "order.updated": "updated",
    "order.pending_cancel": "cancel_requested",
    **{t: "filled" for t in FILL_EVENT_TYPES},
}
_SIDES = {"1": "buy", "1.0": "buy", "BUY": "buy", "2": "sell", "2.0": "sell", "SELL": "sell"}
_MIN_NS = 1e17              # anything smaller isn't epoch nanoseconds; don't guess its unit
_LONG_GAP_MS = 10_000

MIXED = "MIXED"             # sent by the supervisor when legs use different currencies
UNLABELLED = "unlabelled"   # no currency recorded; never guessed

# Decimals shown for each currency. They're for amounts, never for prices: a
# CLP amount has 0, but a CLP price can have 3. Must match desk-ui (Intl).
_CURRENCY_DECIMALS = {
    "ARS": 2, "BRL": 2, "CAD": 2, "CHF": 2, "CLF": 4, "CLP": 0, "COP": 0,
    "EUR": 2, "GBP": 2, "JPY": 0, "MXN": 2, "PEN": 2, "USD": 2,
}


# ── Shared helpers ───────────────────────────────────────────────────────

def event_payload(raw: dict) -> dict:
    """Event fields, whether flat or wrapped in a "data" envelope."""
    data = raw.get("data")
    return data if isinstance(data, dict) else raw


def to_float(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def format_number(value: float) -> str:
    """Plain number with thousands separators and no scientific notation."""
    text = f"{value:,.6f}".rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def format_money(value: float, currency: str | None) -> str:
    """An amount in its own currency, such as "CLP 12,345" or "-USD 5.00".
    With no currency, it's a plain number. Never assumes "$" or USD."""
    if not currency or currency in (UNLABELLED, MIXED):
        prefix, decimals = "", 2
    elif currency in _CURRENCY_DECIMALS:
        prefix, decimals = f"{currency} ", _CURRENCY_DECIMALS[currency]
    else:
        return f"{value:,.8f}".rstrip("0").rstrip(".") + f" {currency}"
    # repr() rounds the number as it's written, like Intl: 1.005 -> 1.01
    amount = Decimal(repr(float(value))).quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP)
    return f"{'-' if amount < 0 else ''}{prefix}{abs(amount):,.{decimals}f}"


def currency_order(currencies) -> list[str]:
    """Currencies by code, then the unlabelled group."""
    return sorted(currencies, key=lambda c: (c == UNLABELLED, c))


def code_default(code: str, name: str) -> float | None:
    """A numeric default declared in the strategy's Config/ConfigParams classes.
    None if it's missing, not a plain number, or the classes disagree. This is
    only the default in code; the value used for the run isn't saved."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    found = set()
    for cls in tree.body:
        if not isinstance(cls, ast.ClassDef) or cls.name not in ("Config", "ConfigParams"):
            continue
        for node in cls.body:
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == name:
                value = node.value.value if isinstance(node.value, ast.Constant) else None
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    return None
                found.add(float(value))
    return found.pop() if len(found) == 1 else None


def max_drawdown(values: list[float]) -> float | None:
    """Largest peak-to-trough drop across recorded values (None if there are none)."""
    if not values:
        return None
    peak, worst = values[0], 0.0
    for v in values:
        peak = max(peak, v)
        worst = max(worst, peak - v)
    return worst


def _metric(value, source: str, n: int) -> dict:
    return {"value": value, "source": source, "n": n}


def _missing(reason: str) -> dict:
    return {"value": None, "not_available": reason}


def _num(value: float, places: int = 6) -> float:
    return round(value, places) + 0.0  # + 0.0 turns -0.0 into 0.0


def _order(payload: dict) -> dict:
    order = payload.get("order")
    return order if isinstance(order, dict) and order else payload


def _currency(*values) -> str | None:
    """The first usable currency code, or None."""
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip().upper()
    return None


def _event_ns(raw: dict) -> float | None:
    ns = to_float(event_payload(raw).get("ts_event"))
    return ns if ns is not None and ns >= _MIN_NS else None


def filled_quantity(fills: list[dict]) -> float | None:
    """Total filled quantity, or None if any fill has no usable quantity —
    a partial sum would look like a complete one."""
    quantities = [to_float(_order(p).get("last_qty")) for p in fills]
    return None if any(q is None for q in quantities) else sum(quantities, 0.0)


def _distribution(values: list[float], source: str, eligible: int | None = None) -> dict:
    """Summary of millisecond values. Negative values are kept and counted."""
    if not values:
        return _missing(f"no usable samples ({source})")
    ordered = sorted(values)
    p95 = ordered[-(-95 * len(ordered) // 100) - 1]  # nearest rank
    result = _metric({
        "min_ms": _num(ordered[0], 3),
        "median_ms": _num(statistics.median(ordered), 3),
        "p95_ms": _num(p95, 3),
        "max_ms": _num(ordered[-1], 3),
        "negative_count": sum(v < 0 for v in ordered),
    }, source, len(ordered))
    if eligible is not None:
        result["orders_with_both_events"] = eligible
    return result


def _top(counter: Counter, limit: int) -> list[list]:
    ordered = sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))
    return [[text, count] for text, count in ordered[:limit]]


# ── Sections ─────────────────────────────────────────────────────────────

def _order_metrics(rows: list[dict]) -> tuple[dict, dict]:
    ids: dict[str, set] = defaultdict(set)
    counts: Counter[str] = Counter()
    without_id: Counter[str] = Counter()
    first_ns: dict[str, dict[str, float | None]] = defaultdict(dict)
    created_qty: dict[str, float | None] = {}
    filled_qty: dict[str, float] = defaultdict(float)
    bad_fill_qty = False
    reasons: dict[str, Counter] = {"rejected": Counter(), "cancel_rejected": Counter()}

    for row in rows:
        kind = _ORDER_EVENT_KINDS.get(row["event_type"].lower())
        if kind is None:
            continue
        counts[kind] += 1
        order = _order(event_payload(row["raw"]))
        if kind in reasons:
            reasons[kind][str(order.get("reason") or "no reason recorded")[:160]] += 1
        oid = order.get("client_order_id")
        if not oid:
            without_id[kind] += 1
            continue
        oid = str(oid)
        ids[kind].add(oid)
        first_ns[oid].setdefault(kind, _event_ns(row["raw"]))
        if kind == "created":
            created_qty.setdefault(oid, to_float(order.get("quantity")))
        elif kind == "filled":
            qty = to_float(order.get("last_qty"))
            if qty is None:
                bad_fill_qty = True
            else:
                filled_qty[oid] += qty

    def distinct(kind: str) -> dict:
        if without_id[kind]:
            return _missing(f"{without_id[kind]} of {counts[kind]} {kind} events have no order ID")
        return _metric(len(ids[kind]), f"distinct order IDs in recorded {kind} events", counts[kind])

    orders = {
        "created": distinct("created"),
        "accepted": distinct("accepted"),
        "with_at_least_one_fill": distinct("filled"),
        "canceled": distinct("canceled"),
        "rejected": distinct("rejected"),
        "cancel_rejected_events": _metric(
            counts["cancel_rejected"], "recorded order.cancel_rejected events", counts["cancel_rejected"]),
        "cancel_rejected_reasons": _top(reasons["cancel_rejected"], 5),
        "rejected_reasons": _top(reasons["rejected"], 5),
    }

    if not counts["created"]:
        orders["fully_filled"] = _missing("no order creation events recorded")
    elif (without_id["created"] or without_id["filled"] or bad_fill_qty
          or any(not q for q in created_qty.values())):
        orders["fully_filled"] = _missing("an order ID, order quantity or fill quantity is missing")
    else:
        orders["fully_filled"] = _metric(
            sum(filled_qty.get(oid, 0.0) >= qty for oid, qty in created_qty.items()),
            "filled quantity vs created quantity, by order ID", len(created_qty))

    def between(start: str, end: str) -> dict:
        both = [t for t in first_ns.values() if start in t and end in t]
        values = [(t[end] - t[start]) / 1e6 for t in both if t[start] is not None and t[end] is not None]
        return _distribution(values, f"ts_event, first {start} to first {end}, by order ID", len(both))

    timing = {
        "created_to_accepted": between("created", "accepted"),
        "created_to_first_fill": between("created", "filled"),
        "accepted_to_first_fill": between("accepted", "filled"),
        "created_to_canceled": between("created", "canceled"),
    }

    created_ns = [t["created"] for t in first_ns.values() if "created" in t]
    if not created_ns or without_id["created"] or any(ns is None for ns in created_ns):
        orders["max_created_in_any_1s"] = orders["created_per_1s_window"] = _missing(
            "order creation events or their IDs/timestamps are missing")
    else:
        created_ns.sort()
        best = start = 0
        for end, ns in enumerate(created_ns):
            while ns - created_ns[start] >= 1e9:
                start += 1
            best = max(best, end - start + 1)
        orders["max_created_in_any_1s"] = _metric(
            best, "ts_event of order creation, rolling 1-second window", len(created_ns))
        sizes: Counter[int] = Counter()
        end = 0
        for start, ns in enumerate(created_ns):
            while end < len(created_ns) and created_ns[end] - ns < 1e9:
                end += 1
            sizes[end - start] += 1
        orders["created_per_1s_window"] = _metric(
            {str(size): n for size, n in sorted(sizes.items())},
            "orders created in the 1 second starting at each order (orders in window: number of windows)",
            len(created_ns))
    return orders, timing


def _reasoning_context(payload: dict) -> tuple[str, dict]:
    """A reasoning event's message and context. Context is saved as a dict or
    as the text of a Python dict; literal_eval never runs code."""
    reasoning = payload.get("reasoning")
    if not isinstance(reasoning, dict):
        return "", {}
    context = reasoning.get("context")
    if isinstance(context, str) and len(context) <= 10_000:
        try:
            context = ast.literal_eval(context)
        except (ValueError, SyntaxError, TypeError, RecursionError, MemoryError):
            context = None
    return str(reasoning.get("message") or ""), context if isinstance(context, dict) else {}


def _end_ns(rows: list[dict], terminal: dict | None) -> float | None:
    if terminal:
        return _event_ns(terminal["raw"])
    return max((ns for ns in (_event_ns(r["raw"]) for r in rows) if ns is not None), default=None)


def _seconds(start: float | None, end: float | None) -> float | None:
    return _num((end - start) / 1e9, 3) if start is not None and end is not None and end >= start else None


def _unresolved_orders(rows: list[dict], terminal: dict | None) -> dict:
    """Orders with no full fill, cancellation, rejection or expiry recorded.

    Cancel requests come from order.pending_cancel, or from a strategy message
    starting "Cancel requested" that names the order ID. Strategies that don't
    send either can still have unresolved orders, but no cancel request shows."""
    orders: dict[str, dict] = {}
    requests: dict[str, tuple[int, float | None]] = {}
    prices: dict[str, str] = {}
    no_id = order_events = 0

    for row in rows:
        payload, event_ns = event_payload(row["raw"]), _event_ns(row["raw"])
        kind = _ORDER_EVENT_KINDS.get(row["event_type"].lower())
        if kind is None:
            if not row["event_type"].startswith("strategy.reasoning."):
                continue
            message, context = _reasoning_context(payload)
            message = message.lower()
            if message.startswith("cancel requested"):
                named = context.get("orders")
                named = named if isinstance(named, (list, tuple)) else [context.get("order_id")]
                for oid in named:
                    if oid:
                        requests[str(oid)] = (row["id"], event_ns)
            elif (context.get("order_id") and context.get("price") is not None
                  and ("placed" in message or "submitted" in message)):
                prices.setdefault(str(context["order_id"]), str(context["price"])[:40])
            continue

        order_events += 1
        order = _order(payload)
        if not order.get("client_order_id"):
            no_id += 1
            continue
        oid = str(order["client_order_id"])
        o = orders.setdefault(oid, {
            "symbol": None, "side": None, "quantity": None, "filled": 0.0, "bad_fill": False, "closed": False,
            "created_ns": None, "accepted_id": None, "cancel_rejected_id": None, "event_ids": []})
        o["event_ids"].append(row["id"])
        o["symbol"] = o["symbol"] or payload.get("symbol") or order.get("instrument_id")
        side = order.get("side") if order.get("side") is not None else order.get("order_side")
        o["side"] = o["side"] or _SIDES.get(str(side).upper())
        if kind in ("created", "updated"):
            quantity = to_float(order.get("quantity"))
            o["quantity"] = quantity if quantity is not None else o["quantity"]
        if kind == "created":
            o["created_ns"] = event_ns
        elif kind == "accepted":
            o["accepted_id"] = o["accepted_id"] or row["id"]
        elif kind == "filled":
            quantity = to_float(order.get("last_qty"))
            o["filled"] += quantity or 0.0
            o["bad_fill"] = o["bad_fill"] or quantity is None
        elif kind in ("canceled", "rejected", "expired"):
            o["closed"] = True
        elif kind == "cancel_rejected":
            o["cancel_rejected_id"] = row["id"]
        elif kind == "cancel_requested":
            requests[oid] = (row["id"], event_ns)

    if not order_events:
        return _missing("no order events recorded")
    if no_id or any(o["bad_fill"] for o in orders.values()):
        return {**_missing("an order event has no order ID, or a fill has no quantity"),
                "order_events_recorded": order_events}

    end, result = _end_ns(rows, terminal), []
    for oid, o in orders.items():
        if o["closed"] or (o["quantity"] and o["filled"] >= o["quantity"]):
            continue
        request = None
        if oid in requests:
            request_id, request_ns = requests[oid]
            rejected = o["cancel_rejected_id"] is not None and o["cancel_rejected_id"] > request_id
            request = {
                "event_id": request_id,
                "age_s": _seconds(request_ns, end),
                "outcome": "rejected" if rejected else None,
                "before_accept": o["accepted_id"] is not None and request_id < o["accepted_id"],
            }
        elif o["cancel_rejected_id"] is not None:
            # A rejection proves a cancel was sent, even if the request wasn't recorded.
            request = {"event_id": None, "age_s": None, "outcome": "rejected", "before_accept": False}
        result.append({
            "order_id": oid, "symbol": o["symbol"], "side": o["side"],
            "quantity": o["quantity"], "filled_qty": _num(o["filled"]),
            "price_from_strategy_message": prices.get(oid),
            "accepted": o["accepted_id"] is not None,
            "age_s": _seconds(o["created_ns"], end),
            "cancel_request": request,
            "event_ids": sorted(set(o["event_ids"] + ([request["event_id"]] if request and request["event_id"] else []))),
        })
    result.sort(key=lambda o: (o["event_ids"][0], o["order_id"]))
    return _metric(result, "order events by order ID; cancel requests and prices may come from strategy messages",
                   len(orders))


def _since_last_order(rows: list[dict], terminal: dict | None) -> dict:
    created = [_event_ns(r["raw"]) for r in rows if _ORDER_EVENT_KINDS.get(r["event_type"].lower()) == "created"]
    if not created or any(ns is None for ns in created):
        return _missing("order creation events or their timestamps are missing")
    seconds = _seconds(max(created), _end_ns(rows, terminal))
    if seconds is None:
        return _missing("no usable end time after the last order")
    return _metric(seconds, "ts_event, last order created to the "
                   + ("terminal event" if terminal else "latest recorded event"), len(created))


def _fill_metrics(rows: list[dict]) -> dict:
    fills = [r for r in rows if r["event_type"].lower() in FILL_EVENT_TYPES]
    payloads = [event_payload(r["raw"]) for r in fills]
    qty = filled_quantity(payloads)
    result: dict = {
        "events": _metric(len(fills), "recorded fill events", len(fills)),
        "quantity": (
            _metric(_num(qty), "sum of fill last_qty", len(fills)) if qty is not None
            else _missing("at least one fill has no quantity")),
    }

    by_symbol: dict[str, dict] = {}
    for payload in payloads:
        order = _order(payload)
        symbol = payload.get("symbol") or order.get("symbol") or order.get("instrument_id")
        side = _SIDES.get(str(order.get("order_side")).upper())
        last_qty, last_px = to_float(order.get("last_qty")), to_float(order.get("last_px"))
        if not symbol or side is None or last_qty is None or last_px is None:
            result["by_symbol"] = _missing("at least one fill has no usable symbol, side, quantity or price")
            return result
        s = by_symbol.setdefault(str(symbol), {
            "buy_qty": 0.0, "sell_qty": 0.0, "buy_value": 0.0, "sell_value": 0.0, "currencies": set()})
        s["currencies"].add(_currency(order.get("currency"), payload.get("currency")))
        s[f"{side}_qty"] += last_qty
        s[f"{side}_value"] += last_qty * last_px

    if not fills:
        result["by_symbol"] = _missing("no fills recorded")
        return result
    def summary(s: dict) -> dict:
        known = s["currencies"] - {None}
        mixed = len(known) > 1 or MIXED in known

        def average(side: str) -> float | None:
            return _num(s[f"{side}_value"] / s[f"{side}_qty"]) if s[f"{side}_qty"] and not mixed else None

        result = {
            "buy_qty": _num(s["buy_qty"]),
            "buy_avg_price": average("buy"),
            "sell_qty": _num(s["sell_qty"]),
            "sell_avg_price": average("sell"),
            "net_qty_from_fills": _num(s["buy_qty"] - s["sell_qty"]),
            # Only when every fill has the same one
            "currency": next(iter(known)) if len(s["currencies"]) == 1 and known and not mixed else None,
        }
        if mixed:
            result["avg_price_not_available"] = "fills are in more than one currency"
        return result

    result["by_symbol"] = _metric(
        {symbol: summary(s) for symbol, s in sorted(by_symbol.items())},
        "fill side, quantity, price and currency; avg price is null when that side has no fills, or the "
        "symbol's fills are in more than one currency; currency is null unless every fill has the same one",
        len(fills))
    return result


def _pnl_group(series: dict[str, list[float]]) -> dict:
    """P&L metrics for one currency."""
    realized, unrealized, total = series["realized"], series["unrealized"], series["total"]
    source = "strategy-level events in this currency; recorded updates only"
    no_realized = _missing("no strategy-level realized P&L recorded")
    result = {
        "last_realized": _metric(_num(realized[-1]), source, len(realized)) if realized else no_realized,
        "realized_drawdown": (
            _metric(_num(max_drawdown(realized)), source + "; excludes open-position losses", len(realized))
            if realized else no_realized),
    }
    # If unrealized P&L is never non-zero, "total" is just realized P&L, and
    # reporting it would hide open-position gains and losses.
    if any(unrealized) and total:
        result["last_unrealized"] = _metric(_num(unrealized[-1]), source, len(unrealized))
        result["last_total"] = _metric(_num(total[-1]), source, len(total))
        result["total_drawdown"] = _metric(_num(max_drawdown(total)), source, len(total))
    else:
        missing = _missing(
            "no non-zero unrealized P&L with a total P&L in strategy events, "
            "so total P&L may omit open positions")
        result.update(last_unrealized=missing, last_total=missing, total_drawdown=missing)
    return result


def _pnl_metrics(rows: list[dict]) -> dict:
    """Strategy-level P&L for each currency.

    Uses strategy events only: leg and position P&L are different series, and
    one leg's currency can't label the whole strategy. A missing currency
    means the last one a strategy event reported. After MIXED that could
    mislabel mixed amounts, so those are excluded until a currency is reported
    again. Amounts before the first known currency stay unlabelled.
    """
    groups: dict[str, dict[str, list[float]]] = {}
    current: str | None = None
    events = excluded = 0

    for row in rows:
        if not row["event_type"].startswith("strategy."):
            continue
        data = event_payload(row["raw"])
        current = _currency(data.get("currency")) or current
        realized = to_float(data.get("realized_pnl"))
        values = {
            "realized": realized if realized is not None else to_float(data.get("pnl")),
            "unrealized": to_float(data.get("unrealized_pnl")),
            "total": to_float(data.get("total_pnl")),
        }
        if all(value is None for value in values.values()):
            continue
        events += 1
        if current == MIXED:
            excluded += 1
            continue
        series = groups.setdefault(current or UNLABELLED, {"realized": [], "unrealized": [], "total": []})
        for name, value in values.items():
            if value is not None:
                series[name].append(value)

    if groups:
        by_currency = _metric(
            {currency: _pnl_group(groups[currency]) for currency in currency_order(groups)},
            "strategy-level P&L events, grouped by currency; never add or compare amounts across currencies",
            events - excluded)
    elif excluded:
        by_currency = _missing("every strategy-level P&L event was MIXED, or had no currency after MIXED")
    else:
        by_currency = _missing("no strategy-level P&L recorded")
    return {
        "by_currency": by_currency,
        "excluded_mixed": _metric(
            excluded, "strategy-level P&L events left out because they were MIXED, or had no currency after MIXED",
            events),
    }


def _slippage_metric(rows: list[dict]) -> dict:
    """Average slippage for each currency, using each event's own currency."""
    groups: dict[str, list[float]] = defaultdict(list)
    excluded = 0
    for row in rows:
        payload = event_payload(row["raw"])
        value = to_float(payload.get("slippage"))
        if value is None:
            continue
        currency = _currency(payload.get("currency"), _order(payload).get("currency"))
        if currency == MIXED:
            excluded += 1
        else:
            groups[currency or UNLABELLED].append(value)

    if groups:
        result = _metric(
            {c: {"average": _num(sum(groups[c]) / len(groups[c])), "n": len(groups[c])}
             for c in currency_order(groups)},
            "recorded slippage fields, grouped by the event's own currency", sum(map(len, groups.values())))
    else:
        result = _missing("every slippage value was MIXED" if excluded else "no slippage recorded")
    return {**result, "excluded_mixed": excluded}


def _ending(rows: list[dict], terminal_types: set[str]) -> tuple[dict, dict | None]:
    terminal = next((r for r in rows if r["event_type"] in terminal_types), None)
    if terminal is None:
        return _missing("no terminal event recorded: still running, or the event was not captured"), None
    data = event_payload(terminal["raw"])
    return _metric({
        "event_type": terminal["event_type"],
        "stop_reason": data.get("stop_reason"),
        "event_id": terminal["id"],
    }, "first recorded terminal event; Studio does not save later events", 1), terminal


def _position_fills(rows: list[dict]) -> list[dict]:
    """Fills as signed quantities. qty is None if a fill can't be used."""
    result = []
    for row in rows:
        if row["event_type"].lower() not in FILL_EVENT_TYPES:
            continue
        payload = event_payload(row["raw"])
        order = _order(payload)
        symbol = payload.get("symbol") or order.get("symbol") or order.get("instrument_id")
        side, qty = _SIDES.get(str(order.get("order_side")).upper()), to_float(order.get("last_qty"))
        usable = bool(symbol) and side is not None and qty is not None
        result.append({
            "symbol": str(symbol) if symbol else None,
            "position_id": str(order["position_id"]) if order.get("position_id") else None,
            "qty": (qty if side == "buy" else -qty) if usable else None,
            "ns": _event_ns(row["raw"]), "id": row["id"],
        })
    return result


def _is_newer(fill: dict, update: dict) -> bool:
    """A position update carries the ts_event of the fill that caused it, so
    equal means it includes that fill. Without timestamps, use saved order."""
    if fill["ns"] is not None and update["ns"] is not None:
        return fill["ns"] > update["ns"]
    return fill["id"] > update["id"]


def _latest_position(rows: list[dict], updates: list[dict]) -> tuple[dict, list[dict]]:
    """Last update per position plus any newer fills, and the positions after
    those fills. An update can be out of date: the run can end (and saving
    stop) between a fill and its update."""
    fills = _position_fills(rows)
    if not updates and not fills:
        return _missing("no position updates or fills recorded"), []

    last = {(u["symbol"], u["position_id"]): u for u in updates}
    position_ids: dict[str, set] = defaultdict(set)
    for symbol, pid in last:
        position_ids[symbol].add(pid)
    current = {key: u["qty"] for key, u in last.items()}
    newer: Counter[str] = Counter()
    points: list[dict] = []

    for fill in fills:
        if fill["qty"] is None:
            if not last or any(_is_newer(fill, u) for u in last.values()):
                return _missing("a fill that affects the latest position has no usable symbol, side or quantity"), []
            continue
        symbol, pid = fill["symbol"], fill["position_id"]
        if pid is None and position_ids[symbol]:
            if len(position_ids[symbol]) > 1:
                return _missing("a fill has no position ID, and its symbol has several positions"), []
            pid = next(iter(position_ids[symbol]))
        key = (symbol, pid or "")
        update = last.get(key)
        if update is not None and not _is_newer(fill, update):
            continue  # the update already includes this fill
        current[key] = current.get(key, 0.0) + fill["qty"]
        newer[symbol] += 1
        points.append({"symbol": symbol, "position_id": key[1], "qty": current[key],
                       "ns": fill["ns"], "id": fill["id"]})

    totals: dict[str, float] = defaultdict(float)
    for (symbol, _), qty in current.items():
        totals[symbol] += qty
    if not updates:
        source = "recorded fills only; no usable position updates"
    elif newer:
        source = "last position update plus newer recorded fills"
    else:
        source = "position updates; no newer fills recorded"
    metric = _metric({s: _num(q) for s, q in sorted(totals.items())}, source, len(updates) + len(points))
    # Fills newer than (or with no) position update, by symbol
    metric["fills_without_newer_update"] = dict(sorted(newer.items()))
    return metric, points


def _position_metrics(rows: list[dict], terminal: dict | None) -> dict:
    result: dict = {}
    updates = [r for r in rows if r["event_type"] == "position.update"]
    parsed: list[dict] | None = []
    for row in updates:
        data = event_payload(row["raw"])
        pos = data.get("position")
        pos = pos if isinstance(pos, dict) else {}
        symbol, qty = data.get("symbol"), to_float(pos.get("signed_qty"))
        if not symbol or not pos.get("position_id") or qty is None:
            parsed = None
            break
        parsed.append({"symbol": str(symbol), "position_id": str(pos["position_id"]), "qty": qty,
                       "ns": _event_ns(row["raw"]), "id": row["id"]})

    result["latest_net_qty"], points = _latest_position(rows, parsed or [])
    if not parsed:
        reason = ("no position updates recorded" if not updates
                  else "a position update has no symbol, position ID or quantity")
        result["last_position_update_net_qty"] = result["time_in_position_s"] = _missing(reason)
    else:
        last: dict[str, dict[str, float]] = defaultdict(dict)
        for u in parsed:
            last[u["symbol"]][u["position_id"]] = u["qty"]
        result["last_position_update_net_qty"] = _metric(
            {s: _num(sum(q.values())) for s, q in sorted(last.items())},
            "last position.update only; can be out of date, so use latest_net_qty", len(parsed))
        result["time_in_position_s"] = (
            _time_in_position(rows, parsed, points, terminal) if result["latest_net_qty"]["value"] is not None
            else _missing(result["latest_net_qty"]["not_available"]))

    legs = event_payload(terminal["raw"]).get("leg_details") if terminal else None
    if (isinstance(legs, list) and legs
            and all(isinstance(leg, dict) and leg.get("leg_id") is not None
                    and to_float(leg.get("net_qty")) is not None for leg in legs)):
        result["net_qty_at_terminal_event"] = _metric(
            {str(leg["leg_id"]): _num(to_float(leg["net_qty"])) for leg in legs},
            "terminal event leg_details, by leg ID; later closing trades are not recorded", len(legs))
    else:
        result["net_qty_at_terminal_event"] = _missing("no terminal event with net quantity for every leg")
    return result


def _time_in_position(rows: list[dict], updates: list[dict], newer: list[dict], terminal: dict | None) -> dict:
    if any(p["ns"] is None for p in [*updates, *newer]):
        return _missing("a position update or newer fill has no usable ts_event")
    if any(b["ns"] < a["ns"] for a, b in zip(updates, updates[1:])):
        return _missing("position updates are out of ts_event order")
    changes = sorted([*updates, *newer], key=lambda p: p["ns"])  # stable: keeps saved order for ties
    end = _event_ns(terminal["raw"]) if terminal else next(
        (ns for ns in (_event_ns(r["raw"]) for r in reversed(rows)) if ns is not None), None)
    if end is None or end < changes[-1]["ns"]:
        return _missing("no usable end time after the last position change")

    held: dict[str, float] = defaultdict(float)
    open_qty: dict[str, dict[str, float]] = defaultdict(dict)
    since: dict[str, float] = {}
    for symbol, pid, qty, ns in ((p["symbol"], p["position_id"], p["qty"], p["ns"]) for p in changes):
        if any(open_qty[symbol].values()):
            held[symbol] += ns - since[symbol]
        open_qty[symbol][pid] = qty
        since[symbol] = ns
        held[symbol] += 0.0
    for symbol, positions in open_qty.items():
        if any(positions.values()):
            held[symbol] += end - since[symbol]
    return _metric(
        {s: _num(ns / 1e9, 3) for s, ns in sorted(held.items())},
        "ts_event of position updates and newer fills, up to the "
        + ("terminal event" if terminal else "last recorded event"), len(changes))


def _stream_metrics(rows: list[dict]) -> dict:
    result: dict = {}
    gaps = [(b["ts"] - a["ts"], a["id"], b["id"]) for a, b in zip(rows, rows[1:])]
    result["receipt_gaps"] = _distribution(
        [g[0] for g in gaps], "Studio receipt time (ts) between consecutive saved events")
    if gaps:
        result["receipt_gaps"]["over_10s_count"] = sum(g[0] > _LONG_GAP_MS for g in gaps)
        result["receipt_gaps"]["largest"] = [
            {"gap_ms": g, "after_event_id": a, "before_event_id": b}
            for g, a, b in sorted(gaps, key=lambda x: (-x[0], x[1]))[:3]]

    for name, values, source in (
        ("ts_event_out_of_order", [_event_ns(r["raw"]) for r in rows], "ts_event vs saved order; derived updates can reuse an earlier "
         "event's ts_event, so this alone doesn't show a stream problem"),
        ("seq_out_of_order", [to_float(r["raw"].get("seq")) for r in rows], "seq vs saved order"),
    ):
        usable = [v for v in values if v is not None]
        result[name] = (
            _metric(sum(b < a for a, b in zip(usable, usable[1:])), source, len(usable))
            if len(usable) > 1 else _missing(f"fewer than two usable values ({source})"))
    return result


def _reasoning_metrics(rows: list[dict]) -> dict:
    result: dict = {}
    for kind in ("observe", "decide", "act"):
        messages: Counter[str] = Counter()
        n = 0
        for row in rows:
            if row["event_type"] != f"strategy.reasoning.{kind}":
                continue
            n += 1
            reasoning = event_payload(row["raw"]).get("reasoning")
            message = reasoning.get("message") if isinstance(reasoning, dict) else None
            if message:
                messages[str(message)[:100]] += 1
        result[kind] = (
            {**_metric(n, f"recorded strategy.reasoning.{kind} events", n), "top_messages": _top(messages, 8)}
            if n else _missing(f"no strategy.reasoning.{kind} events recorded"))
    return result


# ── Entry point ──────────────────────────────────────────────────────────

def compute_run_metrics(rows: list[dict], terminal_types: set[str]) -> dict:
    """Metrics for saved events, in saved order. Each row has id, ts, event_type and raw."""
    orders, order_timing = _order_metrics(rows)
    ending, terminal = _ending(rows, terminal_types)

    bars = sum("bar" in r["event_type"].lower().replace("_", ".").split(".") for r in rows)
    return {
        "events": {"count": len(rows), "last_event_id": rows[-1]["id"] if rows else None},
        "ending": ending,
        "orders": orders,
        "unresolved_orders": _unresolved_orders(rows, terminal),
        "seconds_since_last_order_created": _since_last_order(rows, terminal),
        "fills": _fill_metrics(rows),
        "pnl": _pnl_metrics(rows),
        "position": _position_metrics(rows, terminal),
        "order_timing": order_timing,
        "event_stream": _stream_metrics(rows),
        "reasoning": _reasoning_metrics(rows),
        "average_slippage": _slippage_metric(rows),
        "bar_events": (
            _metric(bars, "recorded bar events", bars) if bars
            else _missing("no bar events recorded, so bar timing and per-bar signals can't be checked")),
        "observe_decide_act_latency": _missing(
            "reasoning events have no recorded shared ID, so steps can't be paired reliably"),
    }
