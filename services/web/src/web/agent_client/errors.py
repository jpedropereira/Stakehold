"""Errors raised by AgentClient implementations.

One shared parent, as auth_client and portfolio_client have, so a route can catch every agent
failure with one `except AgentClientError`. The chat panel shows each class as its own state
(chat-ui.md, "States"): AgentUnavailable is "Pedro is unavailable", RunActive is "busy
elsewhere", StreamInterrupted is an answer marked incomplete.
"""


class AgentClientError(Exception):
    """Base class for every failure calling the agent service."""


class AgentUnavailable(AgentClientError):
    """agent couldn't be reached, timed out, refused web's credentials, or answered in a way web
    can't read -- before any answer began. Nothing was started, so the user can send again."""


class AgentNotConfigured(AgentUnavailable):
    """This deployment has no agent (settings.py). Unavailable to every caller; the settings page
    tells it apart, since "try again in a moment" would be wrong."""


class ConversationNotFound(AgentClientError):
    """agent returned 404 conversation_not_found: no such conversation for this user (row-level
    security hides another user's, so it's a 404, never a 403)."""


class RunActive(AgentClientError):
    """agent returned 409 run_active: an answer is already streaming in this conversation,
    usually from another tab. agent allows one run per conversation."""


class StreamInterrupted(AgentClientError):
    """The answer's stream broke after it began: the connection dropped, a frame couldn't be
    read, or it ended without a terminal event. The events read before it stand; agent records
    the run's partial text as incomplete."""


class UnsupportedModel(AgentClientError):
    """The submitted model is outside Pedro's current policy."""
