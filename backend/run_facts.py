"""Facts and warnings for one saved run, built from run_metrics by fixed rules.

No database, network or model calls. This is what the Studio shows directly to
the user, so nothing here depends on (or can be changed by) an AI answer.

Severities:
- "warning": needs checking (e.g. an open position or unresolved order at the end)
- "notice":  worth knowing, but may be normal
"""
from __future__ import annotations

from run_metrics import code_default, format_number

_CANCEL_WARNING_AFTER_S = 5.0   # while running, allow a cancel this long to be confirmed


def _ok(metric: dict | None) -> bool:
    return bool(metric) and metric.get("value") is not None


def _why(metric: dict | None) -> str:
    return "Not available: " + ((metric or {}).get("not_available") or "not recorded")


def _money(value: float) -> str:
    return f"{'-' if value < 0 else ''}${abs(value):,.2f}"


def _position(qty: float) -> str:
    if qty == 0:
        return "0 (flat)"
    return f"{'+' if qty > 0 else ''}{format_number(qty)} ({'long' if qty > 0 else 'short'})"


def _by_key(values: dict, fmt) -> str:
    return "; ".join(f"{key}: {fmt(value)}" for key, value in sorted(values.items()))


def _fills_net(metrics: dict) -> dict[str, float] | None:
    by_symbol = metrics["fills"]["by_symbol"]
    return {s: v["net_qty_from_fills"] for s, v in by_symbol["value"].items()} if _ok(by_symbol) else None


def describe_order(order: dict) -> str:
    side = (order["side"] or "side not recorded").capitalize()
    qty = format_number(order["quantity"]) if order["quantity"] is not None else "unknown quantity"
    text = f"{side} {qty} {order['symbol'] or '(symbol not recorded)'}"
    if order["price_from_strategy_message"] is not None:
        text += f" at {order['price_from_strategy_message']} (price from the strategy's message)"
    if order["filled_qty"]:
        text += f", {format_number(order['filled_qty'])} filled"
    return text


# ── Warnings ─────────────────────────────────────────────────────────────

def _order_warnings(metrics: dict, ended: bool) -> list[dict]:
    unresolved = metrics["unresolved_orders"]
    if not _ok(unresolved):
        if ended and unresolved.get("order_events_recorded"):
            return [_warn("unresolved_orders_unknown", "Open orders can't be checked", _why(unresolved))]
        return []

    result = []
    for order in unresolved["value"]:
        cancel = order["cancel_request"]
        waiting = cancel is not None and cancel["outcome"] is None
        overdue = waiting and (cancel["age_s"] is None or cancel["age_s"] >= _CANCEL_WARNING_AFTER_S)
        if not ended and not overdue:
            continue  # an open order is normal while a strategy is running

        detail = describe_order(order) + ". "
        if cancel is None:
            detail += "No cancel request with this order ID was recorded. "
        elif cancel["outcome"] == "rejected":
            detail += "Its cancel was rejected. "
        else:
            detail += "A cancel was requested, but no result was recorded. "
            if cancel["before_accept"]:
                detail += "The request was recorded before the order was accepted. "
        detail += "No full fill, cancellation, rejection or expiry was recorded, so its final status is unknown. "
        detail += "Check this order and the position together: a later fill would change the position."
        idle = metrics["seconds_since_last_order_created"]
        if waiting and _ok(idle) and idle["value"] >= _CANCEL_WARNING_AFTER_S:
            detail += (f" No new orders were recorded in the last {idle['value']:.0f} s; "
                       "that alone doesn't prove this order caused the pause.")
        title = "Cancel result not recorded" if waiting else "Order not resolved when the run ended"
        result.append(_warn("unresolved_order", f"{title}: {order['order_id']}", detail, order["event_ids"]))
    return result


