Perform a comprehensive performance analysis of this strategy run. Start from the Computed Metrics and query the event log only for details they don't cover. If something can't be measured from this run's data, say so and why; don't estimate it:

**Profitability & P&L**
- Last recorded realised P&L, and unrealised P&L if available, **separately for each currency**. Never convert or combine currencies. Say if any currency wasn't recorded, or if amounts were left out as MIXED
- Any open position at the terminal event, and what that means for the P&L figures
- Fill events, filled quantity, and average buy and sell prices per symbol, with their currency
- Slippage (expected vs actual price) for each currency, only if it was recorded; flag any outliers

**Execution Quality**
- Orders with at least one fill, and fully filled orders, as a share of orders created (never use fill events ÷ orders: one order can have several fills)
- Cancellations, rejections and rejected cancels, with reasons
- Order churn and any signs of overtrading, judged against what this strategy is designed to do

**Risk & Drawdown**
- Realised drawdown, and total drawdown if available, for each currency; state what each one leaves out
- Whether any risk limit in the strategy's code was approached or triggered. Money limits are in the instrument's currency; only compare amounts in the same currency
- Time in position

**Signal Efficiency**
- Using this strategy's own entry and quoting rules, times it chose not to act and the recorded reasons
- Only count missed opportunities if the events record the signals needed to identify them

**Termination**
- How the run ended and the recorded stop reason. Don't call it a failure, a user stop or a risk stop unless the data says so

Summarise with a clear verdict: was this run profitable in each currency (with no combined result), execution-quality acceptable, and risk behaviour appropriate? Say how missing data limits the verdict.
