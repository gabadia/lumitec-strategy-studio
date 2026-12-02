## Base class
```python
import time
from dataclasses import dataclass, replace, fields as dc_fields
from lumitec.strategy.base import LumitecBaseStrategy
from lumitec.strategy.config import LumitecStrategyConfig
from lumitec.strategy.definitions import LegMode, StrategyMission, StrategyObjective
```

Do not import or instantiate `RLock` in generated strategies. The Lumitec base strategy already provides the synchronization needed for parameter updates.

Generated strategy files must begin with a module docstring header before imports. The first line must state that the strategy was created using Lumitec's Strategy Studio version X, followed by a short summary of the strategy logic, key parameters, market data usage, and notable risk or implementation details.

Every strategy must extend `LumitecBaseStrategy` and declare these class attributes:
```python
class MyStrategy(LumitecBaseStrategy):
    mission    = StrategyMission.EXECUTION   # WHY it trades
    objective  = StrategyObjective.TARGET_QTY   # WHEN it is done
    leg_mode   = LegMode.FINITE               # FINITE | CONTINUOUS | CONDITIONAL

    # Declares expected legs to the UI — drives auto-population and side locking
    leg_schema = [{"label": "Leg A", "side": None, "fixed_side": False}]
```

`leg_schema` fields: `label` (string shown in UI), `side` (`"BUY"`, `"SELL"`, or `None` for user-selectable), `fixed_side` (`True` locks the side in the UI).

**`leg_id` naming convention** — must be consistent across `leg_schema`, submission payload, and every `submit_limit_order` / `submit_market_order` call:
- Single-leg strategies: always `"A"`
- Multi-leg strategies: `"A"`, `"B"`, `"C"`, … in leg declaration order

`"main"` is not a valid `leg_id` — the supervisor will not match it to any declared leg.

Available `LegMode` values:

| Value | Description |
|-------|-------------|
| `LegMode.FINITE` | Single-shot execution — strategy ends when the leg completes (e.g. `midpoint_peg.py`) |
| `LegMode.CONTINUOUS` | Ongoing execution — strategy keeps running across multiple cycles (e.g. `claude_pairs_strategy.py`) |
| `LegMode.CONDITIONAL` | Conditional execution — strategy activates only when a condition is met |

**Choosing `mission`** — labels *why* the strategy trades. Purely descriptive, does not affect completion:

| Value | Use when |
|-------|----------|
| `EXECUTION` | Working a single parent order (or a small fixed set of orders) to a target — the common case for a straightforward "submit and fill" strategy |
| `MARKET_MAKING` | Continuously quoting both sides to capture spread |
| `INTRADAY_ARBITRAGE` | Exploiting a mispricing between two related instruments in one session |
| `CROSS_MARKET_ARBITRAGE` | Exploiting a mispricing between two different venues/markets |
| `INVENTORY_MANAGEMENT` | Managing/rebalancing an existing position rather than opening a new one |
| `SPECULATIVE` | Directional bet with no execution target — closest fit is usually still `EXECUTION` or `SIGNAL_DRIVEN`'s objective below; rarely the right pick |

**Choosing `objective`** — determines *when the strategy is done*, and critically, **whether the supervisor's aggregator can auto-detect completion or the strategy must call `forced_stop()` itself**:

| Value | Use when | Auto-completed by supervisor? |
|-------|----------|------|
| `TARGET_QTY` | Fill a specific quantity, then stop (e.g. "buy 100 shares") — the default choice for a single-order/template strategy | Yes — aggregator detects the fill and completes it |
| `TARGET_VALUE` | Fill up to a target notional value, then stop | Yes |
| `INVENTORY_TARGET` | Move current inventory to a target level, then stop | Yes |
| `VWAP` / `TWAP` | Execute a parent order against a volume/time-weighted schedule | Yes |
| `INTRADAY_ARBITRAGE` / `CROSS_MARKET_ARBITRAGE` | Matches the arbitrage missions above | Yes |
| `SIGNAL_DRIVEN` | Runs indefinitely reacting to signals, with no fixed fill target (e.g. a market maker or a continuous pairs strategy) | **No — the strategy itself must call `self.forced_stop(reason, "MANUAL")` when it decides it is done; otherwise it never emits a terminal event and the UI hangs forever** |
| `UNKNOWN` | Never use — placeholder only |

