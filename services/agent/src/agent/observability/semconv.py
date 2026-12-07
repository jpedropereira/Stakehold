"""Span attribute names, in one place.

The GenAI conventions are still Development status and were being renamed when this was written,
so the names are constants here rather than imports from `opentelemetry-semantic-conventions`. An
upstream rename is a change to this file (docs/observability.md, "Attributes").

"""

GEN_AI_OPERATION_NAME = "gen_ai.operation.name"
GEN_AI_AGENT_NAME = "gen_ai.agent.name"
GEN_AI_CONVERSATION_ID = "gen_ai.conversation.id"
GEN_AI_PROVIDER_NAME = "gen_ai.provider.name"
GEN_AI_REQUEST_MODEL = "gen_ai.request.model"
GEN_AI_RESPONSE_MODEL = "gen_ai.response.model"
GEN_AI_RESPONSE_ID = "gen_ai.response.id"
GEN_AI_RESPONSE_FINISH_REASONS = "gen_ai.response.finish_reasons"
# All input, cached or not, as the convention defines it: not agent's uncached `input_tokens`.
GEN_AI_USAGE_INPUT_TOKENS = "gen_ai.usage.input_tokens"
GEN_AI_USAGE_OUTPUT_TOKENS = "gen_ai.usage.output_tokens"
GEN_AI_USAGE_CACHE_READ_INPUT_TOKENS = "gen_ai.usage.cache_read.input_tokens"
GEN_AI_USAGE_CACHE_WRITE_INPUT_TOKENS = "gen_ai.usage.cache_write.input_tokens"
GEN_AI_TOOL_NAME = "gen_ai.tool.name"
GEN_AI_TOOL_CALL_ID = "gen_ai.tool.call.id"
GEN_AI_TOOL_TYPE = "gen_ai.tool.type"
GEN_AI_INPUT_MESSAGES = "gen_ai.input.messages"
GEN_AI_OUTPUT_MESSAGES = "gen_ai.output.messages"
GEN_AI_SYSTEM_INSTRUCTIONS = "gen_ai.system_instructions"
GEN_AI_TOOL_ARGUMENTS = "gen_ai.tool.call.arguments"
GEN_AI_TOOL_RESULT = "gen_ai.tool.call.result"
ERROR_TYPE = "error.type"

STAKEHOLD_RUN_ID = "stakehold.run.id"
STAKEHOLD_STEP = "stakehold.step"
STAKEHOLD_CATALOGUE_MODEL_ID = "stakehold.catalogue_model_id"
STAKEHOLD_COST_USD = "stakehold.cost_usd"
STAKEHOLD_PRICING_VERSION = "stakehold.pricing_version"
STAKEHOLD_ATTEMPTS = "stakehold.attempts"
STAKEHOLD_TOOL_PRELOADED = "stakehold.tool.preloaded"
STAKEHOLD_OUTCOME = "stakehold.outcome"
# SHA-256 of the persona prompt file the run used (docs/architecture.md, "Personas").
STAKEHOLD_PROMPT_HASH = "stakehold.prompt.hash"

OPERATION_INVOKE_AGENT = "invoke_agent"
OPERATION_CHAT = "chat"
OPERATION_EXECUTE_TOOL = "execute_tool"
