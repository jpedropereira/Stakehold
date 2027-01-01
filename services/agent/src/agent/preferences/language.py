"""The allowlisted answer languages used by settings and model context."""

from enum import StrEnum


class ReplyLanguage(StrEnum):
    ENGLISH = "en"
    PORTUGUESE = "pt"
