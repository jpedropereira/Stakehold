"""Errors raised by AgentClient implementations, under one parent as auth_client's and
portfolio_client's are. No message carries the delegated token."""


class AgentClientError(Exception):
    """Base class for every failure calling the agent service."""


class AgentUnavailable(AgentClientError):
    """agent couldn't be reached, timed out, answered 5xx, or answered with a body web can't
    read."""


class AgentRequestRejected(AgentClientError):
    """agent answered 4xx: a credential it refused (the internal secret drifted, or the token
    expired) or a body it didn't accept. Either is web's fault, not the user's."""
