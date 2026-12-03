"""The fake agent client review_pages.py serves Pedro's panel from (PD-25). Its own file because
review_fakes.py is near the repo's 64KB limit.

It answers by the delegated token review_fakes' auth hands out, named by the review_pedro cookie a
page spec sets: "pedro-chat" is a conversation that shows every kind of message the renderer
draws, "pedro-empty" has none, and "pedro-down" is agent unreachable. All figures and tickers are
made up.
"""

from contextlib import asynccontextmanager

_CONVERSATION = "6f1c1d1e-0000-4000-8000-00000000a11e"

_ANSWER = """Your portfolio is up **+9.49%** since your first purchase, about +€778.69 on
€8,209.05 invested. Most of it comes from VWCE.DE:

- VWCE.DE: +€1,043.44, or +19.57%
- AAPL: −€264.75, or −9.20%, partly the dollar's fall against the euro

| Ticker | Weight | Total return |
|---|---|---|
| VWCE.DE | 70.84% | +19.57% |
| AAPL | 29.16% | −9.20% |

See the [Risk page](/risk) for how much it moves, measured since 2025-10-09."""


def _turns():
    from web.agent_client.base import Turn

    return (
        Turn(
            text="How has my portfolio done? And which holding is pulling it down, if any?",
            status="completed",
            outcome="answered",
            reply=_ANSWER,
            incomplete=False,
        ),
        Turn(
            text="What's my volatility?",
            status="failed",
            outcome="aborted",
            reply="Over the last 3 years your volatility is 14.2% a year, which",
            incomplete=True,
        ),
        Turn(
            text="Compare every period since 2010 for each holding in detail.",
            status="completed",
            outcome="budget_exceeded:steps",
            reply="I read your returns for each period. The longest goes back to 2021-11-01.",
            incomplete=False,
        ),
    )


class FakeAgent:
    configured = True

    def _check(self, token: str) -> None:
        from web.agent_client.errors import AgentUnavailable

        if token == "pedro-down":
            raise AgentUnavailable("review: agent down")

    async def list_conversations(self, *, token):
        from web.agent_client.base import Conversation

        self._check(token)
        return [] if token == "pedro-empty" else [Conversation(id=_CONVERSATION)]

    async def get_conversation(self, *, token, conversation_id):
        from web.agent_client.base import ConversationDetail

        self._check(token)
        return ConversationDetail(id=conversation_id, turns=_turns())

    async def create_conversation(self, *, token):
        from web.agent_client.base import Conversation

        self._check(token)
        return Conversation(id=_CONVERSATION)

    @asynccontextmanager
    async def stream_message(self, *, token, conversation_id, text, page_context):
        from web.agent_client.base import RunCompleted, RunStarted, TextDelta

        self._check(token)

        async def events():
            yield RunStarted(1)
            yield TextDelta("Your portfolio is up +9.49%.")
            yield RunCompleted()

        yield events()