If a strategy's job is "submit one order for a target quantity and stop," use `TARGET_QTY`, not `SIGNAL_DRIVEN` — `SIGNAL_DRIVEN` is only for strategies that genuinely run indefinitely on signals and explicitly stop themselves.

---

## Config pattern

Two-layer config is REQUIRED. Both classes must be present or the supervisor will reject the strategy.

**CRITICAL: `Config` and `ConfigParams` MUST be top-level classes — NOT nested inside the strategy class.**

✅ Correct:
```python
class Config(LumitecStrategyConfig):          # top-level
    ...

@dataclass(frozen=True)
class ConfigParams:                            # top-level
    ...

class MyStrategy(LumitecBaseStrategy):        # top-level
    ...
```

❌ Wrong — supervisor cannot find Config:
```python
class MyStrategy(LumitecBaseStrategy):
    class Config(LumitecStrategyConfig):      # NESTED — FORBIDDEN
        ...
    class ConfigParams:                       # NESTED — FORBIDDEN
        ...
```

```python
# Layer 1: metadata (platform fills this on submission — set your defaults here)
# MANDATORY — without this class the supervisor cannot load the strategy
class Config(LumitecStrategyConfig):
    strategy_name: str = "MyStrategy"
    file_name: str = "my_strategy.py"

# Layer 2: strategy-specific params (frozen dataclass, all hot-updatable)
@dataclass(frozen=True)
class ConfigParams:
    param_a: int = 10
    param_b: float = 2.0

    def validate(self) -> None:
        if self.param_a <= 0:
            raise ValueError("param_a must be > 0")

    @classmethod
    def from_config(cls, cfg) -> "ConfigParams":
        values = {f.name: getattr(cfg, f.name, f.default) for f in dc_fields(cls)}
        params = cls(**values)
        params.validate()
        return params

    def merged(self, updates: dict) -> "ConfigParams":
        allowed = {f.name: f for f in dc_fields(self)}
        coerced = {}
        for k, v in updates.items():
            if k not in allowed:
                continue
            if allowed[k].type in (int, "int"):
                v = int(v)
            elif allowed[k].type in (float, "float"):
                v = float(v)
            coerced[k] = v
        new = replace(self, **coerced)
        new.validate()
        return new
```

---

## Required hooks

### \_\_init\_\_ — initialise params and lock here, not in on_start

**CRITICAL:** During every strategy submission the supervisor calls `configure()` on the new instance immediately after `__init__()`, before `on_start()` runs. When `strategy_params` are included in the submission (i.e. any non-default parameter values), `configure()` calls `apply_params()`, which requires `self._param_lock`. If the lock is created in `on_start()` instead of `__init__()`, the strategy crashes at startup whenever non-default params are submitted.

```python
def __init__(self, config: Config):
    super().__init__(config)
    self.params = ConfigParams.from_config(config)   # load params at construction
    # ... strategy-specific state variables
```

❌ Wrong — lock created too late:
```python
def on_start(self) -> None:
    super().on_start()
```

---

### set_oms_type — mandatory, without it the strategy crashes on startup
```python
def set_oms_type(self, oms_type) -> None:
    self._oms_type = oms_type
```

### on_start — subscribe to market data here

**Symbols come from `self.legs`, which the trader fills in under LEGS. Never add a `symbol` (or `symbol_a`, `symbol_b`, …) field to `Config` or `ConfigParams`.** It shows up as a second, confusing symbol box. When editing an existing strategy, don't remove a symbol field its code uses unless asked.

```python
def on_start(self) -> None:
    super().on_start()              # must call super()
    self.leg_a, self.leg_b = self.legs   # legs injected by platform
    self.symbol_a = self.leg_a["symbol"]

    self.subscribe_market_data_bars(
        symbol=self.symbol_a,
        aggregation=BarAggregation.SECOND,
        step=self.params.sampling_period_seconds,
        price_type=PriceType.MID,
    )

    self.subscribe_market_data(
        self.symbol_a,
        subscribe_quotes=True,
        subscribe_trades=False,
    )
```

If a strategy uses bars and/or quotes, subscriptions must be set in `on_start` and mirrored by matching unsubscriptions in `on_stop`.

### apply_params + configure — required for hot parameter updates
```python
def apply_params(self, updates: dict) -> None:
    with self._param_lock:
        self.params = self.params.merged(updates)

def configure(self, **extras) -> None:
    sp = extras.get("strategy_params")
    if isinstance(sp, dict):
        self.apply_params(sp)
```

