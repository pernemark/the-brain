"""Runs inside ``console`` and ``worker``, given to ``python -c``: two ways to the tracker's
``/ready`` (``docs/work/M13-13.md`` decision 5.2).

``plain URL``: a plain HTTP client; prints the status. ``platform URL SOURCE_ID``: the platform's
own fetcher for this source, with the settings of the container and no credential; prints the
status, or the reason of the refusal."""

from __future__ import annotations

import asyncio
import sys
import urllib.request
from uuid import UUID

from brain.config import Settings
from brain.core.connector_errors import FetchFailed, FetchRefused
from brain.core.engine_source import real_fetcher


def plain(url: str) -> str:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=10) as answer:
        return str(answer.status)


async def platform(url: str, source_id: str) -> str:
    try:
        answer = await real_fetcher(Settings(), UUID(source_id)).get(url)
    except FetchRefused as refused:
        return f"refused: {refused.reason}"
    except FetchFailed as failed:
        return f"failed: {failed.reason}"
    return str(answer.status)


if sys.argv[1] == "plain":
    print(plain(sys.argv[2]))
else:
    print(asyncio.run(platform(sys.argv[2], sys.argv[3])))
