import base64
import json
from email import policy
from email.parser import BytesParser
from unittest.mock import MagicMock

import pytest
from googleapiclient.errors import HttpError
from langchain_core.tools import ToolException

from src.service import gmail
from src.tools.email import send_email


@pytest.fixture
def client(monkeypatch):
    # These service/MIME tests approve the draft; real pause/resume is tested separately.
    monkeypatch.setattr("src.tools.email.interrupt", lambda payload: {
        "decision": "approved", "email": payload["email"]})
    client = MagicMock()
    client.users.return_value.messages.return_value.send.return_value.execute.return_value = {
        "id": "message-123"
    }
    monkeypatch.setattr(gmail, "_create_client", lambda: client)
    return client


def test_mime_unicode_and_send_once(client):
    result = json.loads(
        send_email.invoke(
            {
                "recipient_email": "user@example.com",
                "subject": "ملخص المبيعات",
                "content": "المبيعات: 100 ريال\nSales summary",
            }
        )
    )
    request = client.users.return_value.messages.return_value.send
    request.assert_called_once()
    assert request.call_args.kwargs["userId"] == "me"
    raw = request.call_args.kwargs["body"]["raw"]
    message = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(raw))
    assert str(message["To"]) == "user@example.com"
    assert str(message["Subject"]) == "ملخص المبيعات"
    assert (
        message.get_body(preferencelist=("plain",)).get_content().strip()
        == "المبيعات: 100 ريال\nSales summary"
    )
    request.return_value.execute.assert_called_once_with(num_retries=0)
    client.close.assert_called_once()
    assert result == {
        "status": "sent",
        "recipient_email": "user@example.com",
        "message_id": "message-123",
        "subject": "ملخص المبيعات",
    }


@pytest.mark.parametrize(
    "recipient, subject, content",
    [
        ("invalid", "Subject", "Body"),
        # Requirement change: several comma-separated recipients are now allowed,
        # but every one of them must be valid.
        ("a@example.com, invalid", "Subject", "Body"),
        (", ".join(f"user{i}@example.com" for i in range(11)), "Subject", "Body"),
        ("a@example.com\r\nBcc: b@example.com", "Subject", "Body"),
        ("a@example.com", "Subject\nBcc: b@example.com", "Body"),
        ("a@example.com", " ", "Body"),
        ("a@example.com", "Subject", " "),
    ],
)
def test_invalid_input_never_calls_gmail(client, recipient, subject, content):
    with pytest.raises(ToolException):
        json.loads(
            send_email.invoke(
                {"recipient_email": recipient, "subject": subject, "content": content}
            )
        )
    client.users.assert_not_called()


@pytest.mark.parametrize(
    "failure, match",
    [
        (HttpError(MagicMock(status=403, reason="Forbidden"), b"{}"), "HTTP 403"),
        (HttpError(MagicMock(status=503, reason="Unavailable"), b"{}"), "uncertain"),
        (TimeoutError(), "uncertain"),
    ],
)
def test_send_errors_do_not_retry(client, failure, match):
    execute = client.users.return_value.messages.return_value.send.return_value.execute
    execute.side_effect = failure
    with pytest.raises(ToolException, match=match):
        json.loads(
            send_email.invoke(
                {"recipient_email": "user@example.com", "subject": "Summary", "content": "Results"}
            )
        )
    execute.assert_called_once_with(num_retries=0)
    client.close.assert_called_once()


def test_missing_message_id_is_not_success(client):
    client.users.return_value.messages.return_value.send.return_value.execute.return_value = {}
    with pytest.raises(gmail.EmailSendError, match="no message ID"):
        gmail.send_email("user@example.com", "Summary", "Results")


def test_markdown_html_and_plain_alternatives(client):
    content = (
        "# Summary\n\n**Sales**\n\n- Item\n\n| SKU | Units |\n| --- | --- |\n"
        "| 01 | 5 |\n\n<script>alert(1)</script>"
    )
    gmail.send_email("user@example.com", "Summary", content)
    request = client.users.return_value.messages.return_value.send
    raw = request.call_args.kwargs["body"]["raw"]
    message = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(raw))
    assert message.get_content_type() == "multipart/alternative"
    assert message.get_body(preferencelist=("plain",)).get_content().strip() == content
    html = message.get_body(preferencelist=("html",)).get_content()
    for markup in ("<h1>Summary</h1>", "<strong>Sales</strong>", "<li>Item</li>", "<table>"):
        assert markup in html
    assert "<script>" not in html
    assert "&lt;script&gt;" in html


def test_several_recipients_and_cc_go_in_one_message(client):
    result = json.loads(send_email.invoke({
        "recipient_email": "a@example.com; b@example.com", "cc_email": "c@example.com",
        "subject": "Sales", "content": "Body"}))
    request = client.users.return_value.messages.return_value.send
    request.assert_called_once()
    raw = request.call_args.kwargs["body"]["raw"]
    message = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(raw))
    assert str(message["To"]) == "a@example.com, b@example.com"
    assert str(message["Cc"]) == "c@example.com"
    assert result["recipient_email"] == "a@example.com, b@example.com"
    assert result["cc_email"] == "c@example.com"


def test_invalid_cc_never_calls_gmail(client):
    with pytest.raises(ToolException, match="not a valid email address"):
        send_email.invoke({"recipient_email": "a@example.com", "cc_email": "nope",
                           "subject": "Sales", "content": "Body"})
    client.users.assert_not_called()


def test_no_cc_header_without_cc(client):
    send_email.invoke({"recipient_email": "a@example.com", "subject": "Sales", "content": "Body"})
    raw = client.users.return_value.messages.return_value.send.call_args.kwargs["body"]["raw"]
    message = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(raw))
    assert message["Cc"] is None
