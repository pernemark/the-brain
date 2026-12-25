"""A process that takes a request, prints its number and never ends it (M13-21 criterion 5).

``python -m tests.core.operator_request_loop_child PERFORMER``; the address of the test's database
is the first line of the input. Synthetic data only."""

from __future__ import annotations

import asyncio
import sys

import psycopg

from brain.core.operator_request_steps_policy import Steps
from brain.core.operator_requests import Request
from brain.testing import netguard
from tests.core.operator_request_loop_support import Rig


async def carry(request: Request, ended: Steps) -> str | None:
    print(request.number, flush=True)
    await asyncio.Event().wait()
    return None


async def main(performer: str, url: str) -> None:
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        rig = Rig(url, conn, performer, carry=carry)
        await rig.loop.run()


if __name__ == "__main__":
    netguard.install()
    asyncio.run(main(sys.argv[1], sys.stdin.readline().strip()))
