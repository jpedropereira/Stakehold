"""The chat turn driver: from a user's message to a recorded run (docs/architecture.md, "Chat UX
contract with web", "Consent and model routing", "Failure isolation and limits").

A turn has two phases, so every refusal that can happen before the stream starts is an ordinary
HTTP status:

1. `prepare` finds the conversation, resolves consent and the model, and saves the user's message
   with a `running` run (`ConversationService.start_run`). A missing conversation, or a run
   already going, is refused here and nothing is kept.
2. `PreparedTurn.stream` yields the SSE frames. A consent or availability refusal sends one typed
   terminal event. Otherwise it asks the assembler once whether this turn's history
   overflows and stores the cut it reports (docs/architecture.md, "History replay"), then yields
   the runner's events. Whatever happens, its `finally`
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
from agent.api.routing import pedro_default, select_model
from agent.api.sse import encode
from agent.consent.domain import OPENAI_CONSENT_TEXT_VERSION, Policy
from agent.consent.service import ConsentService
from agent.context.history import AppendOnlyPolicy
from agent.context.labelled import LabelledContextAssembler
from agent.context.types import Step, StoredPreload, ToolOutcome, TurnInput
from agent.conversations.domain import RunStart, RunStatus
from agent.conversations.service import ConversationService
from agent.conversations.transcript import step_messages
from agent.model_preferences.service import ModelPreferenceService
from agent.models.catalogue import Catalogue, CatalogueEntry
from agent.models.port import ChatModel
from agent.models.types import Message, Role, TextBlock
from agent.observability.usage import UsageRecorder
from agent.personas.spec import AgentSpec
from agent.preferences.language import ReplyLanguage
from agent.preferences.service import PreferenceService
from agent.runtime import events as ev
from agent.runtime.runner import AgentRunner, raised_at
from agent.tools.base import ToolContext
from agent.tools.registry import ToolRegistry
from opentelemetry.trace import Tracer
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
    model_preferences: ModelPreferenceService
    preferences: PreferenceService
    catalogue: Catalogue
    unavailable_models: frozenset[str]
    personas: Mapping[str, AgentSpec]
    registry: ToolRegistry
    model_factory: Callable[[CatalogueEntry], ChatModel]
    recorder: UsageRecorder
    tracer: Tracer | None = None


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
    preferred = None
    if spec.name == "pedro" and policy is not Policy.OFF:
        preferred = await chat.model_preferences.current(user_id)
        if preferred is None and spec.model_policy.models:
            preferred = pedro_default(spec.model_policy.models, consent, chat.unavailable_models)
    entry = select_model(
        spec.model_policy.models, chat.catalogue, policy, preferred_model_id=preferred
    )
    refusal: ev.AgentEvent | None = None
    if entry is None:
        refusal = (
            ev.ConsentRequired()
            if policy is Policy.OFF
            else ev.NoPermittedModel(policy=policy.value)
        )
    elif entry.id in chat.unavailable_models:
        refusal = ev.ModelUnavailable()
        entry = None
    elif entry.adapter == "openai" and (
        consent is None or consent.text_version != OPENAI_CONSENT_TEXT_VERSION
    ):
        refusal = ev.ProviderConsentRequired()
        entry = None

    language = None
    if entry is not None and spec.uses_reply_language:
        language = await chat.preferences.get(user_id)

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
            reply_language=None if language is None else language.value,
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
        reply_language=language or ReplyLanguage.ENGLISH,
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
        # Replayed from the stored cut, with the reasoning boundary and the page context each
        # earlier message was sent with; this turn's own message and page context are left out.
        turn.history = tuple(m.message for m in history.messages if m.seq < started.seq)
        turn.history_first_seq = history.cut_seq or 0
        turn.reasoning_from_seq = history.reasoning_from_seq
        turn.history_page_contexts = {
            seq: page for seq, page in history.page_contexts.items() if seq < started.seq
        }
        turn.history_preloads = {
            seq: shown for seq, shown in history.preloads.items() if seq < started.seq
        }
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
    reply_language: ReplyLanguage = ReplyLanguage.ENGLISH
    history: tuple[Message, ...] = field(default=(), repr=False)
    history_first_seq: int = 0
    reasoning_from_seq: int | None = None
    history_page_contexts: Mapping[int, Mapping[str, Any]] = field(default_factory=dict, repr=False)
    history_preloads: Mapping[int, tuple[StoredPreload, ...]] = field(
        default_factory=dict, repr=False
    )
    closed: bool = False
    trace_id: bytes | None = None

    def _capture_trace(self, trace_id: bytes | None) -> None:
        self.trace_id = trace_id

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
        shown: list[StoredPreload] = []  # the preloaded results this turn showed with its message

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
            runner, assembler = self._runner()
            turn = self._turn()
            await self._store_cut(assembler, turn)

            def on_preload(outcomes: tuple[ToolOutcome, ...]) -> None:
                # What every step of the turn shows with the message, stored with the run so
                # later turns replay it in place (docs/architecture.md, "A changed preload").
                shown[:] = assembler.preload_to_show(turn, outcomes)

            async with aclosing(
                runner.run(
                    turn,
                    self.ctx,
                    on_step=on_step,
                    on_preload=on_preload,
                    on_trace=self._capture_trace,
                )
            ) as run:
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
                await self._finish(terminal, error, messages, "".join(pending), tuple(shown))

    def _runner(self) -> tuple[AgentRunner, LabelledContextAssembler]:
        model = self.chat.model_factory(self.entry)
        budget = min(HISTORY_BUDGET_TOKENS, model.capabilities.context_window // 4)
        assembler = LabelledContextAssembler(
            AppendOnlyPolicy(self.entry.model_ref.estimate_input_tokens),
            history_budget_tokens=budget,
        )
        runner = AgentRunner(
            model=model,
            model_ref=self.entry.model_ref,
            registry=self.chat.registry,
            spec=self.spec,
            assembler=assembler,
            recorder=self.chat.recorder,
            tracer=self.chat.tracer,
        )
        return runner, assembler

    async def _store_cut(self, assembler: LabelledContextAssembler, turn: TurnInput) -> None:
        """Store the cut this turn makes, if it makes one, before the run starts. The run applies
        the same cut to every request, and later turns load the history from it.

        A cut that can't be stored fails the turn: run on it, and the next turn would load the
        history from the old cut and replay reasoning this turn dropped, which the provider
        refuses.
        """
        cut = assembler.history_cut(turn)
        if cut is not None:
            await self.chat.conversations.set_history_cut(
                self.user_id,
                self.conversation_id,
                cut_seq=cut.cut_seq,
                reasoning_from_seq=cut.reasoning_from_seq,
            )

    def _turn(self) -> TurnInput:
        return TurnInput(
            run_id=self.run_id,
            conversation_id=self.conversation_id,
            user_message=self.text,
            reply_language=self.reply_language,
            history=self.history,
            page_context=self.ctx.page_context,
            history_first_seq=self.history_first_seq,
            reasoning_from_seq=self.reasoning_from_seq,
            history_page_contexts=self.history_page_contexts,
            history_preloads=self.history_preloads,
        )

    async def _finish(
        self,
        terminal: ev.AgentEvent | None,
        error: str | None,
        messages: list[Message],
        partial: str,
        preloaded: tuple[StoredPreload, ...] = (),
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
        await self.close(
            status, outcome, messages=messages, incomplete=incomplete, preloaded=preloaded
        )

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
        preloaded: tuple[StoredPreload, ...] = (),
    ) -> None:
        """Save what the run produced, and the preloaded results it showed, and close it. A
        failure here is logged, never raised: the response is already streaming. The run stays
        `running` and the turn stays open, so `abandon` tries again, closing it as `aborted` with
        nothing to store; only if that fails too is it left for the startup sweep."""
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
                trace_id=self.trace_id,
                preloaded=preloaded,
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
