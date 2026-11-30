"""The per-call size cap on tool results.

See docs/tools-and-loop.md, "Result shaping and size caps".
"""

import json
from collections.abc import Mapping
from typing import Any

# A backstop behind each tool's own shaping. A tool drops rows to stay under it and says so; the
# runner replaces any result still over it with a failure, so nothing oversized reaches the model.
RESULT_CAP_BYTES = 16 * 1024


def serialized(content: Mapping[str, Any]) -> str:
    return json.dumps(content, ensure_ascii=False, separators=(",", ":"), default=str)


def serialized_size(content: Mapping[str, Any]) -> int:
    return len(serialized(content).encode())
