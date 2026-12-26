"""What OpenSearch 3.10.1 answers on a nearly full disk (M12-87), as a node of its own with low
watermarks gave it, but for the names. Synthetic data only.
"""

from __future__ import annotations

import json
from typing import Any, Final

import httpx

CREATE: Final = "index_create_block_exception"
WRITE: Final = "cluster_block_exception"
CREATE_REASON: Final = "blocked by: [FORBIDDEN/10/cluster create-index blocked (api)];"
WRITE_REASON: Final = (
    "index [trial-a] blocked by: [TOO_MANY_REQUESTS/12/disk usage exceeded flood-stage watermark, "
    "index has read-only-allow-delete block];"
)


def refusal(kind: str, reason: str, status: int) -> httpx.Response:
    """A whole answer that refuses a request."""
    cause = {"type": kind, "reason": reason}
    return httpx.Response(
        status, json={"error": {"root_cause": [cause], **cause}, "status": status}
    )


def new_index_refused(reason: str = CREATE_REASON) -> httpx.Response:
    """Over the high watermark: the answer for a new index."""
    return refusal(CREATE, reason, 403)


def write_refused(reason: str = WRITE_REASON) -> httpx.Response:
    """Over the flood stage: the answer for an alias."""
    return refusal(WRITE, reason, 429)


def items_refused(request: httpx.Request, reason: str = WRITE_REASON) -> httpx.Response:
    """Over the flood stage: the answer for a bulk request, under a ``200``."""
    error = {"type": WRITE, "reason": reason}
    items: list[dict[str, Any]] = []
    lines = iter(request.content.splitlines())
    for line in lines:
        ((verb, _),) = json.loads(line).items()
        items.append({verb: {"_index": "trial-a", "status": 429, "error": error}})
        if verb != "delete":
            next(lines)
    return httpx.Response(200, json={"took": 0, "errors": True, "items": items})
