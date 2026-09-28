"""Email delivery tools."""

import json

from langchain_core.tools import ToolException, tool

from src.service import gmail
from src.tools._progress import report_progress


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
    # sends any result when requested
    try:
        report_progress("جارٍ تجهيز البريد وإرساله…")
        result = gmail.send_email(recipient_email, subject, content)
        return json.dumps(result, ensure_ascii=False)
    except gmail.EmailSendError as exc:
        raise ToolException(str(exc)) from exc
