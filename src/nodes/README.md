# Transfer approval

The inventory operations workflow interrupts before any transfer writes. Run it
with a checkpointer and a stable thread ID, then resume that same thread with
the user's explicit decision:

```python
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from src.nodes.inventory_operations import build_inventory_operations_graph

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

When embedded in the main graph, supply the checkpointer to `build_graph`;
the operations subgraph inherits it. Resume the parent graph on the same thread.
The current web chat does not yet provide the approval/resume UI.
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

Redistribution caps each donor by both projected surplus and currently available
stock (current minus reserved). Incoming stock contributes to projected coverage,
but not to immediately executable transfer quantities.