def _position_warnings(metrics: dict, ended: bool) -> list[dict]:
    if not ended:
        return []  # an open position is normal while a strategy is running
    position = metrics["position"]
    latest, legs = position["latest_net_qty"], position["net_qty_at_terminal_event"]
    from_fills = _fills_net(metrics)
    by_symbol = latest["value"] if _ok(latest) else None
    result = []

    if by_symbol is None:
        if (metrics["fills"]["events"]["value"] or _ok(position["last_position_update_net_qty"])
                or (_ok(legs) and any(legs["value"].values()))):
            result.append(_warn("position_unknown", "Final position can't be confirmed", _why(latest)))
    else:
        for symbol, qty in sorted(by_symbol.items()):
            if qty:
                result.append(_warn(
                    "open_position", f"Position at end of run, {symbol}: {_position(qty)}",
                    f"Based on {latest['source']}. Studio doesn't save events after the run ends, so it can't show "
                    "whether this was closed later. Check the supervisor."))

    confirmed = mismatch = False
    if _ok(legs) and by_symbol is not None:
        # Legs can only be compared with symbols when there's exactly one of each.
        if len(by_symbol) == 1 and len(legs["value"]) == 1:
            confirmed = next(iter(by_symbol.values())) == next(iter(legs["value"].values()))
            mismatch = not confirmed
        else:
            confirmed = not any(by_symbol.values()) and not any(legs["value"].values())
            mismatch = any(by_symbol.values()) != any(legs["value"].values())
        if mismatch:
            result.append(_warn(
                "position_mismatch", "Position records don't agree",
                f"By symbol: {_by_key(by_symbol, _position)} ({latest['source']}). "
                f"By leg, in the final event: {_by_key(legs['value'], _position)}. Check the supervisor."))
    if by_symbol is not None and latest["fills_without_newer_update"] and not confirmed and not mismatch:
        result.append(_warn(
            "position_unconfirmed", "Final position isn't confirmed",
            f"{_by_key(by_symbol, _position)}, based on {latest['source']}. "
            "The final event can't confirm this. Check the supervisor."))
    if by_symbol is not None and from_fills is not None:
        if any(by_symbol.get(s, 0) != from_fills.get(s, 0) for s in set(by_symbol) | set(from_fills)):
            result.append(_warn(
                "position_vs_fills", "Position and fills don't agree",
                f"Position: {_by_key(by_symbol, _position)} ({latest['source']}). "
                f"Net of all recorded fills: {_by_key(from_fills, _position)}. "
                "Some events may be missing, or the position may include earlier trades."))

    is_open = bool(by_symbol and any(by_symbol.values())) or (_ok(legs) and any(legs["value"].values()))
    if is_open and _ok(metrics["pnl"]["last_realized"]) and not _ok(metrics["pnl"]["last_unrealized"]):
        result.append(_warn(
            "pnl_excludes_open_position", "P&L doesn't include the open position",
            f"The last recorded realized P&L is {_money(metrics['pnl']['last_realized']['value'])}. "
            "No usable unrealized P&L was recorded, so this isn't the full result."))
    return result


def _other_warnings(metrics: dict, termination_type: str, rate_limit: float | None) -> list[dict]:
    result = []
    if termination_type == "FAILED":
        result.append(_warn("failed", "The run failed", "A failure event or an ERROR stop reason was recorded."))
    elif termination_type == "STOPPED_RISK":
        result.append(_warn("risk_stop", "The run was stopped by a risk limit", "The recorded stop reason is RISK."))

    orders, stream = metrics["orders"], metrics["event_stream"]
    if _ok(stream["seq_out_of_order"]) and stream["seq_out_of_order"]["value"]:
        result.append(_warn(
            "seq_out_of_order", "Some events were saved out of sequence",
            f"{stream['seq_out_of_order']['value']} time(s). Check any conclusion that depends on event order."))

    if _ok(orders["rejected"]) and orders["rejected"]["value"]:
        result.append(_notice(
            "orders_rejected", f"{orders['rejected']['value']} order(s) rejected",
            _reasons(orders["rejected_reasons"])))
    if orders["cancel_rejected_events"]["value"]:
        result.append(_notice(
            "cancels_rejected", f"{orders['cancel_rejected_events']['value']} cancel request(s) rejected",
            _reasons(orders["cancel_rejected_reasons"])))

    windows = orders["created_per_1s_window"]
    if rate_limit is not None and _ok(windows):
        over = sum(n for size, n in windows["value"].items() if int(size) > rate_limit)
        if over:
            result.append(_notice(
                "order_rate", f"Up to {max(map(int, windows['value']))} orders created within 1 second",
                f"The code's default max_order_rate_per_second is {format_number(rate_limit)}. Counting 1 second "
                f"from each order, {over} of {windows['n']} windows had more than that. The run's actual setting "
                "and how the platform counts orders aren't saved, so this doesn't prove the limit was broken."))

    gaps = stream["receipt_gaps"]
    if _ok(gaps) and gaps["over_10s_count"]:
        result.append(_notice(
            "long_gaps", f"{gaps['over_10s_count']} gap(s) over 10 s between saved events",
            f"The longest was {gaps['value']['max_ms'] / 1000:.1f} s. This could be a quiet market, a strategy "
            "that wasn't acting or a delay in the event stream; the gaps alone can't show which."))
    return result


def _reasons(reasons: list[list]) -> str:
    return "; ".join(f"{reason} ({count})" for reason, count in reasons) or "No reason recorded."


def _warn(code: str, title: str, detail: str, event_ids: list[int] | None = None) -> dict:
    return {"severity": "warning", "code": code, "title": title, "detail": detail, "event_ids": event_ids or []}


def _notice(code: str, title: str, detail: str) -> dict:
    return {**_warn(code, title, detail), "severity": "notice"}


# ── Facts ────────────────────────────────────────────────────────────────

