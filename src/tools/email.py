"""Email delivery tools."""

import json
from uuid import uuid4

from langchain_core.runnables import RunnableConfig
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
def draft_email(
    recipient_email: str,
    subject: str,
    content: str,
    config: RunnableConfig,
    draft_id: str | None = None,
    cc_email: str = "",
) -> str:
    """Save an email preview without sending. Pass the active draft_id when revising.

    recipient_email: one or more comma-separated To addresses. cc_email: comma-separated
    Cc addresses, or empty. Use only addresses the user wrote.
    Supply the full revised subject and Markdown body, preserving established facts.
    A new draft cannot overwrite an active draft; ask the user to discard it first.
    """
    current = config.get("configurable", {}).get("pending_email")
    if current and current.get("status") == "draft":
        if draft_id != current["id"]:
            raise ToolException(
                "An email draft is already open. Revise it by ID or ask the user to discard it."
            )
    elif draft_id:
        raise ToolException("That draft is no longer active. Nothing was changed.")
    try:
        fields = EmailDraft(recipient_email=recipient_email, subject=subject, content=content,
                            cc_email=cc_email)
    except ValueError as exc:
        raise ToolException(str(exc)) from exc
    return json.dumps(
        {
            "status": "draft",
            "draft": {
                "id": current["id"] if draft_id else f"E-{uuid4().hex[:10]}",
                "version": current["version"] + 1 if draft_id else 1,
                "status": "draft",
                **fields.model_dump(exclude_defaults=True),  # No cc_email key when there is no Cc.
            },
        },
        ensure_ascii=False,
    )


@tool("send_email", return_direct=True)
def send_saved_email(draft_id: str, version: int, config: RunnableConfig) -> str:
    """Request approval to send the current saved email, unchanged.

    Only for an explicit request to send an existing draft. Use its exact ID/version.
    For a new email or requested edits use draft_email instead.
    """
    draft = config.get("configurable", {}).get("pending_email")
    if (
        not draft
        or draft.get("status") != "draft"
        or (draft["id"], draft["version"]) != (draft_id, version)
    ):
        raise ToolException("No matching active email draft. Nothing was sent.")
    fields = {key: draft[key] for key in ("recipient_email", "subject", "content")}
    if draft.get("cc_email"):
        fields["cc_email"] = draft["cc_email"]
    return send_email.func(
        **fields,
        config={
            **config,
            "configurable": {
                **config.get("configurable", {}),
                "saved_email": draft,
            },
        },
    )


@tool(return_direct=True)
def send_email(
    recipient_email: str, subject: str, content: str, config: RunnableConfig, cc_email: str = ""
) -> str:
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
    saved = config.get("configurable", {}).get("saved_email")
    # The approval message follows the conversation's language (Arabic by default).
    english = config.get("configurable", {}).get("response_language") == "English"
    if saved:
        message = (
            "Review the saved email draft before approving the send. "
            "To change it, reject it and ask for the change in the chat."
            if english
            else "راجع مسودة البريد المحفوظة قبل الموافقة على الإرسال. "
            "للتعديل، ارفض ثم اطلب التغيير في المحادثة."
        )
    else:
        message = (
            "Review the email and edit the recipient, subject or content before approving the send."
            if english
            else "راجع البريد وعدّل المستلم أو العنوان أو المحتوى قبل الموافقة على الإرسال."
        )
    response = interrupt(
        {
            "kind": "email",
            "message": message,
            "email": {"recipient_email": recipient_email, "subject": subject, "content": content,
                      **({"cc_email": cc_email} if cc_email else {})},
            **(
                {"draft_id": saved["id"], "version": saved["version"], "read_only": True}
                if saved
                else {}
            ),
        }
    )
    decision = response.get("decision") if isinstance(response, dict) else response
    decided(f"email:{recipient_email}:{subject}")
    logger.info("approval %s | email → %s", decision, short_id(recipient_email))
    if isinstance(response, dict) and response.get("decision") == "rejected":
        return json.dumps(
            {"status": "rejected", "message": "Email rejected by user; nothing sent."}
        )
    if not isinstance(response, dict) or response.get("decision") != "approved":
        raise ToolException("Email was not approved; nothing sent.")
    try:
        fields = {"recipient_email": recipient_email, "subject": subject, "content": content,
                  **({"cc_email": cc_email} if cc_email else {})}
        if saved and (response.get("draft_id"), response.get("version")) != (
            saved["id"],
            saved["version"],
        ):
            raise ToolException("This approval does not match the saved draft version.")
        if saved and response.get("email", fields) != fields:
            raise ToolException("Revise the saved draft in chat before requesting approval.")
        draft = EmailDraft.model_validate(fields if saved else response.get("email"))
        report_progress("جارٍ تجهيز البريد وإرساله…")
        result = gmail.send_email(**draft.model_dump(exclude_defaults=True))
        result["subject"] = draft.subject
        return json.dumps(result, ensure_ascii=False)
    except (gmail.EmailSendError, ValidationError) as exc:
        raise ToolException(str(exc)) from exc
