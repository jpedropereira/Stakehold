"""GET /portfolio/contributions (CT-5): when and how much the user put in, across every account.

One call, portfolio's GET /contributions (CT-2), which already combines the accounts and sums
the summary; contributions_view.py decides what is shown. If the call fails the page says so
in a banner, never the empty state, since a failure isn't "no contributions yet".

On its own router, like api/portfolio.py, because routes.py is close to the repo's 64KB file
limit; it renders through routes.py's _render, so a cookie set earlier in the request still
reaches the response.
"""

import logging

from fastapi import APIRouter, Depends, Request, Response
from web.api.csrf import ensure_csrf_cookie
from web.api.deps import get_portfolio_client, get_settings, get_templates, require_user
from web.api.portfolio import portfolio_nav_context
from web.api.routes import _render
from web.auth_client.base import AuthUser
from web.contributions_view import build_contributions_view
from web.portfolio_client.base import PortfolioClient
from web.portfolio_client.errors import PortfolioClientError
from web.settings import Settings

logger = logging.getLogger(__name__)

router = APIRouter()

_UNAVAILABLE = "Can't reach the portfolio service right now, so they can't be shown."


@router.get("/portfolio/contributions")
async def contributions_page(
    request: Request,
    response: Response,
    settings: Settings = Depends(get_settings),
    templates=Depends(get_templates),
    user: AuthUser = Depends(require_user),
    portfolio_client: PortfolioClient = Depends(get_portfolio_client),
):
    csrf_token = ensure_csrf_cookie(request, response, cookie_secure=settings.cookie_secure)
    try:
        contributions = await portfolio_client.get_contributions(user_id=user.user_id)
    except PortfolioClientError:
        logger.exception("portfolio service unavailable getting contributions.")
        contributions = None
    return _render(
        request,
        response,
        templates,
        "portfolio_contributions.html",
        {
            "user": user,
            "csrf_token": csrf_token,
            "nav_active": "portfolio",
            **portfolio_nav_context("contributions"),
            "view": None if contributions is None else build_contributions_view(contributions),
            "error": _UNAVAILABLE if contributions is None else None,
        },
    )
