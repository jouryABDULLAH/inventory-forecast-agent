"""Human approval of saved proposals; persistence stays in the service layer."""

import json

from langchain_core.tools import ToolException, tool
from langgraph.types import interrupt

from src.logs import get_logger
from src.service.db import apply_proposal_decision, get_proposal
from src.tools._approval import decided, first_request

logger = get_logger(__name__)


@tool
def execute_proposal(proposal_id: str, only_transfers: bool = False) -> str:
    """Request human approval to execute an existing saved draft by ID.

    The approval card shows saved lines. Approve all, approve transfers only, or reject.
    Transfers reserve donor stock and become incoming at recipients; purchases become
    incoming stock. Nothing is received yet. Never regenerate a proposal for execution.
    Use the proposal ID from this conversation; ask if it is ambiguous or missing.
    """
    try:
        proposal = get_proposal(proposal_id)
        payload = proposal["payload"]
        if proposal["status"] != "draft":
            result = apply_proposal_decision(proposal_id, "approved", approved_payload=payload)
        else:
            if first_request(f"proposal:{proposal_id}"):
                logger.warning("approval waiting | proposal %s v%s",
                               proposal_id, proposal["version"])
            decision = interrupt({
                "kind": "proposal", "proposal_id": proposal_id, "version": proposal["version"],
                "message": f"راجع المقترح المحفوظ {proposal_id} (الإصدار {proposal['version']}) "
                           "واختر الموافقة على الكل، أو التحويلات فقط، أو الرفض.",
                "transfers": payload["transfers"], "orders": payload["purchase_orders"],
                "only_transfers": only_transfers,
            })
            decided(f"proposal:{proposal_id}")
            logger.info("approval %s | proposal %s", decision, proposal_id)
            # Resume decisions control this execution; they never supply replacement lines or IDs.
            if decision == "approved" and only_transfers:
                decision = "transfers_only"
            result = apply_proposal_decision(proposal_id, decision, approved_payload=payload)
        return json.dumps(result, ensure_ascii=False)
    except ValueError as exc:
        raise ToolException(str(exc)) from exc
