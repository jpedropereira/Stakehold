"""Pedro's settings API. Choosing a model is independent of AI-processing consent."""

from agent.api.deps import Caller, authenticate, authenticate_model_preference_write
from agent.api.routing import pedro_default
from agent.api.schemas import ModelOptionOut, ModelPreferenceOut, SetModelPreference
from agent.api.turns import Chat
from fastapi import APIRouter, Depends, HTTPException, Request, status

router = APIRouter(prefix="/pedro/model-preference")


def _models(chat: Chat) -> tuple[str, ...]:
    return chat.personas["pedro"].model_policy.models or (chat.catalogue.default.id,)


def _options(chat: Chat) -> list[ModelOptionOut]:
    models = _models(chat)
    options = []
    for model_id in models:
        if model_id in chat.unavailable_models:
            continue
        pricing = chat.catalogue.get(model_id).pricing
        options.append(
            ModelOptionOut(
                id=model_id,
                input_usd_per_million=pricing.input,
                output_usd_per_million=pricing.output,
            )
        )
    return options


async def _default(chat: Chat, caller: Caller) -> str:
    consent = await chat.consent.current(caller.user_id)
    return pedro_default(_models(chat), consent, chat.unavailable_models)


@router.get("")
async def get_preference(
    request: Request, caller: Caller = Depends(authenticate)
) -> ModelPreferenceOut:
    chat: Chat = request.app.state.chat
    options = _options(chat)
    return ModelPreferenceOut(
        preferred_model_id=await chat.model_preferences.current(caller.user_id),
        default_model_id=await _default(chat, caller),
        options=options,
    )


@router.put("")
async def set_preference(
    body: SetModelPreference,
    request: Request,
    caller: Caller = Depends(authenticate_model_preference_write),
) -> ModelPreferenceOut:
    chat: Chat = request.app.state.chat
    options = _options(chat)
    if body.model_id is not None and body.model_id not in {option.id for option in options}:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="unsupported_model")
    default = await _default(chat, caller)
    await chat.model_preferences.save(caller.user_id, body.model_id)
    return ModelPreferenceOut(
        preferred_model_id=body.model_id, default_model_id=default, options=options
    )
