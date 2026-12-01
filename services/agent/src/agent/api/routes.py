"""agent's routes.

`health_router` is open, for the container healthcheck. `router` carries `authenticate` on every
route, so a route added to it can't forget the check. It's empty until PD-22 adds the
conversation routes.
"""

import logging

from agent.api.deps import authenticate
from agent.db import TABLES
from fastapi import APIRouter, Depends, Request, Response, status

logger = logging.getLogger(__name__)

health_router = APIRouter()
router = APIRouter(dependencies=[Depends(authenticate)])

# The schema the connecting role resolves first, then each table, as portfolio's /health does.
# `agent db init` names the schema after the role in AGENT_DATABASE_URL (`agent` in every
# deployment), so the first column must be that name. It's NULL when no schema on the search_path
# exists, and a different name (e.g. 'public') when the role's own schema doesn't. to_regclass is
# NULL for a table that doesn't resolve. Any of these means `agent db init` hasn't run, or failed
# partway. Catalogue lookups only, cheap enough for every healthcheck tick.
_SCHEMA_PROBE = "SELECT current_schema(), " + ", ".join(
    f"to_regclass('{table}')::text" for table in TABLES
)


@health_router.get("/health")
async def health(request: Request, response: Response) -> dict[str, str]:
    """Unhealthy unless the database is reachable *and* agent's schema and tables exist. A
    liveness-only check would report ready before `agent db init` had run."""
    pool = request.app.state.pool
    expected_schema = request.app.state.schema
    try:
        async with pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(_SCHEMA_PROBE)
                row = await cur.fetchone()
    except Exception:
        logger.exception("health: database unreachable.")
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "database_unreachable"}

    if row is None or row[0] != expected_schema or any(table is None for table in row[1:]):
        logger.error(
            "health: schema %r or its tables not found -- run `agent db init`.", expected_schema
        )
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "schema_missing"}

    return {"status": "ok"}
