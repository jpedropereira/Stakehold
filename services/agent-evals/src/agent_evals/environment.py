"""What a case runs in: a world's tools, the context assembler, and a synthetic identity.

Shared by the task function and the cost estimate, so the estimate prices the requests a run
would actually send.
"""

from datetime import datetime
from uuid import UUID

from agent.context.history import RecentTurnsPolicy
from agent.context.labelled import LabelledContextAssembler
from agent.tools.base import ToolContext
from agent.tools.portfolio_read import portfolio_read_tools
from agent.tools.registry import ToolRegistry
from agent_evals.worlds import load_world
from pydantic import SecretStr

# Nobody's: worlds are synthetic, and the fake client ignores who asks.
EVAL_USER_ID = UUID("00000000-0000-4000-8000-0000000e7a15")
EVAL_TOKEN = SecretStr("agent-evals-synthetic-token")

# What the history may take. The API derives it from the model's context window; a case's script
# is a few short turns, far under any model's window, so a fixed budget keeps runs comparable
# across models.
HISTORY_BUDGET_TOKENS = 20_000


def registry_for(world_id: str, now: datetime | None = None) -> ToolRegistry:
    """The PD-14 read tools over a fresh fake serving the world, on the case's clock if it has
    one."""
    clock = None if now is None else (lambda: now)
    return ToolRegistry(portfolio_read_tools(load_world(world_id).client(), now=clock))


def assembler() -> LabelledContextAssembler:
    return LabelledContextAssembler(
        RecentTurnsPolicy(), history_budget_tokens=HISTORY_BUDGET_TOKENS
    )


def tool_context(page_context=None) -> ToolContext:
    return ToolContext(user_id=EVAL_USER_ID, token=EVAL_TOKEN, page_context=page_context)
