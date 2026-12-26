from __future__ import annotations
from collections import Counter
from collections.abc import Iterator
import pytest
from brain.testing import services
from brain.testing.postgres import temporary_database
pytestmark = pytest.mark.anyio
@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url
@pytest.mark.parametrize("kind", ["confluence", "jira"])
async def test_cost(engine_url, tmp_path, monkeypatch, kind):
    if kind == "confluence":
        from tests.connectors.confluence.engine_support import site_rig
        from brain.connectors.confluence.connector import ConfluenceConnector as C
    else:
        from tests.connectors.jira.engine_support import site_rig
        from brain.connectors.jira.connector import JiraConnector as C
    n, calls, where = Counter(), Counter(), ["other"]
    for name in ("changes", "discover", "fetch", "permissions"):
        real = getattr(C, name)
        def make(real, name):
            async def call(*a, **k):
                was, where[0] = where[0], name; calls[name] += 1
                try: return await real(*a, **k)
                finally: where[0] = was
            return call
        monkeypatch.setattr(C, name, make(real, name))
    async with site_rig(engine_url, tmp_path, monkeypatch) as rig:
        async def hook(url): n[where[0]] += 1
        rig.transport.hook = hook
        await rig.sync(); print("COST", kind, "first sync", dict(n), dict(calls)); n.clear(); calls.clear()
        await rig.reconcile(); print("COST", kind, "reconcile", dict(n), dict(calls))
