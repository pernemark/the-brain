from __future__ import annotations
from collections.abc import Iterator
import pytest
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.connectors.github.git_support import git  # noqa: F401
from tests.connectors.github.kit_scenario import team, user
from tests.connectors.github.org_engine_support import org_rig
from tests.connectors.github.org_fake import ALPHA, ORG
pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url

@pytest.mark.parametrize('nth',[1,2,3])
async def test_team_leaves_repo_then_gets_child(engine_url, tmp_path, monkeypatch, nth):
    async with org_rig(engine_url, tmp_path / "rig", monkeypatch, only=(ALPHA,)) as rig:
        ext = f"repo/{ALPHA}"
        await rig.sync(); await rig.reconcile()
        print(rig.model.repos[ALPHA].teams, rig.model.repos[ALPHA].collaborators, rig.model.tree[ORG])
        assert not await rig.visible(ext, team(20))
        from types import SimpleNamespace; import time
        from brain.connectors.github import kept_evidence
        monkeypatch.setattr(kept_evidence, "time", SimpleNamespace(monotonic=lambda: time.monotonic() + 100))
        done, asked = [], []
        async def hook(url):
            if f"/orgs/{ORG}/teams" in url: asked.append(1)
            if not done and f"/orgs/{ORG}/teams" in url and len(asked)==nth:
                done.append(url)
                rig.model.repos[ALPHA].teams = [t for t in rig.model.repos[ALPHA].teams if t != 10]
                rig.model.tree[ORG][20] = 10
        rig.transport.hook = hook
        await rig.reconcile()
        rig.transport.hook = None
        items = await rig.rows("SELECT external_id FROM assets WHERE source_id=%s AND deleted_at IS NULL", rig.source_id)
        seen = [e for (e,) in items if await rig.visible(e, team(20))]
        print("HOOK", len(done), "RESULT let in:", seen, "of", len(items))
        await rig.reconcile()
        print("RESULT next:", [e for (e,) in items if await rig.visible(e, team(20))])