def _facts(metrics: dict, termination_type: str, rate_limit: float | None) -> list[dict]:
    rows: list[dict] = []

    def add(section: str, label: str, metric: dict | None, fmt=format_number, note: str = "") -> None:
        rows.append({
            "section": section, "label": label, "note": note,
            "value": fmt(metric["value"]) if _ok(metric) else _why(metric),
            "available": _ok(metric),
        })

    ending = metrics["ending"]
    add("Run", "Ending", ending, lambda v: f"{termination_type} ({v['event_type']})",
        f"Recorded reason: {ending['value']['stop_reason'] or 'none'}" if _ok(ending) else "")
    add("Run", "Events saved", {"value": metrics["events"]["count"]})

    position = metrics["position"]
    latest = position["latest_net_qty"]
    add("Position", "At end of run" if _ok(ending) else "Latest", latest, lambda v: _by_key(v, _position),
        f"From {latest['source']}" if _ok(latest) else "")
    update = position["last_position_update_net_qty"]
    stale = {}
    if _ok(latest) and _ok(update):
        stale = {s: n for s, n in latest["fills_without_newer_update"].items() if s in update["value"]}
    if stale:
        note = "Out of date: " + _by_key(stale, lambda n: f"{n} newer fill(s) saved")
    else:
        note = "No newer fills saved" if _ok(latest) and _ok(update) else ""
    add("Position", "Last position update", update, lambda v: _by_key(v, _position), note)
    add("Position", "In the final event", position["net_qty_at_terminal_event"],
        lambda v: _by_key(v, _position), "By leg")
    net = _fills_net(metrics)
    add("Position", "Net of recorded fills",
        {"value": net} if net is not None else metrics["fills"]["by_symbol"], lambda v: _by_key(v, _position))
    add("Position", "Time with an open position", position["time_in_position_s"],
        lambda v: _by_key(v, lambda s: f"{s:,.1f} s"))

    pnl = metrics["pnl"]
    add("P&L", "Realized", pnl["last_realized"], _money, "Last recorded; excludes open positions")
    add("P&L", "Unrealized", pnl["last_unrealized"], _money, "Last recorded")
    add("P&L", "Total", pnl["last_total"], _money, "Last recorded")
    add("P&L", "Realized drawdown", pnl["realized_drawdown"], _money, "Recorded updates only")
    add("P&L", "Total drawdown", pnl["total_drawdown"], _money, "Recorded updates only")

    orders = metrics["orders"]
    for label, key in (("Created", "created"), ("Accepted", "accepted"),
                       ("With at least one fill", "with_at_least_one_fill"), ("Fully filled", "fully_filled"),
                       ("Canceled", "canceled"), ("Rejected", "rejected"),
                       ("Rejected cancel requests", "cancel_rejected_events")):
        add("Orders", label, orders[key])
    add("Orders", "Not resolved", metrics["unresolved_orders"], lambda v: format_number(len(v)),
        "No full fill, cancellation, rejection or expiry recorded")
    add("Orders", "Most created within 1 second", orders["max_created_in_any_1s"], note=(
        f"Code default limit: {format_number(rate_limit)} per second; the run's actual setting isn't saved"
        if rate_limit is not None else ""))

    fills = metrics["fills"]
    add("Fills", "Fill events", fills["events"], note="One order can have several")
    add("Fills", "Quantity filled", fills["quantity"])
    if _ok(fills["by_symbol"]):
        for symbol, v in sorted(fills["by_symbol"]["value"].items()):
            for side, label in (("buy", "bought"), ("sell", "sold")):
                price = v[f"{side}_avg_price"]
                text = format_number(v[f"{side}_qty"]) + (f" at {price:,.4f} average" if price is not None else "")
                add("Fills", f"{symbol} {label}", {"value": text}, str)
    else:
        add("Fills", "Average prices", fills["by_symbol"])
    add("Fills", "Average slippage", metrics["average_slippage"])

    def timing(v: dict) -> str:
        return f"median {v['median_ms']:,.1f} ms, p95 {v['p95_ms']:,.1f} ms, max {v['max_ms']:,.1f} ms"

    for label, key, note in (
        ("Created to accepted", "created_to_accepted", ""),
        ("Accepted to first fill", "accepted_to_first_fill", "Includes time spent waiting for the market"),
        ("Created to canceled", "created_to_canceled", ""),
    ):
        metric = metrics["order_timing"][key]
        extra = []
        if _ok(metric):
            extra.append(f"{metric['n']} order(s)")
            if metric["value"]["negative_count"]:
                extra.append(f"{metric['value']['negative_count']} negative time(s): check event timestamps")
        add("Timing", label, metric, timing, "; ".join(filter(None, [note, *extra])))
    add("Timing", "Gaps between saved events", metrics["event_stream"]["receipt_gaps"], timing,
        "Studio receipt time, not the supervisor's clock")
    return rows


def build_run_facts(metrics: dict, termination_type: str, code: str) -> dict:
    ended = _ok(metrics["ending"])
    rate_limit = code_default(code, "max_order_rate_per_second")
    warnings = [
        *_position_warnings(metrics, ended),
        *_order_warnings(metrics, ended),
        *_other_warnings(metrics, termination_type, rate_limit),
    ]
    warnings.sort(key=lambda w: w["severity"] != "warning")  # stable: keeps rule order otherwise
    return {
        "ended": ended,
        "last_event_id": metrics["events"]["last_event_id"],
        "warnings": warnings,
        "facts": _facts(metrics, termination_type, rate_limit),
    }
