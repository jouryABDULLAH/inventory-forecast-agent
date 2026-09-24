# Sales domain

`sales.py` operates on canonical transaction DataFrames. It performs no I/O and
has no Google or LangChain dependencies. Tools load data through
`service.data.load_transactions()` before calling these functions.

- `filter_sales`: matching transaction rows, retaining extra columns and returning a copy.
- `calculate_daily_units_average`: total net quantity / inclusive calendar days.
- `calculate_weekly_units_average`: mean of complete Sunday-Saturday calendar-week totals.

Dates must be `YYYY-MM-DD`; both endpoints include the entire UTC day. This uses
the service layer's canonical UTC timestamps. Branch and SKU filters match exact
strings, preserving leading zeros. Omitted filters combine all selected sales.
Negative quantities (returns) are included. Averages measure units, not revenue.

Days without matching sales count as zero. Empty selections produce zero
averages. The source is assumed complete for the requested period: absent sales
cannot distinguish a zero-sales day from missing source history.

Weekly averages exclude partial weeks at both edges of the requested range and
include complete weeks with zero sales. A range containing no complete
Sunday-Saturday week raises an error instead of returning a misleading value.

The agent has separate `query_sales`, `calculate_daily_units_average`, and
`calculate_weekly_units_average` tools. `query_sales` now returns filtered transaction
records.