### validate_legs — enforce leg constraints before the strategy is instantiated
```python
@classmethod
def validate_legs(cls, legs: list) -> None:
    if len(legs) != 1:
        raise ValueError("MyStrategy requires exactly 1 leg")
    if legs[0].get("side") != "SELL":
        raise ValueError("MyStrategy leg must be SELL")
```
Called by the supervisor controller before instantiation. Raise `ValueError` with a clear message — it surfaces as a 400 to the caller. Must be consistent with what `leg_schema` declares.

**CRITICAL:** `leg_schema` and `validate_legs` must be consistent:
- If `leg_schema` has `"side": "BUY", "fixed_side": True` → `validate_legs` must check `legs[0].get("side") == "BUY"`
- If `leg_schema` has `"side": None, "fixed_side": False` → `validate_legs` must NOT check the side value
- Never declare a fixed side in `leg_schema` and then require user-selectable in `validate_legs`, or vice versa

### on_stop, on_order_rejected, on_order_canceled, on_order_cancel_rejected — must be present
```python
def on_stop(self) -> None:
    # teardown must mirror setup exactly
    self.unsubscribe_market_data_bars(
        symbol=self.symbol_a,
        aggregation=BarAggregation.SECOND,
        step=self.params.sampling_period_seconds,
        price_type=PriceType.MID,
    )
    self.unsubscribe_market_data(
        self.symbol_a,
        unsubscribe_quotes=True,
        unsubscribe_trades=False,
    )
    self.observe("Strategy stopped")

def on_order_rejected(self, event) -> None:
    self.observe(f"Order rejected: {event.client_order_id.value}")

def on_order_canceled(self, event) -> None:
    self.observe(f"Order canceled: {event.client_order_id.value}")

def on_order_cancel_rejected(self, event) -> None:
    # Cancel did NOT take effect: the order may still be working (or already filled).
    self.observe(f"Cancel rejected: {event.client_order_id.value}", context={"reason": str(event.reason)})
```

---

## Market data
```python
# Bar data (recommended — fires on_symbol_bar)
self.subscribe_market_data_bars(symbol, BarAggregation.SECOND, step=5, price_type=PriceType.MID)

# Bar teardown (required in on_stop when bars are used)
self.unsubscribe_market_data_bars(symbol, BarAggregation.SECOND, step=5, price_type=PriceType.MID)

# Quote / trade ticks (fires on_symbol_quote_tick / on_symbol_trade_tick)
self.subscribe_market_data(symbol, subscribe_quotes=True, subscribe_trades=False)

# Quote teardown (required in on_stop when quotes are used)
# NOTE: unsubscribe_market_data's keyword args are unsubscribe_quotes/unsubscribe_trades
# — NOT subscribe_quotes/subscribe_trades (those belong to subscribe_market_data above).
self.unsubscribe_market_data(symbol, unsubscribe_quotes=True, unsubscribe_trades=False)

# Last quote
quote = self.last_quote(symbol)   # None if no data yet
if quote is not None:
    mid = (float(quote.ask_price) + float(quote.bid_price)) / 2
    precision = quote.bid_price.precision   # price decimals for THIS symbol
```

Override the handler that matches your subscription:
```python
def on_symbol_bar(self, symbol: str, bar) -> None: ...
def on_symbol_quote_tick(self, symbol: str, tick) -> None: ...
def on_symbol_trade_tick(self, symbol: str, tick) -> None: ...
```

**Important:** anchor all signal logic to one symbol's bars to avoid double-firing:
```python
def on_symbol_bar(self, symbol: str, bar) -> None:
    if symbol != self.symbol_a:
        return
    # ... evaluate signal
```

---

## Order submission
```python
from nautilus_trader.model.enums import OrderSide, TimeInForce, BarAggregation, PriceType
from nautilus_trader.model.objects import Price

# Price decimals come from a live quote for the SAME symbol. No quote, no order.
quote = self.last_quote(symbol)
if quote is None:
    return
precision = quote.bid_price.precision

# Limit order — returns order object (.client_order_id.value is the ID string)
order = self.submit_limit_order(
    symbol=symbol,
    side=OrderSide.BUY,
    qty=100,
    price=Price.from_str(f"{buy_price:.{precision}f}"),
    tif=TimeInForce.DAY,
    leg_id="A",     # single-leg: always "A"; multi-leg: "A", "B", "C", …
    role="OPEN",    # OPEN / CLOSE / NEUTRALIZE
)
order_id_str = order.client_order_id.value

# Market order — returns ClientOrderId directly
clid = self.submit_market_order(
    symbol=symbol,
    side=OrderSide.SELL,
    qty=100,
    leg_id="A",
    role="CLOSE",
)
order_id_str = clid.value
```

