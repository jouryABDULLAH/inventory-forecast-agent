"""Pure sales calculations over validated canonical transaction DataFrames.

Date ranges include both endpoints and use UTC calendar days, matching the
canonical datetime column. Quantity means net units: negative returns are kept.
"""

from datetime import date, timedelta
from typing import Literal

import pandas as pd


def sales_breakdown(
    transactions: pd.DataFrame,
    group_by: Literal["branch", "product"],
    metric: Literal["units", "revenue", "transactions"],
    start_date: str | None = None,
    end_date: str | None = None,
    branch_id: str | None = None,
    product_id: str | None = None,
    top_n: int | None = None,
) -> list[dict[str, str | int | float]]:
    """Rank grouped net sales; infer missing dates before applying identifier filters."""
    if group_by not in ("branch", "product"):
        raise ValueError("group_by must be branch or product.")
    if metric not in ("units", "revenue", "transactions"):
        raise ValueError("metric must be units, revenue, or transactions.")
    if top_n is not None and (type(top_n) is not int or top_n <= 0):
        raise ValueError("top_n must be a positive integer.")
    for value in (start_date, end_date):
        if value is not None:
            _date_range(value, value)

    if start_date is not None and end_date is not None:
        _date_range(start_date, end_date)

    if transactions.empty:
        return []

    start_date, end_date = resolve_dates(transactions, start_date, end_date)

    selected = filter_sales(transactions, start_date, end_date, branch_id, product_id)
    if selected.empty:
        return []
    key = "branch" if group_by == "branch" else "sku"
    field = {
        "units": "total_units_sold",
        "revenue": "total_revenue_sar",
        "transactions": "total_transactions",
    }[metric]
    grouped = selected.groupby(key)
    if metric == "transactions":
        totals = grouped["transaction_id"].nunique()
    elif metric == "units":
        totals = grouped["quantity"].sum()
    else:
        totals = selected.assign(revenue=selected["quantity"] * selected["unit_price"])
        totals = totals.groupby(key)["revenue"].sum()
    result = totals.rename(field).reset_index().sort_values([field, key], ascending=[False, True])
    if top_n is not None:
        result = result.head(top_n)
    if group_by == "product":
        # Use the alphabetically first label if a SKU has inconsistent names.
        result.insert(1, "product_name", result[key].map(grouped["product_name"].min()))
    if metric == "revenue":
        result[field] = result[field].round(2)
    return result.to_dict(orient="records")


def resolve_dates(
    transactions: pd.DataFrame, start_date: str | None, end_date: str | None
) -> tuple[str, str]:
    """Resolve and validate history against full dataset bounds, before filtering."""
    if transactions.empty:
        raise ValueError("No sales history is available to resolve the historical period.")
    data_start = transactions["datetime"].min().date().isoformat()
    data_end = transactions["datetime"].max().date().isoformat()
    start_date = data_start if start_date is None else start_date
    end_date = data_end if end_date is None else end_date
    _date_range(start_date, end_date)
    if start_date < data_start or end_date > data_end:
        raise ValueError(f"Sales data is available from {data_start} to {data_end} only.")
    return start_date, end_date


def _date_range(start_date: str, end_date: str) -> tuple[pd.Timestamp, pd.Timestamp, int]:
    try:
        start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
        if start.isoformat() != start_date or end.isoformat() != end_date:
            raise ValueError
    except (ValueError, TypeError) as exc:
        raise ValueError("Dates must use YYYY-MM-DD format.") from exc
    if end < start:
        raise ValueError("end_date must be on or after start_date.")

    return pd.Timestamp(start, tz="UTC"), pd.Timestamp(end, tz="UTC"), (end - start).days + 1


def filter_sales(
    transactions: pd.DataFrame,
    start_date: str,
    end_date: str,
    branch_id: str | None = None,
    product_id: str | None = None,
) -> pd.DataFrame:
    """Return a copy filtered by inclusive UTC dates, branch, and SKU.

    Omitted identifiers include all branches/products. IDs match exactly and
    preserve leading zeros. Input must already follow the canonical schema.
    """
    start_date, end_date = resolve_dates(transactions, start_date, end_date)
    start, end, _ = _date_range(start_date, end_date)

    # a boolean filter for transactions whose calendar date falls within [start, end]
    days = transactions["datetime"].dt.normalize()
    mask = days.between(start, end)

    if branch_id is not None:
        mask &= transactions["branch"].eq(branch_id)
    if product_id is not None:
        mask &= transactions["sku"].eq(product_id)
    return transactions.loc[mask].copy()


