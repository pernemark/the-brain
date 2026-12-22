"""A test-only entry for the signal tests (M04-12 criterion 5): ``brain.worker.main.main`` with one
fake pipeline kind registered, since ``python -m brain.worker`` cannot take test registrations.

``python -m tests.worker.worker_launcher <kind> <directory>``: a job of ``<kind>`` writes
``<directory>/started`` and then waits until ``<directory>/release`` exists. The network guard is
installed first. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import sys
from pathlib import Path

from brain.core.engine_env import Env
from brain.core.job_registry import JobHandler
from brain.core.job_types import Job
from brain.testing import netguard
from brain.worker import composition, main


def handlers_for(kind: str, directory: Path) -> composition.JobHandlers:
    async def job_handlers(
        env: Env, resources: contextlib.AsyncExitStack
    ) -> tuple[JobHandler, ...]:
        del env, resources

        async def run(job: Job) -> None:
            del job
            (directory / "started").write_text("started\n")
            while not (directory / "release").exists():
                await asyncio.sleep(0.05)

        return (JobHandler(kind, run, None),)

    return job_handlers


def launch(argv: list[str]) -> int:
    netguard.install()
    kind, directory = argv
    composition.run = functools.partial(
        composition.run, job_handlers=handlers_for(kind, Path(directory))
    )
    return main.main([])


if __name__ == "__main__":
    sys.exit(launch(sys.argv[1:]))