---

## Order ID and leg tracking

Order IDs encode leg and role: `O-MyStrategy-001-1:A-OPEN`
```python
def on_order_filled(self, event) -> None:
    oid = event.client_order_id.value
    leg_id, role = self.extract_leg_info_from_order_id(oid)

    if leg_id is None:
        self.log.warning(f"Unknown leg_id for order {oid}")
        return

    self.act(f"Fill confirmed leg={leg_id} role={role}")
```

---

## Reasoning (observe / decide / act)

Use these instead of `self.log.info` — they appear in the demo-ui reasoning panel:
```python
self.observe("Scanning for entry", context={"z": 2.3})   # informational
self.decide("Entry signal detected", context={"z": 2.3}) # decision point
self.act("Submitted BUY 100 MSFT", context={"order_id": oid})  # action taken
```

---

## Session Window (start_time / end_time)

Every strategy submission must include `start_time` and `end_time`. These are required fields — the supervisor rejects submissions that omit them.

### Format — full ISO 8601 with any timezone offset
The server normalizes all times to UTC. Display times to the user in their local timezone; always include the offset when submitting.
```
2026-03-24T09:30:00-04:00   # EDT (summer) — server converts to 13:30 UTC
2026-03-24T09:30:00-05:00   # EST (winter) — server converts to 14:30 UTC
2026-03-24T13:30:00Z        # UTC directly — also accepted
```
Time-only strings (`"09:30:00"`) are not accepted.

### Rules
- Both must be today's date (extraday not yet supported)
- `end_time` must be after `start_time` and in the future

### Defaults (USA only — NYSE hours)
Other environments have no default hours. Never assume these hours in strategy code.
```python
start_time = "TODAY T09:30:00-04:00"   # NYSE open (EDT) — adjust offset for EST
end_time   = "TODAY T16:00:00-04:00"   # NYSE close (EDT)
```
The demo-ui pre-populates these. When submitting via MCP (`mcp__lumitec__submit_strategy`), always pass today's full ISO datetime — the tool accepts them in the `start_time` / `end_time` fields of the payload.

**When asking the user to confirm or change start/end times, always present them in the user's local timezone.** Never show UTC or ET to the user unless they explicitly ask for it. The ISO string you submit must still include the correct offset for whatever timezone you used.

### Session time helpers (use these — never call `datetime.now()` directly)
```python
# ✅ Use base class helpers — UTC-based, always correct
if not self._is_trading_time():
    return
if self._check_end_time_reached():
    self.forced_stop("End time reached", "TIME")
```

```python
# ❌ Never do this — naive local time, breaks across timezones
if datetime.now().time() > end_time:          # WRONG
    self.forced_stop("End time reached", "TIME")
if datetime.now(ZoneInfo("America/New_York")).time() > end_time:  # ALSO WRONG
    self.forced_stop("End time reached", "TIME")
```

Strategies using `_is_trading_time()` and `_check_end_time_reached()` need no changes — they automatically get correct UTC-based behaviour.

### What the platform does with them
- Strategy starts **paused** if submitted before `start_time`; base class unpauses at open
- Supervisor **hard-stops** the strategy at `end_time` regardless of state

---

## Cancel orders
```python
self.cancelAllOrders()              # cancel everything
self.cancelOrdersForSymbol(symbol)  # cancel for one symbol
```

- Never treat an order as gone when you send a cancel. Clear a tracked order ID (e.g. a quote slot) only in `on_order_canceled` or `on_order_filled` for that same ID. In `on_order_cancel_rejected`, keep tracking it.
- In `on_order_filled`, take the side from `event.order_side`, never from comparing the order ID with the strategy's current order IDs.

---

## Pause / Resume

The platform pauses strategies before their session `start_time` and resumes them at open. The supervisor can also pause/resume at any time via the API.

### Guard every market data handler
```python
def on_symbol_bar(self, symbol: str, bar) -> None:
    if self.isPaused():
        return
    # ... signal logic

def on_symbol_quote_tick(self, symbol: str, tick) -> None:
    if self.isPaused():
        return
    # ... tick logic
```

