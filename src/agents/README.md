# Reference workflow: transfer approval

`inventory_operations.py` is retained for reference and standalone testing. The
active app graph is `START -> create_agent -> END`; it does not execute this
workflow. Registered tools still read SQLite inventory and propose purchases,
but do not execute transfers or save orders.

The inventory operations workflow interrupts before any transfer writes. Run it
with a checkpointer and a stable thread ID, then resume that same thread with
the user's explicit decision:

```python
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from src.agents.inventory_operations import build_inventory_operations_graph

graph = build_inventory_operations_graph(checkpointer=InMemorySaver())
config = {"configurable": {"thread_id": "operation-1"}}
paused = graph.invoke({"forecast_period": 14}, config)
# Display paused["__interrupt__"][0].value["transfers"] to the user.
# Only after receiving their decision:
result = graph.invoke(Command(resume="approved"), config)  # or "rejected"
# If deficits remain, result interrupts again with type="order_approval" and orders.
# Display those proposals and collect a separate explicit approval/rejection:
# result = graph.invoke(Command(resume="approved"), config)
```

The main graph no longer embeds this subgraph. The existing approval UI is retained
for future tool integration.
The example uses process-local checkpoints, so pending reviews do not survive
server restarts. SQLite inventory and executed transfer records do persist.

Approved purchase proposals are saved atomically in SQLite with status `approved`.
Saving orders does not change current, reserved, or incoming inventory. Proposal
quantities are rounded up with `math.ceil` in `build_order_proposal`, before approval.
Forecasts, imbalances, transfers, and remaining deficits retain their decimal values.

Proposal nodes create batch IDs before approval. The write nodes reuse these IDs
on retries; SQLite stores completed batches atomically with their writes and returns
the original records on replay. Reusing an ID with different contents is rejected.
Call `init_db()` on startup to create the additive `completed_batches` table for
existing demo databases. Direct service callers must pass a stable `batch_id` to
receive the same retry protection.

Redistribution caps each donor by projected surplus and current stock minus reserved
stock minus its own forecast demand (floored at zero). Incoming stock reduces
recipient deficits but never increases donor capacity.
