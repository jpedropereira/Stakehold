"""The chat turn driver: from a user's message to a recorded run (docs/architecture.md, "Chat UX
contract with web", "Consent and model routing", "Failure isolation and limits").

A turn has two phases, so every refusal that can happen before the stream starts is an ordinary
HTTP status:

1. `prepare` finds the conversation, resolves consent and the model, and saves the user's message
   with a `running` run (`ConversationService.start_run`). A missing conversation, or a run
   already going, is refused here and nothing is kept.
2. `PreparedTurn.stream` yields the SSE frames. Consent refused: one `consent_required` or
   `no_permitted_model` event. Otherwise: the runner's events. Whatever happens, its `finally`
   saves what the run produced and closes the run, shielded from cancellation, so a client that
   goes away leaves an `aborted` run, never a missing turn.

The delegated token goes into the `ToolContext` and nowhere else: not into a log, a span, the
database or the model's context. Content is never logged.
"""

import logging
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import anyio
from agent.api.deps import Caller
from agent.api.routing import select_model
from agent.api.sse import encode
from agent.consent.domain import Policy
from agent.consent.service import ConsentService
from agent.context.history import RecentTurnsPolicy
from agent.context.labelled import LabelledContextAssembler
from agent.context.types import Step, TurnInput
from agent.conversations.domain import RunStart, RunStatus
from agent.conversations.service import ConversationService
from agent.conversations.transcript import step_messages
from agent.models.catalogue import Catalogue, CatalogueEntry
from agent.models.port import ChatModel
from agent.models.types import Message, Role, TextBlock
from agent.observability.usage import UsageRecorder
from agent.personas.spec import AgentSpec
from agent.runtime import events as ev
from agent.runtime.runner import AgentRunner, raised_at
from agent.tools.base import ToolContext
from agent.tools.registry import ToolRegistry
from pydantic import SecretStr

logger = logging.getLogger(__name__)

# What replayed history may take, in tokens, capped at a quarter of the model's context window. The
# rest of a request (system prompt, preloaded holdings, this turn's steps) has to fit beside it,
# and every step of the turn sends the history again, against the turn's input-token budget.
HISTORY_BUDGET_TOKENS = 20_000


class UnknownPersona(LookupError):
    """The conversation is pinned to a persona this deployment doesn't have."""


@dataclass(frozen=True)
class Chat:
    """What the driver runs a turn with, built once by `create_app`."""

    conversations: ConversationService
    consent: ConsentService
    catalogue: Catalogue
    personas: Mapping[str, AgentSpec]
    registry: ToolRegistry
    model_factory: Callable[[CatalogueEntry], ChatModel]
    recorder: UsageRecorder


async def prepare(
    chat: Chat,
    caller: Caller,
    conversation_id: UUID,
    *,
    text: str,
    page_context: Mapping[str, Any] | None,
) -> "PreparedTurn":
    """Resolve consent and the model, then save the user's message and a running run.

    Raises `ConversationNotFound`, `RunAlreadyActive` and `UnknownPersona`; in each case nothing
    is saved.
    """
    user_id = caller.user_id
    conversation = await chat.conversations.get_conversation(user_id, conversation_id)
    spec = chat.personas.get(conversation.persona)
    if spec is None:
        raise UnknownPersona(conversation.persona)

    consent = await chat.consent.current(user_id)
    policy = Policy.OFF if consent is None else consent.policy
    entry = select_model(spec.model_policy.models, chat.catalogue, policy)
    refusal: ev.AgentEvent | None = None
    if entry is None:
        refusal = (
            ev.ConsentRequired()
            if policy is Policy.OFF
            else ev.NoPermittedModel(policy=policy.value)
        )

    started = await chat.conversations.start_run(
        user_id,
        conversation_id,
        user_message=text,
        run=RunStart(
            consent_change_id=None if consent is None else consent.id,
            catalogue_model_id=None if entry is None else entry.id,
            adapter=None if entry is None else entry.adapter,
            # NULL when the run ends before a prompt is assembled (docs/schema.md).
            prompt_hash=None if entry is None else spec.prompt_hash,
            page_context=page_context,
        ),
    )
    turn = PreparedTurn(
        chat=chat,
        user_id=user_id,
        run_id=started.run_id,
        conversation_id=conversation_id,
        spec=spec,
        entry=entry,
        refusal=refusal,
        ctx=ToolContext(user_id=user_id, token=SecretStr(caller.token), page_context=page_context),
        text=text,
    )
    if refusal is None:
        try:
            # Loaded after start_run, so a turn that finished just before this one is included;
            # the message just saved is this turn's, so it's left out.
            history = await chat.conversations.load_history(user_id, conversation_id)
        except BaseException as exc:
            with anyio.CancelScope(shield=True):
                await turn.close(RunStatus.FAILED, f"error:{type(exc).__name__}")
            raise
        turn.history = tuple(m.message for m in history.messages if m.seq < started.seq)
    return turn


