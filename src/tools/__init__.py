"""Tool registry for the inventory agent."""

from langchain_core.tools import BaseTool

from src.tools.email import draft_email, send_saved_email
from src.tools.execution import execute_proposal
from src.tools.forecasting import forecast_demand
from src.tools.inventory import calculate_stock_coverage, query_inventory
from src.tools.overview import get_data_overview
from src.tools.purchasing import get_proposal_details, propose_purchase_request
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
        get_data_overview, # analysis
        get_sales_summary, # analysis
        get_sales_breakdown, # analysis
        query_sales,  # analysis - fetch data
        calculate_daily_units_average, # analysis
        calculate_weekly_units_average, # analysis 
        query_inventory, # analysis - fetch data
        calculate_stock_coverage, # analysis
        forecast_demand, # analysis
        find_slow_moving_items, # analysis
        find_stock_imbalances, # analysis
        # recommend_redistribution, # propose - workflow
        propose_purchase_request, # propose -  workflow
        get_proposal_details,
        execute_proposal,
        draft_email,
        send_saved_email, # execute saved draft after approval
    ]