def calculate_daily_units_average(
    transactions: pd.DataFrame,
    start_date: str,
    end_date: str,
    branch_id: str | None = None,
    product_id: str | None = None,
) -> float:
    """Net units divided by every calendar day in the inclusive date range.

    Zero-sales days count.
    No matches returns 0.0. With omitted filters, this is the combined daily
    average across selected branches/products, not an average per group.
    Dates must stay within the full source dataset's historical bounds.
    """
    _, _, day_count = _date_range(start_date, end_date)
    sales = filter_sales(transactions, start_date, end_date, branch_id, product_id)
    return float(sales["quantity"].sum()) / day_count


def historical_daily_units_average(
    transactions: pd.DataFrame,
    branch_id: str,
    product_id: str,
    start_date: str | None = None,
    end_date: str | None = None,
) -> float:
    """Infer missing dates from full history before branch/SKU filtering."""
    start_date, end_date = resolve_dates(transactions, start_date, end_date)
    return calculate_daily_units_average(transactions, start_date, end_date, branch_id, product_id)


def calculate_weekly_units_average(
    transactions: pd.DataFrame,
    start_date: str,
    end_date: str,
    branch_id: str | None = None,
    product_id: str | None = None,
) -> float:
    """Average net units across complete Sunday-Saturday calendar weeks.

    Partial weeks at either edge are excluded. Complete weeks with no matching
    sales count as zero. A range with no complete week is rejected. Omitted
    filters combine the selected branches/products.
    """
    start_date, end_date = resolve_dates(transactions, start_date, end_date)
    start, end, _ = _date_range(start_date, end_date)
    first_sunday = start + timedelta(days=(6 - start.weekday()) % 7)
    last_saturday = end - timedelta(days=(end.weekday() - 5) % 7)
    if first_sunday > last_saturday:
        raise ValueError("Date range must contain at least one complete Sunday-Saturday week.")

    sales = filter_sales(
        transactions,
        first_sunday.date().isoformat(),
        last_saturday.date().isoformat(),
        branch_id,
        product_id,
    )
    week_starts = pd.date_range(first_sunday, last_saturday, freq="7D")
    if sales.empty:
        weekly_totals = pd.Series(0.0, index=week_starts)
    else:
        dates = sales["datetime"].dt.normalize()
        sales = sales.assign(
            week_start=dates - pd.to_timedelta((dates.dt.weekday + 1) % 7, unit="D")
        )
        weekly_totals = (
            sales.groupby("week_start")["quantity"].sum().reindex(week_starts, fill_value=0)
        )
    return float(weekly_totals.mean())


def summarize_sales(
    transactions: pd.DataFrame,
    start_date: str,
    end_date: str,
    branch_id: str | None = None,
    product_id: str | None = None,
) -> dict[str, str | int | float | None]:
    """Summarize net sales; weekly averages exclude partial Sunday-Saturday weeks."""
    start, end, day_count = _date_range(start_date, end_date)
    selected = filter_sales(transactions, start_date, end_date, branch_id, product_id)
    units = float(selected["quantity"].sum())
    revenue = float((selected["quantity"] * selected["unit_price"]).sum())
    first_sunday = start + timedelta(days=(6 - start.weekday()) % 7)
    weekly_average = (
        calculate_weekly_units_average(transactions, start_date, end_date, branch_id, product_id)
        if first_sunday + timedelta(days=6) <= end
        else None
    )
    return {
        "start_date": start_date,
        "end_date": end_date,
        "total_transactions": int(selected["transaction_id"].nunique()),
        "total_units_sold": units,
        "total_revenue_sar": round(revenue, 2),
        "average_daily_units_sold": units / day_count,
        "average_weekly_units_sold": weekly_average,
        "average_daily_revenue_sar": round(revenue / day_count, 2),
        "branches_count": int(selected["branch"].nunique()),
        "products_count": int(selected["sku"].nunique()),
    }
