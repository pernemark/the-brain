"""What the process keeps, and what an answer never says of time (M10-6 criterion 10, decisions 7
and 8). Real PostgreSQL, OpenSearch, Zoekt and S3 for the runs; the static rules read the source.
SYNTHETIC DATA ONLY.
"""

from __future__ import annotations

import copy
import importlib
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from types import ModuleType
from typing import Any

import pytest

from brain.api.run_reads import ReadSettings
from tests.api.leak.oracle import Watch, every_log
from tests.api.leak.surface import read, related, search
from tests.api.leak.world import ApiLeakWorld, App
from tests.api.test_api_rules import API_ROOT, INSTALLED, STATEFUL, storage
from tests.search.leak import world as lower
from tests.search.leak.canaries import WORD
from tests.search.support import ALICE

MODULES = sorted(API_ROOT.rglob("*.py"))
KEPT: dict[str, str] = {
    "a caching decorator": "@functools.lru_cache\ndef f(run):\n    return run\n",
    "a container that code changes": "_SEEN = {}\ndef f(run):\n    _SEEN[run] = 1\n",
    "a set that code fills": "_SEEN = set()\ndef f(run):\n    _SEEN.add(run)\n",
    "anything more on app.state": "def f(app, run):\n    app.state.last_run = run\n",
    "a container of an object": "class A:\n    def f(self, run):\n        self._seen[run] = 1\n",
}


def test_no_module_of_the_api_keeps_anything() -> None:
    """Nothing but the decision cache lives longer than a request: the rate limiter, the metrics
    and the turns of ``related`` (M10-21) hold no item, and ``app.state`` holds what the app was
    built with."""
    assert len(MODULES) > 20
    assert [found for path in MODULES for found in storage(path.name, path.read_text())] == []
    assert {"run_identity", "run_reads"} == INSTALLED
    assert {name for name, _ in STATEFUL} == {
        "rate_limiter.py",
        "request_metrics.py",
        "walk_turns.py",
    }


@pytest.mark.parametrize("name", KEPT)
def test_a_module_that_keeps_something_is_refused(name: str) -> None:
    assert storage("new.py", KEPT[name]) != []


def _containers(module: ModuleType) -> dict[str, Any]:
    return {
        name: copy.copy(value)
        for name, value in vars(module).items()
        if isinstance(value, (dict, list, set)) and not name.startswith("__")
    }


def times(moment: datetime) -> list[str]:
    """How an answer, a header or a log line could write ``moment``, to the minute."""
    minute = moment.astimezone(UTC).replace(second=0, microsecond=0)
    return [
        minute.strftime("%Y-%m-%dT%H:%M"),
        minute.strftime("%Y-%m-%d %H:%M"),
        minute.strftime("%Y%m%dT%H%M"),
        format_datetime(minute)[:-9],
        f"datetime.datetime({minute.year}, {minute.month}, {minute.day}, {minute.hour}, "
        f"{minute.minute}",
        str(int(moment.timestamp()))[:-1],
    ]


@pytest.mark.anyio
async def test_a_request_leaves_nothing_and_tells_no_end_of_freshness(
    leak: ApiLeakWorld, app: App
) -> None:
    """The end of the freshness of the evidence is in no body, header, log record or cache key,
    and neither is the time the evidence was read, which nothing else here has."""
    settings: ReadSettings = app.reads.app.state.run_reads
    window = settings.freshness.window("github")
    age = window / 2 + timedelta(minutes=7)
    await lower.evidence(leak.both, leak.visible, ALICE, age=age)
    read_at = datetime.now(UTC) - age
    modules = [
        importlib.import_module(f"brain.api.{path.stem}")
        for path in MODULES
        if path.stem not in ("__init__", "__main__")
    ]
    kept = {module.__name__: _containers(module) for module in modules}
    assert set(app.reads.app.state._state) == INSTALLED
    near = [read_at + timedelta(minutes=late) for late in (-1, 0)]
    unwanted = [text for at in near for text in (*times(at), *times(at + window))]
    one = leak.visible[0]
    with every_log() as log:
        watch = Watch(app.surface, log)
        watch.marks = dict.fromkeys(unwanted, "a time of the evidence")
        for run in (leak.alice(), leak.service()):
            asked = [search(WORD), related(one, depth="3"), read(one), read(one, revision="old")]
            asked += [read(one, revision="never"), search(WORD, limit="0"), read("not-an-id")]
            statuses = [seen.answer.status for seen in await watch.all(run, asked)]
            assert statuses == [200] * 5 + [400, 404]
    assert len(settings.cache) > 0  # the decisions were kept, and only there
    keys = repr(list(settings.cache._entries))
    assert [text for text in unwanted if text in keys] == []
    assert set(app.reads.app.state._state) == INSTALLED
    assert {module.__name__: _containers(module) for module in modules} == kept
