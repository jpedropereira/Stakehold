"""The chat API's request and response bodies (docs/architecture.md, "The HTTP API").

Requests are strict (`extra="forbid"`): identity comes from the delegated token only, so a body
naming a user is refused rather than ignored.
"""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from agent.consent.domain import TEXT_VERSION_MAX, Policy
from agent.preferences.language import ReplyLanguage
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

# The composer's maxlength in web matches this (services/web/docs/chat-ui.md).
MESSAGE_MAX = 4000

# web's pages Pedro knows about. Any other route is passed through as "unknown", never refused, and
# loses its parameters, which only mean something for a known page. A new web page that Pedro
# should recognise is added here.
KNOWN_ROUTES = frozenset(
    {
        "/",
        "/portfolio",
        "/accounts",
        "/accounts/holdings",
        "/transactions",
        "/risk",
        "/risk/ex-ante",
        "/risk/what-if",
        "/risk/concentration",
        "/labs",
        "/glossary",
        "/tickers",
    }
)
UNKNOWN_ROUTE = "unknown"

_ParamKey = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,39}$")]
# No NaN or infinity: Python's JSON parser accepts them, Postgres jsonb (runs.page_context) doesn't.
_ParamValue = (
    Annotated[str, StringConstraints(max_length=100)]
    | int
    | Annotated[float, Field(allow_inf_nan=False)]
    | bool
)
# Every symbol data-store can track (its ticker_onboarding.py): `^GSPC` and `EURUSD=X` too, since
# Labs backtests them and web sends what Labs backtests.
_Ticker = Annotated[str, StringConstraints(pattern=r"^[A-Z0-9.\-=^]{1,20}$")]
_Weight = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PageContext(_Strict):
    """The page the user is on, descriptive only: it carries no figures, so a tampered one can't
    smuggle any in (docs/architecture.md, "Context assembly")."""

    route: Annotated[str, StringConstraints(max_length=512)]
    params: Annotated[dict[_ParamKey, _ParamValue], Field(max_length=20)] = {}
    account: Annotated[str, StringConstraints(max_length=100)] | None = None
    # The mix Labs backtests, ticker to weight (docs/tools-and-loop.md). None on Labs' default
    # view (the holdings); empty when Labs shows no backtest for an edited mix.
    mix: Annotated[dict[_Ticker, _Weight], Field(max_length=50)] | None = None

    def as_context(self) -> dict[str, Any]:
        """What the run sees and stores: an unknown route alone, a known one with the rest."""
        if self.route not in KNOWN_ROUTES:
            return {"route": UNKNOWN_ROUTE}
        context: dict[str, Any] = {"route": self.route}
        if self.params:
            context["params"] = dict(self.params)
        if self.account is not None:
            context["account"] = self.account
        if self.mix is not None:
            context["mix"] = dict(self.mix)
        return context


class PostMessage(_Strict):
    text: Annotated[str, StringConstraints(min_length=1, max_length=MESSAGE_MAX)]
    page_context: PageContext | None = None

    @field_validator("text")
    @classmethod
    def _not_blank(cls, text: str) -> str:
        if not text.strip():
            raise ValueError("a message can't be blank")
        return text


class CreateConversation(_Strict):
    persona: Literal["pedro"] = "pedro"


class ConversationOut(BaseModel):
    id: UUID
    persona: str
    title: str | None
    created_at: datetime
    updated_at: datetime


class TurnOut(BaseModel):
    """One user message and what answered it. `reply` is the assistant's text, None when the run
    produced none (a refusal, a failure before any text, or a run still going). `incomplete`
    means the reply was cut off."""

    user_message_id: int
    text: str
    run_id: int | None
    status: Literal["running", "completed", "failed"] | None
    outcome: str | None
    reply: str | None
    incomplete: bool


class ConversationDetail(ConversationOut):
    turns: list[TurnOut]


class SetConsent(_Strict):
    """A consent choice. `text_version` is the version of the consent text web showed the user,
    kept with the choice (docs/schema.md, `consent_changes`)."""

    policy: Policy
    text_version: Annotated[str, StringConstraints(min_length=1, max_length=TEXT_VERSION_MAX)]


class ConsentOut(BaseModel):
    """The choice in force. A user who never chose reads as `off`, with no version or time."""

    policy: Policy
    text_version: str | None
    set_at: datetime | None


class SetModelPreference(_Strict):
    model_id: Annotated[str, StringConstraints(min_length=1, max_length=100)] | None


class ModelOptionOut(BaseModel):
    id: str
    input_usd_per_million: Decimal
    output_usd_per_million: Decimal


class ModelPreferenceOut(BaseModel):
    preferred_model_id: str | None
    default_model_id: str
    options: list[ModelOptionOut]


class ReplyLanguageSetting(_Strict):
    reply_language: ReplyLanguage
