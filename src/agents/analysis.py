"""Analysis agent set up"""

"""Create the agent subgraph with LangChain's built-in model/tool loop."""


from langchain.agents import create_agent
from langchain_core.language_models import BaseChatModel
from langgraph.graph.state import CompiledStateGraph

from langchain.agents.structured_output import ToolStrategy
from src.schemas.specialist import SpecialistReport

from src.middlewares.tool_errors import ToolErrorMiddleware
from src.state import AgentState
from src.tools.execution import execute_proposal
from src.tools.overview import get_data_overview
from src.tools.purchasing import propose_purchase_request
from src.tools.sales import calculate_daily_units_average, calculate_weekly_units_average, find_slow_moving_items, get_sales_breakdown, get_sales_summary, query_sales
from src.tools.inventory import query_inventory, calculate_stock_coverage
from src.tools.forecasting import forecast_demand
from src.tools.stock_balance import find_stock_imbalances

from src.prompts.analysis_prompt import ANALYSIS_PROMPT

ANALYSIS_TOOLS = (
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
    propose_purchase_request, 
    execute_proposal,
)

def analysis_agent(model: BaseChatModel) -> CompiledStateGraph:
    """Return a runnable create_agent that owns tool binding, execution, and routing."""
    return create_agent(
        model=model,
        tools=list(ANALYSIS_TOOLS),
        system_prompt=ANALYSIS_PROMPT,
        state_schema=AgentState,
        response_format=ToolStrategy(SpecialistReport),
        name="analysis",
        middleware=[ToolErrorMiddleware()],
    )
