"""What the conversation service hands back, and the errors it raises."""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from agent.context.types import StoredPreload
from agent.models.types import Message

PERSONA_MAX = 50  # conversations.persona VARCHAR(50)
OUTCOME_MAX = 64  # runs.outcome VARCHAR(64)

# runs.outcome (docs/schema.md): a closed set, plus two open-ended families. `<which>` is a budget
# name and `<type>` an error code or exception class name, never a message, which could carry
# content.
_OUTCOME = re.compile(
    r"answered|consent_required|no_permitted_model|provider_unavailable|aborted|interrupted"
    r"|model_unavailable|provider_consent_required|budget_exceeded:[a-z_]+|error:[A-Za-z0-9_.]+"
)


class RunStatus(StrEnum):
    """How a run finished. `running` is only ever set by the database default."""

    COMPLETED = "completed"
    FAILED = "failed"


def validate_outcome(outcome: str) -> str:
    if len(outcome) > OUTCOME_MAX or not _OUTCOME.fullmatch(outcome):
        raise ValueError("not a documented run outcome (docs/schema.md, runs.outcome)")
    return outcome


# A run that ended as designed is `completed`, whatever the outcome says about how: a consent
# refusal or a tripped budget included (docs/schema.md, runs.status). Anything else is `failed`.
_COMPLETED_OUTCOME = re.compile(
    r"answered|consent_required|no_permitted_model|model_unavailable"
    r"|provider_consent_required|budget_exceeded:.+"
)


def validate_finish(status: "RunStatus", outcome: str) -> None:
    """Check that `outcome` is documented and that `status` is the one it implies."""
    validate_outcome(outcome)
    expected = RunStatus.COMPLETED if _COMPLETED_OUTCOME.fullmatch(outcome) else RunStatus.FAILED
    if RunStatus(status) is not expected:
        raise ValueError(f"outcome {outcome!r} needs run status {expected.value!r}")


@dataclass(frozen=True)
class Conversation:
    id: UUID
    user_id: UUID
    persona: str
    title: str | None
    history_cut_seq: int | None
    created_at: datetime
    updated_at: datetime
    history_reasoning_from_seq: int | None


@dataclass(frozen=True)
class RunStart:
    """What the driver knows about a run when it starts it, after resolving consent and the model.
    Every field is nullable: a run refused for consent has no model, and tracing can be off."""

    consent_change_id: int | None = None
    catalogue_model_id: str | None = None
    adapter: str | None = None
    prompt_hash: str | None = None
    page_context: Mapping[str, Any] | None = None
    trace_id: bytes | None = None
    reply_language: str | None = None


@dataclass(frozen=True)
class StartedRun:
    run_id: int
    user_message_id: int
    seq: int


@dataclass(frozen=True)
class StoredMessage:
    id: int
    seq: int
    message: Message
    run_id: int | None
    incomplete: bool


@dataclass(frozen=True)
class History:
    """A conversation's messages from its cut point on, in `seq` order. `cut_seq` and
    `reasoning_from_seq` are None when the history has never been cut. `page_contexts` holds the
    page context each of these user messages was sent with, by seq, for those sent with one, and
    `preloads` the preloaded results each was shown with, for those whose turn showed some."""

    cut_seq: int | None
    messages: tuple[StoredMessage, ...]
    reasoning_from_seq: int | None = None
    page_contexts: Mapping[int, Mapping[str, Any]] = field(default_factory=dict)
    preloads: Mapping[int, tuple[StoredPreload, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class Turn:
    """A user's message and the run that answered it, for showing a conversation. `reply` is the
    assistant's text across the run's messages, None when it produced none. Tool calls and results
    stay out: they're the run's working, not what the user was told."""

    user_message_id: int
    seq: int
    text: str
    run_id: int | None
    status: str | None
    outcome: str | None
    reply: str | None
    incomplete: bool


class ConversationNotFound(LookupError):
    """No such conversation for this user. Another user's looks the same: RLS hides it."""


class RunAlreadyActive(Exception):
    """The conversation already has a running run (docs/schema.md, one running run per
    conversation)."""


class RunNotRunning(LookupError):
    """No running run with this id for this user: it finished already, or isn't theirs."""
