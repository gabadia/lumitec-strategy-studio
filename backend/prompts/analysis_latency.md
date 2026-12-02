Perform a latency and infrastructure timing analysis of this strategy run. Start from the Computed Metrics and query the event log only for details they don't cover. Use `ts_event` for order timing and `ts` only for gaps in received events; never subtract one from the other. If something can't be measured from this run's data, say so and why; don't estimate it. If you mention a price or amount, include its recorded currency. Never convert or combine currencies, or assume dollars:

**Reasoning Latency**
- Observe → decide → act latency, only if it's available. Don't pair reasoning events by guessing which ones belong together

**Order Lifecycle Timing**
- Order creation → acceptance, creation → first fill, and acceptance → first fill: min, median, p95, max and sample size
- Creation → cancellation for cancelled orders
- Separate system latency (creation → acceptance) from time a resting order spent waiting for the market. A slow fill of a resting limit order isn't a latency problem by itself
- Orders with no recorded fill, cancellation or rejection

**Event Delivery**
- Gaps between received events: median, p95, max, and the largest gaps. A gap can mean a quiet market, so look for other evidence before calling it a delivery problem
- Sequence order and `ts_event` order, using each metric's notes
- Bar timing, only if bar events were recorded

**Latency Spikes**
- The 3 slowest creation → acceptance times, with order IDs and timestamps

**Infrastructure Health**
- Any recorded connection, heartbeat or error events. If none were recorded, say that this doesn't prove there were no problems
- Whether a terminal event was recorded. Later events aren't saved

Summarise: does the recorded data show that latency or infrastructure behaviour materially affected execution quality? Say how missing data limits the conclusion.
