from __future__ import annotations
from collections.abc import Iterator
import pytest
from brain.testing import services
from brain.testing.postgres import temporary_database
from .engine_support import site_rig
from .server import group
pytestmark = pytest.mark.anyio
STAFF, DEVS, TESTERS = group("staff"), group("devs"), group("testers")

@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url

async def check(rig, ext, text, action, who, after=""):
    assert not await rig.visible(ext, who)
    done, log = [], []
    async def hook(url):
        if not done and text in url and any(after in u for u in log):
            done.append(url); action()
        log.append(url)
    rig.transport.hook = hook
    await rig.reconcile()
    print("HOOK", len(done), len(log))
    if ext.startswith("comment"):
        i = next(i for i, u in enumerate(log) if "comment/30005" in u)
        for u in log[i-3:i+14]: print("   U", u.split("/api/2/")[1][:110])
    print("RESULT let in:", await rig.visible(ext, who))
    rig.transport.hook = None
    await rig.reconcile()
    print("RESULT next:", await rig.visible(ext, who))

@pytest.mark.parametrize("ext", ["20005", "comment:30005"])
async def test_secured_then_project_opened(engine_url, tmp_path, monkeypatch, ext):
    async with site_rig(engine_url, tmp_path, monkeypatch) as rig:
        await rig.sync(); await rig.reconcile()
        def act():
            rig.model.issues["20005"].level = "100"
            rig.model.projects["10000"].groups.append("testers")
        await check(rig, ext, "10000/permissionscheme", act, TESTERS, "issue/20005?" if ext=="20005" else "issue/ALPHA-5?")

async def test_security_level_changes_against_project(engine_url, tmp_path, monkeypatch):
    async with site_rig(engine_url, tmp_path, monkeypatch) as rig:
        await rig.sync(); await rig.reconcile()
        def act():
            rig.model.projects["10000"].groups.remove("staff")
            rig.model.issues["20004"].level = None
        await check(rig, "20004", "nowhere", act, STAFF)

async def test_comment_restricted_then_role_widened(engine_url, tmp_path, monkeypatch):
    async with site_rig(engine_url, tmp_path, monkeypatch) as rig:
        await rig.sync(); await rig.reconcile()
        def act():
            rig.model.issues["20005"].comments["30005"].visibility = ("group", "staff")
            rig.model.projects["10000"].role_groups.append("leads")
        await check(rig, "comment:30005", "role/10100", act, group("leads"), "comment/30005")
