"""Editable approval fields shared by the API and email tool."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.service.gmail import normalize_addresses, validate_email


class EmailDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recipient_email: str  # One or more comma-separated addresses.
    subject: str
    content: str
    cc_email: str = ""  # Zero or more comma-separated addresses.

    @model_validator(mode="after")
    def validate_draft(self):
        validate_email(self.recipient_email, self.subject, self.content, self.cc_email)
        self.recipient_email = normalize_addresses(self.recipient_email)
        self.cc_email = normalize_addresses(self.cc_email)
        self.subject = self.subject.strip()
        return self


class EmailAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["send", "discard"]
    draft_id: str = Field(min_length=1)
    version: int = Field(gt=0)
