"""Email delivery tools."""

import json

from langchain_core.tools import ToolException, tool
from langgraph.types import interrupt
from pydantic import ValidationError

from src.logs import get_logger, short_id
from src.schemas.email import EmailDraft
from src.service import gmail
from src.tools._approval import decided, first_request
from src.tools._progress import report_progress

logger = get_logger(__name__)


@tool(return_direct=True)
def send_email(recipient_email: str, subject: str, content: str) -> str:
    """Email a result to the specified recipients when requested by the user.

    Supply one user-provided recipient, a subject, and a Markdown conversation
    analysis summary. Use only established findings, dates, filters and limitations.
    Markdown is rendered as HTML in the email, with a plain-text fallback.
    Never invent figures. Send only on explicit user request. If the outcome is
    uncertain, do not resend automatically; ask the user to check Sent mail first.
    Returns the send status, recipient, and message ID as a JSON-encoded object.
    """
    if first_request(f"email:{recipient_email}:{subject}"):
        logger.warning("approval waiting | email → %s", short_id(recipient_email))
    # The interrupt must propagate to LangGraph; only sending errors are caught below.
    response = interrupt({
        "kind": "email",
        "message": "راجع البريد وعدّل المستلم أو العنوان أو المحتوى قبل الموافقة على الإرسال.",
        "email": {"recipient_email": recipient_email, "subject": subject, "content": content},
    })
    decision = response.get("decision") if isinstance(response, dict) else response
    decided(f"email:{recipient_email}:{subject}")
    logger.info("approval %s | email → %s", decision, short_id(recipient_email))
    if isinstance(response, dict) and response.get("decision") == "rejected":
        return json.dumps({"status": "rejected", "message": "Email rejected by user; nothing sent."})
    if not isinstance(response, dict) or response.get("decision") != "approved":
        raise ToolException("Email was not approved; nothing sent.")
    try:
        draft = EmailDraft.model_validate(response.get("email"))
        report_progress("جارٍ تجهيز البريد وإرساله…")
        result = gmail.send_email(**draft.model_dump())
        result["subject"] = draft.subject
        return json.dumps(result, ensure_ascii=False)
    except (gmail.EmailSendError, ValidationError) as exc:
        raise ToolException(str(exc)) from exc