@dataclass
class PreparedTurn:
    chat: Chat
    user_id: UUID
    run_id: int
    conversation_id: UUID
    spec: AgentSpec
    entry: CatalogueEntry | None
    refusal: ev.AgentEvent | None
    ctx: ToolContext = field(repr=False)
    text: str = field(repr=False)
    history: tuple[Message, ...] = field(default=(), repr=False)
    closed: bool = False

    async def stream(self) -> AsyncIterator[bytes]:
        if self.refusal is not None:
            try:
                yield encode(self.refusal)
            finally:
                with anyio.CancelScope(shield=True):
                    await self.close(RunStatus.COMPLETED, self.refusal.type)
            return

        messages: list[Message] = []
        pending: list[str] = []  # text streamed since the last finished step

        def on_step(step: Step) -> None:
            messages.extend(m for m in step_messages(step) if m.content)
            pending.clear()

        terminal: ev.AgentEvent | None = None
        started = False
        error: str | None = None
        # Set when the response closes this generator at a `yield` (the client went away). The
        # runner's cleanup can then raise, and `except Exception` below catches it: it must not
        # yield then, since a generator that yields while closing is left suspended and its
        # `finally`, which saves the run, never runs.
        closing = False
        try:
            async with aclosing(self._runner().run(self._turn(), self.ctx, on_step=on_step)) as run:
                async for event in run:
                    if isinstance(event, ev.RunStarted):
                        started = True
                    elif isinstance(event, ev.TextDelta):
                        pending.append(event.text)
                    elif isinstance(event, ev.TERMINAL_EVENTS):
                        terminal = event
                    try:
                        yield encode(event)
                    except GeneratorExit:
                        closing = True
                        raise
        except Exception as exc:
            # The runner turns failures into RunFailed itself, so this is a bug in the driver's
            # path or the runner's own bookkeeping. Type and frame only: the message may carry
            # content.
            error = f"error:{type(exc).__name__}"
            logger.error("turn_failed run=%s error=%s at=%s", self.run_id, error, raised_at(exc))
            if terminal is None and not closing:
                if not started:
                    # Failed before the runner said so, e.g. building the model: every run
                    # still starts with run_started, so web's handling has one shape.
                    yield encode(
                        ev.RunStarted(
                            run_id=self.run_id,
                            conversation_id=self.conversation_id,
                            persona=self.spec.name,
                            model=self.entry.id,
                        )
                    )
                terminal = ev.RunFailed(reason=error)
                yield encode(terminal)
        finally:
            with anyio.CancelScope(shield=True):
                await self._finish(terminal, error, messages, "".join(pending))

    def _runner(self) -> AgentRunner:
        model = self.chat.model_factory(self.entry)
        budget = min(HISTORY_BUDGET_TOKENS, model.capabilities.context_window // 4)
        return AgentRunner(
            model=model,
            model_ref=self.entry.model_ref,
            registry=self.chat.registry,
            spec=self.spec,
            assembler=LabelledContextAssembler(RecentTurnsPolicy(), history_budget_tokens=budget),
            recorder=self.chat.recorder,
        )

    def _turn(self) -> TurnInput:
        return TurnInput(
            run_id=self.run_id,
            conversation_id=self.conversation_id,
            user_message=self.text,
            history=self.history,
            page_context=self.ctx.page_context,
        )

    async def _finish(
        self,
        terminal: ev.AgentEvent | None,
        error: str | None,
        messages: list[Message],
        partial: str,
    ) -> None:
        incomplete = False
        if partial:
            # Text the run streamed but never finished: kept, and marked cut off.
            messages.append(Message(Role.ASSISTANT, (TextBlock(partial),)))
            incomplete = True
        if isinstance(terminal, ev.RunCompleted):
            status, outcome = RunStatus.COMPLETED, "answered"
            incomplete = incomplete or terminal.incomplete
        elif isinstance(terminal, ev.BudgetExceeded):
            status, outcome = RunStatus.COMPLETED, f"budget_exceeded:{terminal.budget.value}"
        elif isinstance(terminal, ev.RunFailed):
            status, outcome = RunStatus.FAILED, error or terminal.reason
        else:
            status, outcome = RunStatus.FAILED, "aborted"
            incomplete = bool(partial)
        await self.close(status, outcome, messages=messages, incomplete=incomplete)

    async def abandon(self) -> None:
        """Close the run as `aborted` unless the stream already closed it. The response calls this
        after streaming, so a client that went away before the stream started still leaves a
        closed run, not one `running` that would refuse every later message (409)."""
        await self.close(RunStatus.FAILED, "aborted")

    async def close(
        self,
        status: RunStatus,
        outcome: str,
        *,
        messages: list[Message] | None = None,
        incomplete: bool = False,
    ) -> None:
        """Save what the run produced and close it. A failure here is logged, never raised: the
        response is already streaming. The run stays `running` and the turn stays open, so
        `abandon` tries again, closing it as `aborted` with nothing to store; only if that fails
        too is it left for the startup sweep."""
        if self.closed:
            return
        try:
            await self.chat.conversations.finish_run(
                self.user_id,
                self.run_id,
                messages=messages or [],
                status=status,
                outcome=outcome,
                incomplete=incomplete,
            )
        except Exception as exc:
            logger.error(
                "run_record_failed run=%s outcome=%s error=%s at=%s",
                self.run_id,
                outcome,
                type(exc).__name__,
                raised_at(exc),
            )
            return
        self.closed = True
        if self.refusal is not None:
            # The runner never ran, so this is the turn's run_finished line
            # (docs/observability.md): a consent refusal is a warning.
            logger.warning(
                "run_finished run=%s outcome=%s steps=0 calls=0 tools=0", self.run_id, outcome
            )