### React to pause/resume — override hooks, not the base methods
```python
def on_pause(self, reason: str = "") -> None:
    self.cancelAllOrders()
    self.act("Paused", context={"reason": reason})

def on_resume(self) -> None:
    self.act("Resumed")
    self._rebuild_signal_engine()   # if applicable
```

Never override `pause()` or `resume()` directly — those are base class methods that manage state and call your hooks.

---

## Graceful stop

`forced_stop(reason, stop_reason)` is the **only** correct way to stop a strategy from within. Plain `self.stop()` skips the `FORCED_STOP` lifecycle event that the aggregator and SSE gateway rely on — if you call it, the platform never learns the strategy finished and the UI hangs forever waiting for a terminal event. **Never call plain `self.stop()`.**

`stop_reason` must be one of: `"MANUAL"` | `"TIME"` | `"RISK"` | `"SYSTEM"`

```python
# Strategy completed its objective normally (target filled, positions neutralised, etc.) — use forced_stop() with "MANUAL"
self.forced_stop("Target quantity filled", "MANUAL")

# Risk limit hit (max loss, max gain, stop-loss, drawdown, etc.) — use forced_stop()
self.forced_stop("Max loss reached", "RISK")

# Session window expired — use forced_stop()
self.forced_stop("End time reached", "TIME")
```

> **`manual_stop()` and plain `self.stop()` are not valid ways to end a strategy.**
> Always call `self.forced_stop(reason, stop_reason)` — use `stop_reason="MANUAL"` when the strategy fulfils its own objective, and `"TIME"` / `"RISK"` / `"SYSTEM"` for the other termination cases.

---

## Tick handler rate control

Tick handlers (`on_symbol_quote_tick`, `on_symbol_trade_tick`) fire on every market event the exchange streams — potentially thousands per second. Calling `observe()`, `decide()`, or `act()` on every tick floods the reasoning panel and wastes compute.

**All tick handlers that call observe/decide/act MUST contain a timestamp throttle guard.**

### Required: timestamp throttle

Add to `ConfigParams`:
```python
tick_throttle_interval: float = {TICK_THROTTLE_INTERVAL_S}  # seconds between observe/decide/act calls
```

Add to `__init__`:
```python
self._last_tick_ts: float = 0.0
```

Guard at the top of every tick handler, immediately after the `isPaused()` check:
```python
def on_symbol_quote_tick(self, symbol: str, tick) -> None:
    if self.isPaused():
        return
    now = time.monotonic()
    if now - self._last_tick_ts < self.params.tick_throttle_interval:
        return
    self._last_tick_ts = now
    # ... signal logic, observe / decide / act
```

`import time` is a standard library module — add it alongside your other imports.

### Optional: signal deduplication

If the handler computes a stable derived scalar (e.g. mid-price), also skip repeated values:
```python
mid = (tick.ask_price + tick.bid_price) / 2
if abs(mid - self._last_mid) < 1e-8:
    return
self._last_mid = mid
```
Initialise `self._last_mid: float = 0.0` in `__init__`.

### Optional: state-transition guard

If the strategy tracks a discrete regime or mode, emit only on change:
```python
new_regime = "bull" if signal > 0 else "bear"
if new_regime == self._regime:
    return
self._regime = new_regime
self.decide("Regime changed", context={"regime": new_regime})
```

---

## Validation checklist

Before publishing, all 20 of these must be present in your file:

| # | Pattern |
|---|------|
| 1 | `@dataclass(frozen=True)` on ConfigParams |
| 2 | `validate()` method in ConfigParams |
| 3 | `merged()` method in ConfigParams |
| 4 | `from_config()` classmethod in ConfigParams |
| 5 | `apply_params()` using the base strategy lock |
| 6 | `configure()` accepting `strategy_params` dict |
| 7 | `on_stop()` |
| 8 | `on_order_rejected()` |
| 9 | `on_order_canceled()` |
| 10 | `on_order_cancel_rejected()` |
| 11 | `set_oms_type()` |
| 12 | Rebuild signal data in `apply_params()` when thresholds change |
| 13 | Guard `on_order_filled` for unknown `leg_id` |
| 14 | `leg_schema` class attribute declaring expected legs |
| 15 | `validate_legs()` classmethod enforcing leg count and side |
| 16 | `isPaused()` guard at top of every market data handler |
| 17 | `on_pause()` / `on_resume()` hooks (not `pause()`/`resume()`) |
| 18 | `self.params` initialised in `__init__` |
| 19 | `tick_throttle_interval` in `ConfigParams`; `self._last_tick_ts = 0.0` in `__init__`; timestamp throttle guard in every tick handler that calls observe/decide/act |
| 20 | Symmetric market-data lifecycle: if quotes/bars are subscribed in `on_start`, matching quote/bar unsubscriptions must appear in `on_stop` |

