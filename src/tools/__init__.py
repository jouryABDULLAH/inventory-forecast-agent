"""Tool registry for the inventory agent."""

from langchain_core.tools import BaseTool

from src.tools.email import send_email
from src.tools.forecasting import forecast_demand
from src.tools.inventory import calculate_stock_coverage, query_inventory
from src.tools.overview import get_data_overview
from src.tools.purchasing import propose_purchase_request
from src.tools.sales import (
    calculate_daily_units_average,
    calculate_weekly_units_average,
    find_slow_moving_items,
    get_sales_breakdown,
    get_sales_summary,
    query_sales,
)
from src.tools.stock_balance import find_stock_imbalances, recommend_redistribution


def get_tools() -> list[BaseTool]:
    """Return the agent's business tools."""
    return [
        get_data_overview,
        get_sales_summary,
        get_sales_breakdown,
        query_sales,
        calculate_daily_units_average,
        calculate_weekly_units_average,
        query_inventory,
        calculate_stock_coverage,
        forecast_demand,
        find_slow_moving_items,
        find_stock_imbalances,
        recommend_redistribution,
        propose_purchase_request,
        send_email,
    ]
