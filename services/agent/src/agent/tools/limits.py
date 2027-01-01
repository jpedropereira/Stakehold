"""The per-call size cap on tool results.

See docs/tools-and-loop.md, "Result shaping and size caps".
"""

import json
from collections.abc import Mapping
from typing import Any

# A backstop behind each tool's own shaping. A tool drops rows to stay under it and says so; the
# runner replaces any result still over it with a failure, so nothing oversized reaches the model.
# Measured with the untrusted fields labelled, the form the model is shown. 20 KiB, not 16, so that
# 50 compact holdings with their labels' provenance fit (about 17.8 KB): the count limit, not the
# cap, decides how many a user sees (docs/tools-and-loop.md, "Result shaping and size caps").
RESULT_CAP_BYTES = 20 * 1024


def serialized(content: Mapping[str, Any]) -> str:
    return json.dumps(content, ensure_ascii=False, separators=(",", ":"), default=str)


def serialized_size(content: Mapping[str, Any]) -> int:
    return len(serialized(content).encode())
