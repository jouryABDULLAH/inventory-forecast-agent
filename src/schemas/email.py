"""Editable approval fields shared by the API and email tool."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.service.gmail import validate_email


class EmailDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recipient_email: str
    subject: str
    content: str

    @model_validator(mode="after")
    def validate_draft(self):
        validate_email(self.recipient_email, self.subject, self.content)
        self.recipient_email = self.recipient_email.strip()
        self.subject = self.subject.strip()
        return self


class EmailAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["send", "discard"]
    draft_id: str = Field(min_length=1)
    version: int = Field(gt=0)
