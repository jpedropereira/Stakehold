"""A consent choice, as `consent_changes` stores it (docs/schema.md)."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

OPENAI_CONSENT_TEXT_VERSION = "consent-v2"

TEXT_VERSION_MAX = 50  # consent_changes.text_version VARCHAR(50)


class Policy(StrEnum):
    """docs/architecture.md, "Consent and model routing". A user who never chose has `OFF`."""

    OFF = "off"
    LOCAL_ONLY = "local_only"
    CLOUD_ALLOWED = "cloud_allowed"


@dataclass(frozen=True)
class ConsentChange:
    id: int
    user_id: UUID
    policy: Policy
    text_version: str
    set_at: datetime
