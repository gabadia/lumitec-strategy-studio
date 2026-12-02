# Lumitec Strategy Studio — Ops Runbook

| | |
|---|---|
| **Last Updated** | 2026-12-01 |
| **Maintained By** | Lumitec |
| **Status** | Active development |

## Change Log

| Date | Changes |
|------|---------|
| 2026-12-01 | **USA/NUAM and currencies: live-tested in both environments.** NUAM turned on in the local `backend/.env` (both NUAM URLs, plus a `nuam` identity `NUAM_001` / `MEMO-DESK` / `NUAM-TEST-1` for one user); the switcher showed USA and NUAM, and switching worked both ways. *USA* `BidAskSpreadCapture-517cb4f0-USA_001` on `USA-1`: ended `strategy.completed` (max gain); 5,340 events with no ID gaps and none after the end; 552 orders, 619 fills, 54,000 shares, flat, 499.76 USD, all matching the final event; events labeled USD. *NUAM* `BidAskSpreadCapture-36a11365-NUAM_001` on `NUAM-TEST-1`, CALICHERAA, max_loss 650 CLP confirmed in the form: ended `strategy.expired` ("Session end time reached", 23:59 UTC); 27,886 events with no ID gaps and none after the end; 3,206 orders, 3,286 fills, 284,982 shares, flat, 221.736 CLP, all matching the final event; events and fill details labeled CLP; fill prices up to 3 decimals. Code that takes price decimals from the live quote passed the NUAM check. A stop with no open orders (`e8633a97`) ended `strategy.stopped`. *Found:* NUAM-TEST-1 rejects a window that isn't entirely on today's UTC date (422 "start_time and end_time must be today … in UTC"); 3 submits were rejected for this before any order, with one submit each and no AI rewrite, leaving 3 empty NUAM run databases (kept). Studio doesn't check this before sending. `strategy.expired` is a terminal event in `_TERMINAL_EVENTS` (it was already). Each NUAM run had `order.cancel_rejected` events with "Unknown OrigClOrdID" (not investigated). *Not yet tested live:* USD on NUAM, a mixed-currency rejection, Stop while orders or a position are open, and AI analysis of a CLP run. |
| 2026-12-01 | **USA/NUAM step 3 of 3: currency display and analysis. NUAM is still off.** Amounts are never converted or added across currencies, and there's no default currency or "$". *Metrics (`run_metrics.py`, still the only calculation):* `pnl` is now `by_currency` plus `excluded_mixed`. Each currency has its own realized, unrealized and total P&L and both drawdowns, with sources and sample sizes. Zeros are kept, and the non-zero unrealized P&L rule applies to each currency. Only strategy events can set the P&L currency; leg and fill currencies can't. A missing currency uses the last one a strategy event reported. P&L before the first currency goes in `unlabelled`. `MIXED` P&L, and later P&L with no currency, is left out and counted until a currency is reported again (user decision, because using the old one could mislabel mixed amounts). If nothing is left, P&L is "not available", never 0. `average_slippage` is grouped by each event's own currency. Fill prices stay per symbol, with their currency; if a symbol's fills are in several currencies, its average price is not available. *Facts:* separate P&L rows for each currency (such as `CLP 12,345` and `USD 5,210.00`), or plain numbers if none was recorded. New `mixed_currency` warning. `pnl_excludes_open_position` only covers the open positions' currencies when they're all known. `format_money()` matched `Intl.NumberFormat` (used by desk-ui) on 4,033 test amounts. *`/run-context` (breaking change, approved by the user):* `avg_slippage`, `max_drawdown` and `max_total_drawdown` are replaced by `avg_slippage_by_currency`, `max_drawdown_by_currency` and `max_total_drawdown_by_currency`, plus `pnl_events_excluded_mixed`. Nothing else in this repo used the old fields; users outside it weren't checked. *AI:* shared currency rules for `/ask-run` and `/analyze-execution`, and updated presets (refresh open pages to load them). *Event feed:* money fields come first and don't count towards the 8-field limit. Fills use the nested `order` price and currency; leg, position and strategy events use their own, and each entry in `leg_details` has its own. Prices sent as text keep their decimals. Numbers are shown as received (fills in the two saved runs use numbers, so trailing zeros are already lost). `MIXED` shows a warning. `money.ts` and its tests are exact copies from desk-ui `80b58a3`; `Money.tsx` only has a different import path. *Unused code kept:* `_load_monitor_system()` (the only reader of `simulation_monitor.md`), `_default_summary`, `_prepare_final_state`, `_SUMMARY_SYSTEM_PROMPT` and `_format_context_for_llm()`. Only assumed "$" signs were removed, and `simulation_monitor.md` gained a currency rule. *Tests:* `test_currency.py` (51) and 32 new frontend tests (13 copied from desk-ui): 463 backend and 85 frontend tests pass. All 8,428 events in the two saved runs were displayed with no errors or "$". **No live currency check, and no analysis has been run with a real model since this change.** |
| 2026-12-01 | **USA/NUAM step 2 of 3: NUAM order safety. NUAM is still off.** New `order_safety.py` (pure functions). On NUAM, `_phase_submit` runs its checks before **every** attempt, including after each AI rewrite and before the run record or request; USA skips them. *Prices:* blocks `Price.from_str(f"...:.Nf")` with any fixed N and shows each line. **It can't detect `round(x, 2)`, `str.format()` or a string formatted earlier, so price code still needs review.** Code that can't be parsed is also blocked. Prompts (rule 24 and its examples) now take the decimals from `quote.bid_price.precision` of a live quote for the same symbol; with no quote, don't order. Never use the currency's decimals, a MID bar or a midpoint. Checked against NautilusTrader 1.231.0's public source (the user confirmed that version for both supervisors): quotes have `Price` values with an integer `precision`, and a MID price has one extra decimal. Prices aren't `Decimal`; `Price - float` works, but `Price / int` gives a `Decimal`, and `Decimal - float` raises `TypeError`, so the cast-to-float rule stays. Precision isn't always the minimum price step, and a quote may not be recent. *max_loss:* labelled "in the instrument's currency". On NUAM it must be in `ConfigParams`, starts blank, and needs the amount and currency (CLP or USD) confirmed before each submit. Changing the amount, currency or any symbol clears the confirmation, even if it's changed back. The backend checks it against the request; it's never sent to the orchestrator, and nothing is converted. The backend can't tell whether the trader typed the amount, so it relies on the explicit confirmation. *Symbols and times:* NUAM starts both blank, needs at least one leg and a symbol for each, and needs a start and later end with time zones. NYSE defaults and declared symbols are USA only. Entered symbols are kept when the form reopens for the same environment, code source, class and legs (including after Fix Code). *AI:* NUAM rules go in the user message for generation, Fix Code, scaffold repair, local fixes and submit fixes; system prompts stay shared. USA gets no extra rules, because it also includes `SPAIN-1`. *422s (USA and NUAM):* AI may only rewrite code if `detail.errors` is a non-empty list where every item has text `code`, `message` and a known `phase`. Any other 422 is shown, with no rewrite or retry. A live mixed-currency rejection hasn't been captured. `/parse-strategy` and `/run-strategy` now require `environment`. If `/parse-strategy` fails, the form shows an error instead of opening with no legs. The US example prompts are hidden on NUAM. Saved strategies weren't changed: those with fixed decimals, including `bid_ask_spread_capture`, still work on USA but are blocked on NUAM. *Tests:* `test_order_safety.py` (134) and 27 new frontend tests: 412 backend and 53 frontend tests pass. The real `App` also passed 21 new checks and the 22 from step 1 in jsdom (not in the repo). **All mocked; no live NUAM check.** |
| 2026-12-01 | **Fix: "Couldn't load environments (HTTP 401)" right after login.** The Mac running the backend was about 2.5 s behind AWS and Google, so PyJWT rejected brand-new tokens ("not yet valid (iat)"). Step 1 exposed this because `GET /environments` is sent as soon as login finishes. `auth.py` now allows a 10 s clock difference (`CLOCK_SKEW_SECONDS`). This also applies to expiry; the other token checks haven't changed. The environment list also refreshes an expired saved login before loading. Tests: `test_auth_clock.py` (9) and 2 new frontend tests; `environmentStore.test.ts` has new login setup. |
| 2026-12-01 | **USA/NUAM environments, step 1 of 3. NUAM stays off: don't set its URLs until step 2 (order safety) is finished and tested.** *Backend:* new `environments.py` defines `usa` and `nuam`; NUAM needs both its URLs. The browser sends an ID, never a URL, and there's no default or fallback. `environment` is required on resubmit, stop, pause, resume, params, logs, status and events (422 if missing, unknown or unavailable). These routes now check the login (401), the user's setup and supervisor (403), and the saved run's environment and supervisor (409) **before** any upstream request; `/events` has no supervisor to check. `DEMO_USER_ENTITLEMENTS` can hold one identity per environment; the flat format means USA only, and badly formed entries stop startup. New `GET /environments`. *Run records:* the environment, supervisor and exact code being sent (including AI fixes) are saved **before** each submit request; if that fails, the request isn't sent. A rejected submit can leave a run with no events. `/events` checks or saves the environment before replaying anything, whichever opens first. Saved values are never replaced with different ones. **Fixed lost events:** `_init_strategy_db` used to delete events already saved by the stream, which opens before the submit (see the SPY correction below). `run_resubmit_workflow` can now be closed cleanly before a request is sent. *Past runs:* `/run-databases`, `/run-facts` and the analysis summary use the run's saved environment, never the selected one. Older runs show "environment not recorded": they can be viewed and analyzed, but not controlled or streamed. *Frontend:* new header switcher (`studio:environment`, `?env=`, page reload). If several environments are available and none is saved, or the saved or requested one is unavailable, it asks; submits are blocked until one is chosen. Switching is locked during a run or AI answer, and after Stop until the ending arrives. If the event stream is refused, an error is shown but the run isn't ended. *Tests:* `test_environments.py` and `test_run_records.py` (71 together), and vitest with 24 frontend tests. All 269 backend tests pass. The real `App` was also run through 22 checks in jsdom with faked requests (not in the repo). **All tests are mocked; nothing has been checked live.** |
| 2026-12-01 | **Correction to the SPY run below (`BidAskSpreadCapture-a9a7a1bc-USA_001`): its saved data is missing its first 28 events.** Studio deleted them when the submit was accepted (fixed above). They included the first 2 orders and 200 filled shares. The supervisor's final event reports **445 orders, 43,000 shares and $502.29**. Studio's saved data has 443 orders, 500 fills, 42,800 shares and $500.29 net from fills. Saved average prices, timing and order-rate counts are incomplete too. The final event still shows flat. The AAPL run `BidAskSpreadCapture-b32cc1ab-USA_001` lost its first 2 events, but its orders and shares match the supervisor's totals. Lost events can't be recovered, and saved run databases weren't changed. |
| 2026-12-01 | **Out-of-date position warnings, blocked queries and repeated query failures fixed.** *Position:* the SPY run's last `position.update` (+50, event 4201) was older than its last fill (4202), which caused four false warnings. `latest_net_qty` now takes the last update and adds newer fills, matching them by `ts_event` (an update has the same `ts_event` as its fill; saved order is used if timestamps are missing). It's checked against all fills and the final event. Disagreements, unconfirmed results and unusable data still give warnings. `last_recorded_net_qty` is now `last_position_update_net_qty`. On this run, the last update for each of the 499 fills that have one matches the fills. All 14 position flips send 0 and then the new position; stopping at that 0 still gives a warning. *Queries:* the old word filter blocked normal reads such as `event_type='position.update'` and `replace()`. It's replaced by a read-only connection and an SQLite authorizer (`events`, `meta`, `json_each` and `json_tree` only; row counts of `WITH` names are allowed, `sqlite_*` and `pragma_*` tables are not), with a 2 s limit, a 5 MB value limit and clearer errors. *Repeated failures:* after 4 failed queries in a row at the end of a round, the model gets no more queries and must answer with what it has. This is shown to the user and logged as `stopped_on_query_errors`. This and the 20-round limit also ask for a short answer, conclusion first. Not re-measured with a model. All 198 backend tests pass. |
| 2026-12-01 | **SPY live run and Behavior analysis.** `BidAskSpreadCapture-a9a7a1bc-USA_001` (USA-1, symbol from LEGS, no `symbol` param) ended by itself at max gain (`strategy.completed`) after 1,153 s: 443 orders, 500 fills, none unresolved, $502.29 realized. Recorded fills, the strategy's inventory and the final event all show flat. **It ran past 600 s, so `duration_minutes: 10` didn't stop it.** Final fills were saved before `strategy.completed`, including a multi-fill completion, with no `seq` reversals; the separate Kafka check is still open. The facts route was polled successfully during the run. Behavior analysis (before the fixes above, empty chat): 172.6 s, 21 model calls (20-round limit), 31 queries with **21 errors**, 438,559 input / 14,969 output tokens, **cut off at `max_tokens`**. The errors weren't logged, so it isn't known how many came from the word filter. |
| 2026-12-01 | **LEGS is the only symbol box for `bid_ask_spread_capture`, and symbols are never guessed.** Removed its unused `symbol` from `Config`/`ConfigParams`; its trading code already used `self.legs[0]["symbol"]`. Its local copy now differs from published revision 2. The form used to fill in LEGS with the first ticker-like text in the code, so removing the setting would have made `LOG` (from "CHANGE LOG") the default. `_declared_symbol()` now fills it in only for a single leg with one clear `symbol` default in `Config`/`ConfigParams`; otherwise it's blank. The form and `_phase_submit` both reject a blank symbol. The generator prompts now say not to add symbol fields. `latency_baseline_probe` keeps its `symbol` because it uses it as a fallback. Tests: `test_leg_symbols.py` (6). |
| 2026-12-01 | **Open past run menu in Run Q&A.** New `RunPanel.tsx` wraps `RunQA` and lists saved runs, newest first (`GET /run-databases`). Choosing one shows its facts and points the analysis buttons and chat at it; nothing is started or submitted, and no model is called until the user asks. `pastRunId` is kept in `App`, separate from `activeStrategyId`, so Stop, Logs and live events still use the current run. It survives switching tabs, but not a page reload. A new run doesn't change the view. Each run gets its own chat (`key`), and switching from the menu is locked while an answer is in progress. Type-checked, built and clicked through in jsdom with faked requests (16 checks; not in the repo). The user opened the saved run in a signed-in browser on 2026-12-01, and the facts and warnings shown were correct. Analysis from a past run hasn't been tried with a real model. |
| 2026-12-01 | **Rule-based run facts and warnings, with no model calls.** New `backend/run_facts.py` builds user-facing facts and warnings from `run_metrics.py`. New login-protected route: `GET /strategies/{id}/run-facts`. *Metrics added:* unresolved orders (no full fill, cancel, rejection or expiry recorded), their cancel requests (from `order.pending_cancel`, or a strategy message starting "Cancel requested" that names the order ID), time since the last order was created, and how often each one-second order rate occurred. *Warnings:* open, unknown or conflicting positions at the end; unresolved orders at the end; while running, a cancel with no result for 5+ s; realized P&L that excludes an open position; out-of-sequence events; failures and risk stops. *Notices:* rejected orders and cancels, order rates above the code's default (not proof of a breach), and event gaps over 10 s. While running, the 5 s check uses the latest saved event's supervisor time, so it doesn't advance until another event arrives. On `BidAskSpreadCapture-b32cc1ab-USA_001` it flags -100 AAPL, order 121 (cancel requested before its accept was recorded) and the incomplete P&L; 88 of 122 one-second windows had more than 2 new orders. Replaying the run without its ending also flags order 121. The analysis model also gets the new metrics; not re-measured. Filled quantities no longer use scientific notation. *UI:* new `RunFacts.tsx` refreshes every 5 s until an ending is recorded. It's now shown above the chat in `RunQA.tsx`, and answers are labelled "AI EXPLANATION". **Saving `RunQA.tsx` with the new import fully reloaded the open page** (Vite couldn't Fast Refresh `App.tsx` because it also exports `useStore`), which cleared the chat and the selected run. Type-checked, built and confirmed in a signed-in browser for a finished run; not yet tried during a live run. Tests: `test_run_facts.py` (45); all 137 backend tests pass. |
| 2026-12-01 | **Run analysis re-measured after Steps 1–4: no overall gain, and a wrong answer.** One run each on `BidAskSpreadCapture-b32cc1ab-USA_001`, `claude-sonnet-5`, empty chat, no caching (baseline → now): Performance 299.9 → 66.1 s, 17 → 7 model calls, 1,135,075 → 255,485 input tokens; Latency 50.3 → 87.4 s, 3 → 10, 74,867 → 253,922; Behavior 122.9 → 317.2 s, 6 → 21 (hit the 20-round limit), 221,213 → 878,964. **Total 473.1 → 470.7 s, 26 → 38 calls, 64 → 75 queries, 3 → 10 query errors, 1,431,155 → 1,388,371 input tokens, 41,660 → 42,498 output tokens.** No answer was cut off. Not a like-for-like test: the baseline chats had 2/4/6 earlier messages, so Latency and Behavior may have reused earlier answers, and the prompts changed too. An earlier attempt ran out of API credit during Performance (5 calls, 119,976 input tokens) and isn't included. *Accuracy:* the main order, fill, price, P&L and timing figures checked match the database, but **Behavior wrongly said the run ended flat** (metrics, fills and the strategy's own inventory all say -100) and dismissed -100 as a display quirk. All three missed the unresolved order described in Known Open Issues. Step 5 (caching) not started. |
| 2026-12-01 | **Run analysis: shared metrics (Steps 3–4), cut-off warning, stop label fix.** *Metrics:* new `backend/run_metrics.py` (no DB, network or model calls) calculates order, fill, P&L, position, timing, event-stream and reasoning metrics from the saved events. `_build_run_context()` adds them to `/run-context` as `metrics` and takes the existing stats from them; all three analyses get the same JSON. Metrics are recalculated for each request, not saved (about 10 ms including loading, 1,118 events). Missing data is `not_available` with a reason, never 0. Prices and positions are per symbol. `ts_event` (supervisor clock) and `ts` (Studio receipt time) are never mixed. *Prompts:* the model is told to use the metrics as given and query only for missing detail; the three presets no longer assume bars or a slope signal. *Cut-off answers:* if the last model call ends with `max_tokens`, `model_context_window_exceeded` or `length`, the user sees a warning and `[analysis]` logs `status: "incomplete"`. The answer isn't continued automatically. *Stop label:* a `strategy.stopped` with a missing or unrecognized reason is now `STOPPED_UNKNOWN`, not `FAILED`; `ERROR` and `strategy.failed` are still `FAILED`, and what ends a run is unchanged. The event feed shows `STOPPED_*` in blue, except `STOPPED_RISK`, which stays red. The label in saved run `BidAskSpreadCapture-b32cc1ab-USA_001` was corrected in `meta` and its terminal event after a backup; nothing else in it changed. Checked against direct SQL on that run: 135 fills, 11,858 shares, 120 orders with a fill, net -100. Re-measured in the row above. Tests: `test_run_metrics.py` (25), `test_analysis_logging.py` (+7); all 92 backend tests and the frontend type check pass. |
| 2026-12-01 | **Run analysis: usage logging + accuracy fixes (Steps 1–2 of the analysis plan).** *Logging:* each `/analyze-execution` call that finds run data prints one `[analysis] {json}` line to backend stdout when its stream ends (preset or `custom`, strategy ID, model, status, duration, history size, model calls, query rounds, queries, errors, cut-off results, token use, last stop reason). It never includes questions, code, SQL, query results or credentials. *Fixes in `main.py`:* fills now count `order.fill` (the old check looked for `filled`, so the model was told 0) and filled quantity is separate; realized drawdown keeps zeros and uses strategy-level P&L only; new `max_total_drawdown` is `None` unless a non-zero unrealized P&L was recorded; missing stats read "not available"; every event type is listed; the query tool uses real event names and returns `{rows, row_count, truncated}` or `{error}`. *Baseline before the fixes* (one run each on `BidAskSpreadCapture-b32cc1ab-USA_001`, `claude-sonnet-5`, chat **not** cleared: 2/4/6 earlier messages): Performance 299.9 s, 17 model calls, 43 queries (3 errors), 1,135,075 input / 26,012 output tokens, **ended with `max_tokens`**; Latency 50.3 s, 3 calls, 6 queries, 74,867 / 4,914; Behavior 122.9 s, 6 calls, 15 queries, 221,213 / 10,734. No cache use, and no result reached 200 rows. Not yet re-measured after the fixes. Tests: `test_analysis_logging.py` (8), `test_run_context_accuracy.py` (17). |
| 2026-12-01 | **Live check of `7674f97` (objective lookup + submit), test environment.** `BidAskSpreadCapture` (rev 2) was accepted by USA-1 on the first attempt. Submit is blocked without an objective, so the live preview lookup returned one; its exact value was not recorded. Orders, fills and `on_order_cancel_rejected` worked. The run was stopped from Studio after about 4 minutes, so it doesn't show whether `duration_minutes: 10` is enforced. See Known Open Issues for what it turned up. |
| 2026-12-01 | **Registry check (read-only), local strategy data cleanup + runbook catch-up; no Studio app code changed.** Checked why `bid_ask_spread_capture`'s `logic_id` in `.registry_links.json` changed from `f17f3f61-…` to `1afc68ab-…`. The old ID has no DynamoDB rows and no current S3 objects; the new one was first published 2026-09-25 (rev 1) and republished 2026-09-28 (rev 2, same `logic_id`). It is the only registry entry whose display name contains `bid_ask`, so there is no duplicate. This fits a purge followed by a new publish (`_forget_registry_link()` drops the link after a successful purge), but the purge itself was not confirmed from logs. ID reuse worked for rev 2. The trader's saved `bid_ask_spread_capture.py` matched rev 1, not rev 2 (rev 2 adds type annotations to `mission`/`objective`/`leg_mode`, plus a blank line); it was updated to rev 2 and its sha256 now matches the registry. Also found that `simple_agent` has no remaining registry rows or current S3 objects (how the cleanup happened isn't recorded), but `.registry_links.json` still mapped it to the purged ID `59600adc-…`. That entry was removed by hand, so the next publish under that name gets a new ID. Purging again would not have removed it: the registry returns 404 when `LATEST` is missing, and Studio only calls `_forget_registry_link()` after a successful purge. Added the missing 2026-09-25 and 2026-09-28 rows below. |
| 2026-09-28 | **`fix: resolve strategy objective server-side instead of a locally re-implemented regex`** (`7674f97`). The old regex missed annotated declarations (`objective: StrategyObjective = ...`) and silently defaulted to `SIGNAL_DRIVEN`. `_preview_objective()` in `agent.py` now calls strategy_server's `POST /strategies/preview` (the same Validator-backed extraction publish uses) and returns `None` if it can't resolve a value. `/parse-strategy` and `/run-strategy` forward the caller's `Authorization` header to it. `_phase_submit` now stops with a clear error when the objective is missing, instead of sending `objective: null`. **New env var: `STRATEGY_SERVER_PREVIEW_PATH`** (see Environment Setup). Tests: `backend/tests/test_agent_objective_preview.py` (6). |
| 2026-09-25 | **`feat: require on_order_cancel_rejected as a strategy callback`** (`67bd639`). The supervisor forwards failed cancels as `OrderCancelRejected`, but `LumitecBaseStrategy` has no default handler, so rejected cancels were ignored. The prompts (`strategy_structure.md`, `strategy_generation.md`, `constraints.md`, `validation_loop.md`) now require the callback. `strategy_structure.md` also says to keep tracking an order ID until `on_order_canceled` or `on_order_filled` confirms it, including after a rejected cancel, and to take fill side from `event.order_side`. Also fixed a `LumiteBaseStrategy` typo in the `strategy_generation.md` template. |
| 2026-09-25 | **`fix: deterministically patch missing scaffold fields when LLM repair fails`** (`6e85b68`). If the LLM repair pass still leaves scaffold issues, `_patch_generation_scaffold()` adds a missing version header or risk fields (`max_position`, `max_loss`, `max_active_orders_per_side`, `max_order_rate_per_second`), then re-checks. Risk fields are inserted in both `Config` and `ConfigParams`, with fixed defaults from `_GENERATION_RISK_FIELD_DEFAULTS`. Structural issues (missing or misordered classes, missing methods) are not patched and still fail generation if the repair pass doesn't fix them. |
| 2026-09-25 | **`fix: analyze-execution silently truncating or ending without a real answer`** (`f97d369`). After 20 query rounds, `_stream_with_query_tool` in `main.py` now makes one final call without the query tool to get a written analysis, instead of only showing "budget exhausted". `max_tokens` is now 8192 (was 4096) on all four LLM calls (Anthropic and OpenAI), so reasoning is less likely to cut off the answer. |
| 2026-09-18 | **External fix (applied, pushed — not yet live-verified): event-broadcast ordering bug, `order-strategy-system`.** The handoff brief from the diagnosis below was implemented as written: `ingest_event()` in `supervisor/core/event_router.py` now sends the raw mapped `ui_event` to `_SSE_QUEUE` immediately after `ui_event["seq"]`/`ui_event["strategy_id"]` are set — before the `should_bypass` check and before the leg/strategy aggregation pipeline — instead of only via the old unconditional fallback at the end of the function. The `should_bypass` branch's own send and the tail fallback send were both removed so no event type is enqueued twice. `order.fill` (and any other raw event whose aggregation cascade completes a strategy) is now queued ahead of `leg.partial`/`strategy.completed`/etc. derived from it, matching `seq` order. Committed `970236c` on branch `nt-upgrade/1.231.0` in `order-strategy-system`, pushed to origin. **Still open:** live Kafka verification (consume `lumitec.oms.events`, check `ts_ingested` order on a single-fill-completes-strategy run) and a multi-fill/partial-fill regression check have not been run yet — see Known Open Issues. |
| 2026-09-18 | **External diagnosis (not fixed here): event-broadcast ordering bug in `order-strategy-system`.** A template strategy whose single order fills and completes it in one pass never showed an `order.fill` event in the browser feed — jumped straight from `order.accepted` to `leg.partial`. Confirmed via a raw Kafka consume (see "Kafka event pipeline" under Known Open Issues) that the event *does* reach `lumitec.oms.events`, but lands after `strategy.completed`. Root cause is deterministic, not a race: `supervisor/core/event_router.py`'s `ingest_event()` runs the aggregation pipeline (which sends `leg.partial`/`strategy.completed`, derived from the raw event) *before* reaching the unconditional fallback that sends the raw event itself — so any raw event whose aggregation cascade includes a strategy completion is always broadcast after its own effects. A precise handoff brief (exact fix: move the raw-event send to right after `ui_event["seq"] = next(_UI_SEQ)`, before aggregation) was written for an `order-strategy-system` session — **not yet applied**. See Known Open Issues. |
| 2026-09-18 | **External fix (deployed): registry publish-idempotency + purge Decimal-format bug, `lumitec-desk-cloud`.** Republishing byte-identical code was minting a new registry revision (+ S3 objects) every time; `publish_strategy()` in `lambdas/strategy_server/lambda_function.py` now compares the incoming publish against the `LATEST` item's content (code hash, params, leg_schema, mission/objective/leg_mode, submission_method) and returns `{"status": "unchanged"}` instead of writing when nothing changed (`force: true` bypasses the check). The same deploy also carried the `_s3_key()` `Decimal`/`:010d` formatting fix for `purge_strategy()` that had been diagnosed earlier (crashed after deleting the `LATEST` DynamoDB row but before touching `VERSION` rows or S3 — `simple_agent`'s leftover state was resolved by 2026-12-01, see that row). Confirmed live: Lambda `lumitec-demo-strategy-server` redeployed 2026-09-18T14:50:33Z (new `CodeSha256`, new runtime init). No code changed in this repo. |
| 2026-09-18 | **External TODO (handoff written, not implemented): `lumitec-desk-ui` doesn't surface `logic_id`/`version`.** `src/wiring/api/strategyServer.ts`'s `StrategySummary`/`GetCodeResponse` drop the registry's identity fields entirely. Handoff brief written (add the four identity fields to both types + populate from the registry response; show a version badge in `NewStrategyDialog.tsx`'s picker around line 314; deliberately do **not** thread identity into `mapDraftToOrchestrator.ts`/`orchestrator.ts`'s submit payload — mirrors the same decision made in this repo, see below). Not yet applied. |
| 2026-09-18 | **`feat: unpublish and permanent-delete (purge) for published strategies`** (`d37050a`). Two owner-only registry mutation proxies: `DELETE /published-strategies/{sid}` (unpublish — hides from everyone but the owner, reversible by republishing) and `DELETE /published-strategies/{sid}/purge` (permanent — requires already-unpublished + `{"confirm": true}`; uses `httpx`'s `.request("DELETE", ..., json=...)` since `.delete()` has no body param). Extracted `CodePanel.tsx`'s inline `ConfirmDialog`/`AlertDialog` into shared `frontend/src/components/Dialogs.tsx` so `IntentInput.tsx`'s new Unpublish / "Delete permanently…" buttons (Sandbox / Published Agents picker) can reuse them. Tests: `backend/tests/test_unpublish_purge.py` (9). Verified live end-to-end via direct DynamoDB/S3 checks (see the two 2026-09-18 external-fix rows above for the purge Decimal-bug context). |
| 2026-09-18 | **`feat: immutable strategy identity (logic_id/version/sha256) across publish and browse`** (`0d93126`). `publish-strategy` computes `sha256` of the stripped code, forwards it (and a remembered `logic_id` from a per-trader `.registry_links.json`) so republishing under the same local name updates the existing registry entry instead of minting a duplicate; response now includes `logic_id`/`version`/`sha256`. `GET /published-strategies` and `GET /published-strategies/{sid}` normalize the same three fields (plus `submission_method`/`unpublished` on the single-strategy route), falling back to legacy `strategy_id`/`user_version`/`strategy_hash` field names for registry entries that predate the canonical ones. Studio's publish badge and the Sandbox/Published-Agents picker both surface `logic_id`/`sha256`/a short version label (`"1.0.0 rev2"`); the badge also distinguishes a no-op ("unchanged") republish from a real new version once the registry started returning `status: "unchanged"` (see the idempotency fix above). Deliberately **not** threaded into the resubmit-to-orchestrator payload — identity describes the artifact, submission describes what to run. Tests: `backend/tests/test_publish_visibility.py` (+4), `test_published_library.py` (+2). |
| 2026-09-18 | **`feat: clarify mission/objective guidance; require forced_stop() everywhere`** (`6993776`). Root cause of "strategy fills its order, logs it's stopping, but never emits a terminal event" (UI hangs forever): every example in `backend/prompts/strategy_structure.md`/`strategy_generation.md` used `objective = SIGNAL_DRIVEN` — the one objective the supervisor's aggregator never auto-completes — and the prompt told the model to call plain `self.stop()` on success, which skips the `FORCED_STOP` lifecycle event the aggregator needs to ever emit a terminal SSE event (`constraints.md` already said to always use `forced_stop()`; this file contradicted it). Replaced the bare mission/objective enum lists with decision tables (when to use each, and whether the supervisor auto-completes it or the strategy must call `forced_stop()` itself), swapped the repeated example to `EXECUTION`/`TARGET_QTY`/`FINITE`, and rewrote "Graceful stop" to always require `forced_stop(reason, stop_reason)` — `stop_reason="MANUAL"` for normal completion, now a documented valid value alongside `TIME`/`RISK`/`SYSTEM`. Verified: re-ran the same template-agent prompt, confirmed `strategy.completed` fired (`stop_reason: null` — aggregator auto-completed via `TARGET_QTY`, no explicit `forced_stop()` call even needed). |
| 2026-09-18 | **`fix: catch Config re-nesting introduced by the validation fix loop`** (`f4f8b64`). `_unnest_config_classes()` only ran once, before `_phase_submit`'s retry loop started; a fix-loop patch that itself re-nested `Config`/`ConfigParams` (e.g. adding a missing method inside the wrong class) went uncaught on every subsequent retry, so the same still-broken code kept getting resubmitted. Now re-run after every patch. Also strengthened `validation_loop.md`'s Pattern-0 instructions to say explicitly where `Config` belongs. |
| 2026-09-18 | **`fix: unsubscribe_market_data() wrong keyword args in prompt + validator`** (`fe698ae`). Both the generation prompt's examples and Studio's own local validator regex (`agent.py`'s `_QUOTE_UNSUB_RE`) used `subscribe_quotes=`/`subscribe_trades=` for the *un*subscribe call — the real keyword args are `unsubscribe_quotes`/`unsubscribe_trades` (`lumitec/strategy/base.py`). The wrong names would `TypeError` at runtime, yet the validator's regex was written to match them, so it passed broken code and rejected correct code. |
| 2026-09-18 | **`fix: update stale Claude model config (4.6 -> 5)`** (`4a0c292`). Sonnet/Opus 4.6 were superseded by the 5 family; `DEFAULT_GENERATE_MODEL`/`AVAILABLE_MODELS` in `agent.py`, the model picker in `IntentInput.tsx`, and `App.tsx`'s default all still pointed at the old names. |
| 2026-09-09 | **Publish visibility forwarding.** The strategy server gained a per-strategy visibility model (`private`/`shared`/`public`/`platform`). `PublishStrategyRequest` now carries `visibility` (default `private`); `publish_strategy` forwards it verbatim in the publish payload (identity stays server-derived from Cognito). `CodePanel.tsx` adds a `private`/`shared`/`public` selector next to Publish (`platform` deliberately omitted — admin-assigned only), sends `visibility` in the body, and shows a `"…visibility not permitted"` message on a 403. Tests: `backend/tests/test_publish_visibility.py` (3). **End-to-end verify (publish each value on the live server + cross-org read) still pending — needs live Cognito auth + two org-scoped users.** |
| 2026-09-03 | **Fix: dev `validation_profile` was dropped on resubmit.** `ResubmitStrategyRequest` in `main.py` didn't declare `validation_profile`, so Pydantic silently discarded the field the frontend sends and every resubmit validated as `prod` (rejecting dev-only code like `open()`). Added the field, passed it into `run_resubmit_workflow()`, and replaced the inline ternary in `agent.py` with `_normalize_validation_profile()` — `dev`/`development`/`research` (case-insensitive) → `development`, everything else incl. `prod`/`None` → `production` (the old expression mishandled a literal `"development"`). Tests: `backend/tests/test_resubmit_validation_profile.py` (3). **NOTE:** `pytest` is not in `backend/requirements.txt` or the venv — installed ad hoc this session (`pip install pytest` into `backend/.venv`); add it to a dev-requirements file if tests become routine. |
| 2026-09-02 | **Security fix (`4028e38`): the strategy-events SSE relay is now auth-gated.** `/strategies/{id}/events` requires a valid Cognito token, accepted as a `?token=` query param (EventSource can't send an `Authorization` header). In cloud mode `_iter_websocket_events` now forwards that token to the Kafka fanout (`wss://events.clouddesk.lumitec.com/`), which requires it at handshake and filters events by the caller's entitled supervisors (`lumitec-event-bridge`) — previously the relay connected anonymously and was almost certainly being rejected in cloud deployments. `auth.py` gained `resolve_claims_and_token()`; frontend `App.tsx` appends `peekIdToken()` to the EventSource URL. Local-mode `_iter_gateway_events` (talks to `oms-sse-gateway`, no auth concept) is unchanged. |
| 2026-08-28 | Created this runbook. Studio's Cognito auth + real command-plane migration landed in two commits (`08bc034`, `14e432d`) — code complete, **not yet live**: the Cognito app client / web UI infra in `lumitec-desk-cloud/terraform/my.plan` has not been applied. Added prompt caching (`cache_control: ephemeral`) on the static Anthropic system prompts in `backend/agent.py`. |

---

## Contents

1. [What This App Is](#what-this-app-is)
2. [Architecture](#architecture)
3. [Repository Structure](#repository-structure)
4. [Environment Setup](#environment-setup)
5. [Running Locally](#running-locally)
6. [API Surface (backend/main.py)](#api-surface-backendmainpy)
7. [Current Operational Status](#current-operational-status)
8. [Known Open Issues](#known-open-issues)
9. [Hard Constraints](#hard-constraints)
10. [Related Docs](#related-docs)

---

## What This App Is

A web app where traders describe or paste a trading strategy and Claude autonomously
executes the lifecycle (generate → validate → submit → simulate). The frontend is a
Monaco-editor-based React app; the backend is a thin FastAPI relay between the browser,
Claude (Anthropic API), and the real trading command plane in `lumitec-desk-cloud`.

**Stack**
- Frontend: React 18 + Zustand + Monaco Editor (`@monaco-editor/react`), Vite dev server on port `5174`
- Backend: FastAPI on port `8089`, SSE streaming to the browser
- Agent: Anthropic streaming API (`messages.stream` / `messages.create`) — see `backend/agent.py`
- Auth: Cognito Hosted UI (OAuth code flow) — see `backend/auth.py`, `frontend/src/auth/`
- Command plane: real `lumitec-desk-cloud` orchestrator + strategy_server, reached over HTTPS API Gateway

## Architecture

```
Browser (Vite :5174)
  ├── fetch  → :8089 (FastAPI) → MCP (:8002)              control plane: generate / test / reason
  ├── fetch  → :8089 (FastAPI) → chosen environment's orchestrator    submit / stop / pause / resume / status / logs
  └── SSE    → :8089 (FastAPI) → chosen environment's event stream    real-time strategy events (ws:// or http://)
```

The browser talks only to `:8089`. The backend is the single intermediary:
proxies REST calls to the orchestrator, relays real-time events (WebSocket or SSE
depending on `SSE_GATEWAY_URL`'s scheme — see `main.py`'s `is_websocket_source` check),
and holds the MCP session used for the LLM-driven generate/test/reason phases.

**Port map**

| Port | Role |
|---|---|
| 5174 | Frontend dev server (Vite) |
| 8089 | Studio backend (FastAPI) — the only thing the browser talks to |
| 8002 | MCP server (control-plane tools: generate / test scenarios / reasoning) |
| — | Orchestrator + SSE gateway are **remote** now (see below), not local ports |

**Trading environments.** `usa` and `nuam` each have their own orchestrator, event
stream and user identities (`backend/environments.py`). A page uses one at a time,
and each call names it by ID; there's no default. The strategy server (publish,
browse, preview, objective lookup) is shared.

**Local dev vs. real deployment — one codebase, config-selected.** This is separate
from trading environments, and is entirely driven by env vars:
- `ORCHESTRATOR_URL` / `STRATEGY_SERVER_URL` point at either `localhost:8000`/`8001`
  (local `order-strategy-system` sandbox) or the real API Gateway URL in
  `lumitec-desk-cloud`.
- `SSE_GATEWAY_URL`'s **scheme** picks the transport: `ws://`/`wss://` → WebSocket
  fanout (real deployment), `http://`/`https://` → local SSE gateway.
- `COGNITO_USER_POOL_ID` / `COGNITO_REGION` being unset effectively disables Cognito
  JWT verification (local/no-auth mode); setting them turns on real verification.

## Repository Structure

```
backend/
  main.py              FastAPI app — all HTTP/SSE endpoints, thin proxy to orchestrator
  agent.py             Claude/OpenAI orchestration: generate, validate, submit, monitor phases
  run_facts.py         Rule-based facts and warnings shown directly to the user
  run_metrics.py       Deterministic metrics for a saved run (shared by all analyses)
  order_safety.py      NUAM submit checks, NUAM AI rules, and when AI may rewrite rejected code
  environments.py      Trading environments (usa, nuam): IDs and their URLs
  auth.py              Cognito JWT verification + demo entitlement resolution
  prompts/             Static system prompt files (structure, generation, validation_loop, testing, reasoning, monitor)
  requirements.txt
  .env / .env.example
frontend/
  src/App.tsx          Top-level store + layout
  src/auth/            cognito.ts (Hosted UI OAuth flow), sessionStore.ts
  src/components/      CodePanel, IntentInput, RunQA, StrategyLogs, ClearRunsDialog, LoginGate, ...
  .env.local / .env.example
data/
  strategies/          Strategy source files the supervisor loads — see note below
  runs/                Per-run SQLite result databases
```

**Strategy files the supervisor loads live at**
`data/strategies/shared/ECX_001/` and `data/strategies/<TRADER_ID>/` —
edit these, not any copies under `lumitec-strategy-workspace/`.

## Environment Setup

Copy both example files and fill in real values:

```bash
cp backend/.env.example backend/.env
cp frontend/.env.example frontend/.env.local
```

**`backend/.env`**
| Var | Purpose |
|---|---|
| `ANTHROPIC_API_KEY` | Claude API key |
| `MCP_SERVER_URL` | Control-plane MCP server (default `http://localhost:8002/sse`) |
| `PORT` | Backend port (default `8089`) |
| `ORCHESTRATOR_URL` / `STRATEGY_SERVER_URL` / `STRATEGY_SERVER_PUBLISH_PATH` | Real command-plane base URLs — see `lumitec-desk-cloud/OPS_RUNBOOK.md` for the current invoke URL if it's changed |
| `STRATEGY_SERVER_PREVIEW_PATH` | Path appended to `STRATEGY_SERVER_URL` to resolve a strategy's objective. Set to `/preview` for the real deployment, where the base URL already ends in `/strategies`. For local dev with a bare `host:port`, use `/strategies/preview` (the code default when unset; `.env.example` sets `/preview`). If this is wrong, the preview call fails and submit stops with "Could not resolve this strategy's objective" |
| `SSE_GATEWAY_URL` | Real-time event source; scheme (`ws(s)://` vs `http(s)://`) picks transport |
| `NUAM_ORCHESTRATOR_URL` / `NUAM_SSE_GATEWAY_URL` | The `nuam` environment, unavailable unless both are set (both set locally and live-tested 2026-12-01). NUAM-TEST-1 only accepts a session window on today's UTC date. `ORCHESTRATOR_URL` and `SSE_GATEWAY_URL` are the `usa` environment |
| `COGNITO_USER_POOL_ID` / `COGNITO_REGION` / `COGNITO_APP_CLIENT_ID` | Cognito verification config — populated, terraform applied, see [Current Operational Status](#current-operational-status) |
| `DEMO_USER_ENTITLEMENTS` | JSON map, Cognito email → `{"usa": {...}, "nuam": {...}}`, each with `account_id`, `trader_id` and `supervisor_ids`. The older flat `{account_id, trader_id, supervisor_ids}` format means USA only. Badly formed entries, or both formats for one user, stop the backend from starting. Manually-maintained stopgap — adding a user here does NOT grant access; access is enforced by the orchestrator's entitlements table (grant via `lumitec-desk-cloud/scripts/seed_entitlement.py`) |

**`frontend/.env.local`**
| Var | Purpose |
|---|---|
| `VITE_COGNITO_DOMAIN` | Hosted UI domain (shared with `lumitec-desk-ui`) |
| `VITE_COGNITO_CLIENT_ID` | Studio's own dedicated app client — populated, terraform applied |
| `VITE_COGNITO_REDIRECT_URI` / `VITE_COGNITO_LOGOUT_URI` | OAuth callback/logout URLs, default `http://localhost:5174/...` |

## Running Locally

```bash
# Backend (FastAPI, :8089)
cd backend
source .venv/bin/activate
python main.py

# Frontend (Vite, :5174)
cd frontend
npm run dev
```

After editing `backend/.env`, run `touch backend/main.py` to reload the backend;
the reloader only watches `.py` files, and refreshing the page doesn't reload
settings.

Tests (mocked; nothing reaches a live service), from the repo root:

```bash
(cd backend && source .venv/bin/activate && pytest tests)
(cd frontend && npm test && npm run build)
```

## API Surface (backend/main.py)

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Liveness + reports configured `mcp_server` |
| GET | `/models` | Available LLM models |
| GET | `/environments` | The user's available environments, with account, trader and supervisors. Never returns URLs. Requires a Cognito token |
| GET/PUT | `/strategies`, `/strategies/{name}` | List / load / save strategy source |
| POST | `/parse-strategy` | Parse pasted code into metadata. Requires `environment`; NUAM leaves symbols and `max_loss` blank. Forwards the caller's `Authorization` header to strategy_server's preview route to resolve `objective` internally, but the response doesn't include it (only `class_name`, `legs` and `params`), so this route can't confirm that the lookup worked |
| POST | `/resubmit-strategy` | Submit existing code. Requires `environment` (an ID) and `supervisor_id`. Saves the run record before each request; if it can't, that request isn't sent. NUAM also requires `start_time`, `end_time` (with time zones) and `max_loss_confirmation` (`amount`, `currency`, `symbols`; never forwarded) |
| POST | `/publish-strategy` | Publish current code to the strategy server. Body takes `visibility` (`private` default \| `shared` \| `public` \| `platform`) forwarded as-is in the payload; owner/account/org are derived server-side from the Cognito token. Server 422s an unknown value, 403s a `platform` publish without `platform-admins`. Studio UI offers `private`/`shared`/`public` only. Also computes+forwards `sha256`, reuses a remembered `logic_id` for the same local name (updates instead of duplicating), and returns `logic_id`/`version`/`sha256` — see identity metadata in the change log |
| GET | `/published-strategies` | Read-only registry proxy — list entries visible to the caller, each tagged `mine`/`group` and normalized `logic_id`/`version`/`sha256` |
| GET | `/published-strategies/{sid}` | Read-only registry proxy — merged metadata + source for opening a published strategy in the editor (Sandbox / Published Agents picker) |
| DELETE | `/published-strategies/{sid}` | Unpublish (owner-only) — hides from everyone but the owner; reversible by publishing again under the same `logic_id` |
| DELETE | `/published-strategies/{sid}/purge` | Permanently delete (owner-only) — body requires `{"confirm": true}`; registry enforces already-unpublished as a two-step gate |
| POST | `/run-strategy` | Generate, check and optionally test a strategy, then return its submit form (SSE). Doesn't submit. Requires `environment` |
| POST | `/strategies/{id}/stop` \| `/pause` \| `/resume` | Proxy to the environment's orchestrator. Requires `environment` and `supervisor_id`. Checked first: 422 bad environment, 401 no login, 403 not set up, 409 doesn't match the saved run |
| PATCH | `/strategies/{id}/params` | Same checks; updates strategy parameters |
| GET | `/strategies/{id}/status` \| `/logs` \| `/events` | Proxy / relay from the environment's orchestrator and event stream, with the same checks (`/events` requires `environment` but has no supervisor; its 409 comes before any stored event is replayed). `/events` requires a Cognito token as a `?token=` query param (EventSource can't set a header); in cloud mode the token is forwarded to the fanout, which filters by entitlement |
| GET | `/strategies/{id}/run-facts` | Rule-based facts and warnings for a run, plus its saved environment and supervisor (null = not recorded). No model calls or source code in the response. Requires a Cognito token |
| GET | `/strategies/{id}/run-context` | Data for a past run. Slippage and drawdown are given separately for each currency (`*_by_currency`); there are no combined values |
| GET/DELETE | `/run-databases` | List / clear run result DBs. The list includes each run's saved environment and supervisor (null = not recorded) |
| GET | `/analysis-prompts` | Curated post-run analysis prompts |
| POST | `/analyze-execution`, `/ask-run` | Post-run Q&A over a run's data |

All routes are registered **without** an `/api` prefix — the Vite dev proxy strips
`/api/*` → `/*` before forwarding to `:8089`. See [[feedback_vite_proxy_and_json]] memory.

## Current Operational Status

- **USA/NUAM environments and currencies: built and live-tested (2026-12-01).** A USA
  run and a NUAM run (CALICHERAA, CLP) both finished with Studio's orders, shares and
  P&L matching the final event (see Change Log). Not yet tested live: USD on NUAM and
  a mixed-currency rejection (these need a USD instrument), Stop while orders or a
  position are open, and AI analysis of a CLP run. On NUAM, choose a session window
  entirely on today's UTC date (before 7:00 PM EST, both times on the same EST day);
  Studio doesn't check this yet.
- **Cognito auth + real-infra submit flow: live.** `backend/auth.py` and
  `frontend/src/auth/cognito.ts` are implemented and merged (commits
  `08bc034`, `14e432d`, `4028e38`), and `_phase_submit` in `agent.py` submits
  directly to the real orchestrator with real
  `account_id`/`trader_id`/`supervisor_id`. The strategy-events SSE relay is
  auth-gated and forwards the caller's token to the cloud fanout (`4028e38`).
  The terraform plan that creates the Studio's dedicated Cognito app client
  and web UI infra has since been applied — `COGNITO_APP_CLIENT_ID` /
  `VITE_COGNITO_CLIENT_ID` are populated in `backend/.env` /
  `frontend/.env.local`, and this whole 2026-09-18 session's live testing
  (publish/unpublish/purge, etc.) went through real Cognito login. Proactive
  ID-token refresh was added 2026-09-18 (see change log) so a long session no
  longer 401s once the 1-hour ID token goes stale.
- **Standalone strategy validator is gone from the pre-submit loop.** There is no
  HTTP validate endpoint reachable from Studio in the real deployment (the
  validator Lambda is IAM-restricted, only invokable from inside the
  orchestrator/strategy_server Lambdas). The generate-time loop now only runs
  free local checks (e.g. market-data lifecycle shape); full validation happens
  at submit time against the real orchestrator. Only a 422 with the validator's
  own errors goes to the LLM fix loop; any other 422 is shown and stops there. Separately,
  `objective` is resolved through strategy_server's preview route (`7674f97`),
  not parsed locally. This is used for metadata, not as a pre-submit validation
  step, but submit stops if `objective` can't be resolved.
- **Prompt caching added** on the static generation/fixing/testing/reasoning
  system prompts (`agent.py`, `_stream_text` / `_complete`) via
  `cache_control: {"type": "ephemeral"}`. Not yet measured against real traffic —
  worth checking `usage.cache_read_input_tokens` on a live run.
- **Registry identity + unpublish/purge are live and verified end-to-end.**
  Publish/browse now carry `logic_id`/`version`/`sha256`; unpublish and purge
  were confirmed directly against DynamoDB/S3 (`lumitec-demo-strategy-registry`
  / `lumitec-demo-strategy-artifacts`, `AWS_PROFILE=clouddesk-demo`). Republish
  idempotency (identical code → no new revision) and the purge Decimal-format
  bug were both fixed and deployed on the `lumitec-desk-cloud` side
  2026-09-18 — see change log. `lumitec-desk-ui` does not yet surface any of
  this (handoff written, not applied — see Known Open Issues).

## Known Open Issues

- **Studio doesn't check NUAM's same-UTC-day window before submitting.**
  NUAM-TEST-1 rejects a session window that isn't entirely on today's UTC date
  with a 422 ("start_time and end_time must be today (…) in UTC"). Studio shows
  the error and doesn't retry or rewrite code, but each rejected submit leaves an
  empty run database in the past-run list (three from 2026-12-01: `4012852c`,
  `72b1f719`, `637dce14`, kept). In EST, choose both times on the same day before
  7:00 PM. A form and backend check was offered on 2026-12-01 and not yet agreed.
- **NUAM runs show `order.cancel_rejected` with "Unknown OrigClOrdID".** Seen in
  NUAM run `36a11365` (2026-12-01), which still ended flat with matching totals.
  Not investigated; possibly related to the USA stuck-cancel issue below.
- **`position.update` P&L on NUAM may be whole CLP.** In run `36a11365`, one
  position closed 0.003 CLP higher on 100 shares (about 0.30 CLP) but reported
  `realized_pnl` 0. Use the strategy P&L for run totals, not a sum of position P&L.
  Not confirmed.

- **`duration_minutes: 10` isn't a reliable time limit.** Studio sends it with every
  submit, but a run on 2026-12-01 lasted 1,153 s. Don't rely on it to stop a run.
- **Run Q&A chats aren't saved.** Reloading the page, or switching to the Code or
  Logs tab, clears the chat. If an answer is in progress, it's lost too, but may
  still be charged. Reloading also clears the selected run, but saved runs can be
  reopened from the Run Q&A menu. A run still going after a reload can be viewed
  there, but Stop won't control it and its new events aren't saved. Saving frontend
  files during development can also reload the page.
- **`BidAskSpreadCapture` may have been stuck on an unconfirmed cancel; check USA-1.**
  In run `BidAskSpreadCapture-b32cc1ab-USA_001`, buy order
  `O-BidAskSpreadCapture-002-121:A-OPEN` (100 @ 350.11) got a cancel request
  (event 1102) before its accept was recorded (event 1103). No fill, cancel or
  cancel rejection was recorded for it. The paired sell filled, leaving the strategy
  at -100 with no more orders for about 104 s, until Stop. Its code places no orders
  while one is unresolved, so this would block quoting. The 10 "Spread too tight"
  messages in that time don't explain all of it: a spread that stayed tight, with
  regular quotes, would log about once a second. Quote data isn't saved, so this
  isn't proven. If the order was still unresolved at Stop, `on_stop` would have
  skipped closing the position (`FLATTEN SKIPPED`). **Check both the order and the
  AAPL position.**
- **Analysis answers can contradict the computed metrics.** The 2026-12-01 Behavior
  answer said the run ended flat when every source said -100. Check important
  claims against the metrics. `run_facts.py` now checks positions and unresolved orders without a model, and the Studio shows the results above the chat for the selected run.
- **A run stopped from Studio shows `STOPPED_UNKNOWN`, not `STOPPED_BY_USER`.**
  USA-1 sent `stop_reason: "RPC stop request"` after a Studio Stop. Before mapping
  it to `STOPPED_BY_USER`, check whether it can come from anything other than a
  user Stop.
- **Anything after the terminal event isn't saved.** The `/events` relay closes on
  the terminal event, so later position-closing events are missed. Run
  `BidAskSpreadCapture-b32cc1ab-USA_001` ended with `net_qty: -100` (short 100 AAPL)
  and unrealized P&L of 0. That doesn't show whether the position was closed
  afterward; check it on the supervisor. Any fix must still let only a terminal
  event end a run.
- **Analysis answers can still be cut off at `max_tokens` (8192 per call).** This
  happened to Analyze Performance in the 2026-12-01 baseline. Users now get a
  warning, but the answer isn't continued. Check whether the shared metrics make
  this less common when the analyses are re-measured.
- No timeout warning to the user if the SSE/WebSocket relay silently loses
  connection during a simulation — not actively broken, just unguarded.
- VSCode may show false-positive import squiggles in `agent.py`/`main.py` if the
  editor isn't pointed at `backend/.venv/bin/python` (it defaults to system Python).
- **`duration_minutes` name collision.** `LumitecStrategyConfig`
  (`order-strategy-system/lumitec/strategy/config.py`) reserves `duration_minutes`
  (`0` = run indefinitely); the supervisor injects the orchestration value into
  every strategy's `Config` (`lumitec_controller.py`). A strategy that also
  declares its own `duration_minutes` param with a `> 0` rule (e.g. the latency
  probe) fails to start: `Failed to start strategy …: duration_minutes must be
  > 0`. `_phase_submit` hardcodes `"duration_minutes": 10` in the submit payload
  regardless of the strategy's parsed value. Not yet fixed — options: Studio
  sends the strategy's real `strategy_params["duration_minutes"]` instead of the
  hardcode, or the strategy renames its param. Same trap applies to any other
  name a strategy shares with a reserved `LumitecStrategyConfig` field.
- Backend `--reload` (WatchFiles) can hang on "Waiting for connections to close"
  when an outbound cloud-fanout WebSocket from an `/events` relay is still open;
  kill and restart the process (`lsof -ti tcp:8089 | xargs kill -9`) rather than
  waiting it out. Also seems to kill the frontend dev process — restart both
  together.
- **`order.fill`-before-`strategy.completed` ordering bug — fixed in
  `order-strategy-system` (`970236c`, branch `nt-upgrade/1.231.0`, pushed),
  not yet live-verified.** `ingest_event()` in `supervisor/core/event_router.py`
  used to send aggregation-derived events (`leg.partial`, `strategy.completed`,
  …) *before* the unconditional fallback that sent the raw triggering event,
  so the raw event's own effects always reached the wire first. The raw-event
  send now happens immediately after `ui_event["seq"] = next(_UI_SEQ)`, before
  aggregation — see the 2026-09-18 change log entry above for the exact diff.
  **Remaining:** a live Kafka verification (single-fill-completes-strategy run,
  confirm `order.fill` precedes `leg.partial`/`strategy.completed` in
  `lumitec.oms.events` by `ts_ingested`) and a multi-fill/partial-fill
  regression check haven't been run yet. No Studio-side change needed — once
  verified, Studio's close-on-terminal `/events` relay behavior (`main.py`,
  `api_strategy_events`) is correct by construction.
- **`lumitec-desk-ui` doesn't surface `logic_id`/`version`.** Handoff brief
  written 2026-09-18 (`src/wiring/api/strategyServer.ts` types + a version
  badge in `NewStrategyDialog.tsx`'s picker); not yet applied.

**Diagnosing "an event never arrived" reports — check Kafka directly.**
The real-deployment event pipeline is: supervisor's local OMS/Admin SSE
gateways → `event-bridge` (SSE client, on the supervisor EC2 host,
`i-0be3aa163d4167a9d`) → self-managed single-node KRaft Kafka broker on EC2
(`i-02bc6f3412abeef82`, private IP `10.10.10.63:9092`, topic
`lumitec.oms.events` — 7-day retention) → `event-bridge-fanout` (Kafka
consumer + WebSocket broadcaster, on the Kafka host) → Studio's `/events`
relay. To check whether an event actually made it into Kafka (vs. never
being produced at all), use SSM on the Kafka host:
```bash
aws ssm send-command --instance-ids i-02bc6f3412abeef82 \
  --document-name AWS-RunShellScript \
  --parameters 'commands=["timeout 25 /opt/kafka/bin/kafka-console-consumer.sh \
    --bootstrap-server localhost:9092 --topic lumitec.oms.events \
    --from-beginning --timeout-ms 20000 | grep -i <strategy_id suffix>"]'
# then: aws ssm get-command-invocation --command-id <id> --instance-id i-02bc6f3412abeef82
```
Compare each event's `source_seq` (original order) against `ts_ingested`
(actual Kafka arrival order) — a mismatch is exactly the ordering bug above.
Both EC2 instances stop nightly outside `lumitec-desk-cloud`'s scheduler
window — check they're running first (`aws ec2 describe-instances`).

## Hard Constraints

- **Never touch supervisor code** (`order-strategy-system/`). It's a separate,
  stable system — bugs are always in the Studio, not there.
- **Never commit or push** in this repo (or `lumitec-desk-cloud`) without a fresh,
  explicit ask in the current turn. Working-tree edits are fine; committing/pushing
  is not assumed.
- **`lumitec-strategy-workspace/CLAUDE.md` is not used by the Studio** — ignore it
  entirely; all Studio behavior is defined by this repo's own code.
- FastAPI routes must **not** include an `/api` prefix (the Vite proxy strips it).
- Always parse JSON before comparing response fields — never string-match on
  serialized JSON (spacing isn't guaranteed).

## Related Docs

- `lumitec-desk-cloud/OPS_RUNBOOK.md` — authoritative for the command-plane infra
  itself: terraform apply procedure, EC2 inventory, SOD verification status,
  current invoke URLs.
