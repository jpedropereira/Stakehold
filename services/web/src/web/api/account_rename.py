"""Renaming an account: the page each account's Rename link opens, and the POST that saves the
new label.

On its own router, like deletion.py and editing.py, because routes.py is close to the repo's
64KB file limit. It renders and redirects through routes.py's helpers, so a cookie set earlier
in the request (the CSRF cookie, a renewed session) still reaches the response.

A page rather than a dialog: one text field needs no confirmation, and the page works without
JS. portfolio checks the label (blank, too long, taken) and its refusal is shown on the page,
with what was typed kept. Back on the accounts list a banner says how it went; the new label
isn't echoed through the query string, so a crafted link can't put words in it.
"""

from fastapi import APIRouter, Depends, Form, Query, Request, Response, status
from web.api.csrf import ensure_csrf_cookie
from web.api.deps import get_portfolio_client, get_settings, get_templates, require_user
from web.api.routes import (
    _account_header_context,
    _account_page_context,
    _check_csrf,
    _redirect,
    _render,
    _render_account_not_found,
    _submit_portfolio_form,
)
from web.auth_client.base import AuthUser
from web.portfolio_client.base import PortfolioClient
from web.portfolio_client.errors import AccountLabelConflict, AccountNotFound
from web.settings import Settings

router = APIRouter()

_TEMPLATE = "account_rename.html"

_RENAME_ERRORS = {
    AccountLabelConflict: (
        "You already have an account with that label.",
        status.HTTP_409_CONFLICT,
    ),
}


async def _rename_page_context(
    portfolio_client: PortfolioClient, user_id: str, account_label: str
) -> dict:
    """What account_rename.html shows besides the field's value: the account header."""
    header = await _account_header_context(portfolio_client, user_id, account_label)
    return {
        "account_label": account_label,
        "hide_account_switcher": True,
        **_account_page_context(None),
        **header,
    }


@router.get("/accounts/rename")
async def account_rename_page(
    request: Request,
    response: Response,
    account: str = Query(..., min_length=1),
    settings: Settings = Depends(get_settings),
    templates=Depends(get_templates),
    user: AuthUser = Depends(require_user),
    portfolio_client: PortfolioClient = Depends(get_portfolio_client),
):
    """The form, with the current label filled in. An unknown account is a 404; an outage only
    loses the header's broker, since portfolio checks the account again on save."""
    csrf_token = ensure_csrf_cookie(request, response, cookie_secure=settings.cookie_secure)
    context = await _rename_page_context(portfolio_client, user.user_id, account)
    if context["account_known"] is False:
        return _render_account_not_found(
            request, response, templates, user=user, csrf_token=csrf_token
        )
    return _render(
        request,
        response,
        templates,
        _TEMPLATE,
        {
            "user": user,
            "csrf_token": csrf_token,
            "error": None,
            "new_account_label": account,
            **context,
        },
    )


@router.post("/accounts/rename")
async def account_rename_submit(
    request: Request,
    response: Response,
    # default="", not Form(...) -- see routes.accounts_submit.
    account: str = Form(default=""),
    new_account_label: str = Form(default=""),
    csrf_token: str = Form(default=""),
    settings: Settings = Depends(get_settings),
    templates=Depends(get_templates),
    user: AuthUser = Depends(require_user),
    portfolio_client: PortfolioClient = Depends(get_portfolio_client),
):
    """Saves the new label and goes back to the accounts list. A refusal re-renders the page
    with what was typed."""
    page_context = {"user": user, "new_account_label": new_account_label}

    async def load_page_context() -> dict:
        # Only a full-page error re-render needs the header.
        return await _rename_page_context(portfolio_client, user.user_id, account)

    csrf_error = await _check_csrf(
        request,
        response,
        settings,
        templates,
        _TEMPLATE,
        "rename_account",
        csrf_token,
        extra_context_loader=load_page_context,
        **page_context,
    )
    if csrf_error is not None:
        return csrf_error

    async def rename():
        try:
            return await portfolio_client.rename_account(
                user_id=user.user_id, account_label=account, new_account_label=new_account_label
            )
        except AccountNotFound:
            return None

    def on_success(result) -> Response:
        if result is None:
            outcome = "0"
        elif result.status == "nothing_to_do":
            outcome = "same"
        else:
            outcome = "1"
        return _redirect(request, response, f"/accounts?renamed={outcome}")

    return await _submit_portfolio_form(
        request,
        response,
        settings,
        templates,
        template_name=_TEMPLATE,
        action_name="rename_account",
        call=rename,
        error_messages=_RENAME_ERRORS,
        on_success=on_success,
        extra_context_loader=load_page_context,
        **page_context,
    )
