"""Where the stack itself could have kept a secret: every log, every ``docker inspect``, those of
the containers that were made again too, and a dump of the database (``docs/work/M13-13.md``
decision 4). Both scripts of the stack look through these."""

from __future__ import annotations

import json
from typing import Any

from console_stack import STARTED, TRACKER, Stack, need


def places_of_the_stack(
    stack: Stack, source_id: bytes, worker_mark: bytes | None = None
) -> tuple[list[dict[str, Any]], dict[str, bytes]]:
    """The containers, and each place by its name. ``source_id``: of a source that the run has used,
    which shows that a log is the run's and that the dump holds its rows. ``worker_mark``: what the
    worker's log holds instead, for a run in which the worker logs no source."""
    places: dict[str, bytes] = {}
    containers = stack.inspect_all()
    logs = [(f"{each.name} before", each.name, each.log) for each in stack.saved]
    for each in containers:
        service = each["Config"]["Labels"]["com.docker.compose.service"]
        logs.append((service, service, stack.log(each["Id"])))
    for what, service, log in logs:
        if service in STARTED:
            need(STARTED[service].encode() in log, f"no start record in the log of {what}")
            handled = what != "worker before"
            mark = worker_mark if worker_mark and service == "worker" else source_id
            need(mark in log or not handled, f"the log of {what} has no mark of this run")
        places[f"the log of {what}"] = log

    for each in containers:
        places[f"docker inspect of {each['Name']}"] = json.dumps(each).encode()
    for saved in stack.saved:
        places[f"docker inspect of {saved.name} before"] = json.dumps(saved.inspect).encode()
    need(TRACKER in {name for _, name, _ in logs}, "the tracker is not among the containers")

    dump = stack.dump()
    need(source_id in dump, "the dump does not hold the source's id")
    need(b"PostgreSQL database dump complete" in dump, "the dump is not whole")
    places["the database"] = dump
    return containers, places
