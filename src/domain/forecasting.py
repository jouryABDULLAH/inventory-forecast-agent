"""Baseline demand estimates from historical net units sold."""

from typing import Literal

import pandas as pd

from src.domain.products import product_names_by_sku
from src.domain.sales import (
    _date_range,
    filter_sales,
    historical_daily_units_average,
    resolve_dates,
)


def coverage_days(
    period: int, unit: Literal["days", "weeks", "months"], month: str | None = None
) -> int:
    """Convert fixed periods; named months use a non-leap year, even for multiples."""
    if type(period) is not int or period <= 0:
        raise ValueError("target_coverage_period must be a positive integer.")
    if unit not in ("days", "weeks", "months"):
        raise ValueError("period_unit must be days, weeks, or months.")

    if month is not None and unit != "months":
        raise ValueError("month is only valid when period_unit is months.")
    days = {"days": 1, "weeks": 7, "months": 30}[unit]
    
    if month is not None:
        names = (
            "january", "february", "march", "april", "may", "june",
            "july", "august", "september", "october", "november", "december",
        )
        arabic = (
            "يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو",
            "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر",
        )
        lengths = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)

        mapping = {
            alias: length
            for name, length in zip(names, lengths, strict=True)
            for alias in (name, name[:3])
        }
        for name, length in zip(arabic, lengths, strict=True):
            mapping[name] = length


        # "شهر أكتوبر" -> "أكتوبر"; "October" -> "october"
        key = month.strip().lower().removeprefix("شهر").strip()
        if key not in mapping:
            raise ValueError(
                "month must be a month name in English or Arabic, e.g. October, Oct, أكتوبر."
            )
        days = mapping[key]

    return period * days


def expected_demand_for_pairs(
    transactions: pd.DataFrame,
    pairs: pd.DataFrame,
    horizon_days: int,
    start_date: str | None = None,
    end_date: str | None = None,
) -> pd.DataFrame:
    """Calculate daily demand and history presence for explicit branch/SKU pairs."""
    if type(horizon_days) is not int or horizon_days <= 0:
        raise ValueError("horizon_days must be a positive integer.")
    if pairs.duplicated(["branch", "sku"]).any():
        raise ValueError("Demand pairs must have unique (branch, sku) values.")
    columns = [
        "branch",
        "sku",
        "product_name",
        "average_daily_units_sold",
        "expected_demand_units",
        "has_sales_history",
    ]
    if pairs.empty:
        return pd.DataFrame(columns=columns)
    start_date, end_date = resolve_dates(transactions, start_date, end_date)
    selected = filter_sales(transactions, start_date, end_date)
    recorded = set(zip(selected["branch"], selected["sku"], strict=True))
    product_names = product_names_by_sku(transactions)
    rows = []
    for branch, sku in pairs[["branch", "sku"]].itertuples(index=False, name=None):
        average = historical_daily_units_average(transactions, branch, sku, start_date, end_date)
        rows.append(
            {
                "branch": branch,
                "sku": sku,
                "product_name": product_names.get(sku),
                "average_daily_units_sold": average,
                "expected_demand_units": average * horizon_days,
                "has_sales_history": (branch, sku) in recorded,
            }
        )
    result = pd.DataFrame(rows, columns=columns)
    # Preserve Python None for JSON null rather than pandas string-column NaN.
    result["product_name"] = pd.Series([row["product_name"] for row in rows], dtype=object)
    return result


def forecast_demand(
    transactions: pd.DataFrame,
    target_coverage_period: int,
    branch_id: str | None = None,
    product_id: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    period_unit: Literal["days", "weeks", "months"] = "days",
    month: str | None = None,
) -> list[dict[str, str | int | float | None]]:
    """
    Forecast recorded branch/SKU pairs using one shared historical denominator.
    """
    days = coverage_days(target_coverage_period, period_unit, month)

    for value in (start_date, end_date):
        if value is not None:
            _date_range(value, value)

    if start_date is not None and end_date is not None:
        _date_range(start_date, end_date)

    if transactions.empty:
        return []

    start_date, end_date = resolve_dates(transactions, start_date, end_date)

    pairs = transactions[["branch", "sku"]].drop_duplicates()

    if branch_id is not None:
        pairs = pairs.loc[pairs["branch"].eq(branch_id)]

    if product_id is not None:
        pairs = pairs.loc[pairs["sku"].eq(product_id)]

    pairs = pairs.sort_values(["branch", "sku"])

    demand = expected_demand_for_pairs(transactions, pairs, days, start_date, end_date)

    return [
        {
            "branch": row.branch,
            "sku": row.sku,
            "product_name": row.product_name,
            "average_daily_units_sold": row.average_daily_units_sold,
            "target_coverage_period": target_coverage_period,
            "period_unit": period_unit,
            "month": month,
            "forecast_horizon_days": days,
            "expected_demand_units": row.expected_demand_units,
        }
        for row in demand.itertuples(index=False)
    ]  # type: ignore