Forbidden imports (publish will be rejected if found):
`subprocess`, `socket`, `requests`, `os.system`, `urllib`

---

## Template

Use this exact starter skeleton in every new strategy. Fill in the placeholders, but keep the class order, header block, and mandatory risk fields intact.

```python
"""
Strategy created using Lumitec's Strategy Studio version X.

Logic:
<one concise paragraph describing how the strategy works>

Key parameters:
- <parameter name> - <what it controls>

Market data:
- <bars / quotes / trades used>

Risk controls:
- max_position: <value>
- max_loss: <value> (in the instrument's currency)
- max_active_orders_per_side: <value>
- max_order_rate_per_second: <value>

Important notes:
- <any special implementation notes>
"""

import time
from dataclasses import dataclass, replace, fields as dc_fields
from lumitec.strategy.base import LumitecBaseStrategy
from lumitec.strategy.config import LumitecStrategyConfig
from lumitec.strategy.definitions import LegMode, StrategyMission, StrategyObjective


class Config(LumitecStrategyConfig):
    strategy_name: str = "MyStrategy"
    file_name: str = "my_strategy.py"
    max_position: int = 100
    max_loss: float = 1000.0
    max_active_orders_per_side: int = 1
    max_order_rate_per_second: float = 1.0


@dataclass(frozen=True)
class ConfigParams:
    max_position: int = 100
    max_loss: float = 1000.0
    max_active_orders_per_side: int = 1
    max_order_rate_per_second: float = 1.0

    def validate(self) -> None:
        if self.max_position <= 0:
            raise ValueError("max_position must be > 0")
        if self.max_loss <= 0:
            raise ValueError("max_loss must be > 0")
        if self.max_active_orders_per_side <= 0:
            raise ValueError("max_active_orders_per_side must be > 0")
        if self.max_order_rate_per_second <= 0:
            raise ValueError("max_order_rate_per_second must be > 0")

    @classmethod
    def from_config(cls, cfg) -> "ConfigParams":
        values = {f.name: getattr(cfg, f.name, f.default) for f in dc_fields(cls)}
        params = cls(**values)
        params.validate()
        return params

    def merged(self, updates: dict) -> "ConfigParams":
        allowed = {f.name: f for f in dc_fields(self)}
        coerced = {}
        for key, value in updates.items():
            if key not in allowed:
                continue
            field_type = allowed[key].type
            if field_type in (int, "int"):
                value = int(value)
            elif field_type in (float, "float"):
                value = float(value)
            coerced[key] = value
        new = replace(self, **coerced)
        new.validate()
        return new


class MyStrategy(LumitecBaseStrategy):
    mission = StrategyMission.EXECUTION
    objective = StrategyObjective.TARGET_QTY
    leg_mode = LegMode.FINITE
    leg_schema = [{"label": "Leg A", "side": None, "fixed_side": False}]

    def __init__(self, config: Config):
        super().__init__(config)
        self.params = ConfigParams.from_config(config)
        self._last_tick_ts: float = 0.0

    def set_oms_type(self, oms_type) -> None:
        self._oms_type = oms_type

    def on_start(self) -> None:
        super().on_start()
        # subscribe to market data here

    def on_stop(self) -> None:
        # teardown must mirror setup exactly
        self.observe("Strategy stopped")

    def on_order_rejected(self, event) -> None:
        self.observe(f"Order rejected: {event.client_order_id.value}")

    def on_order_canceled(self, event) -> None:
        self.observe(f"Order canceled: {event.client_order_id.value}")

    def on_order_cancel_rejected(self, event) -> None:
        # Cancel did NOT take effect: the order may still be working (or already filled).
        self.observe(f"Cancel rejected: {event.client_order_id.value}", context={"reason": str(event.reason)})

    def apply_params(self, updates: dict) -> None:
        with self._param_lock:
            self.params = self.params.merged(updates)

    def configure(self, **extras) -> None:
        sp = extras.get("strategy_params")
        if isinstance(sp, dict):
            self.apply_params(sp)

    @classmethod
    def validate_legs(cls, legs: list) -> None:
        pass

    # add market-data handlers, order handlers, helper methods, and decision logic here
```