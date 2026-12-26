from __future__ import annotations
from collections.abc import Iterator
import pytest
from brain.testing import services
from brain.testing.postgres import temporary_database
from .engine_support import site_rig
from .server import group
pytestmark = pytest.mark.anyio
STAFF, DEVS = group("staff"), group("devs")

@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url

def at(rig, text, action, nth=1):
    left = [nth]; log = []
    async def hook(url):
        log.append(url)
        if text in url:
            left[0] -= 1
            if left[0] == 0:
                action()
    rig.transport.hook = hook
    return log

async def check(rig, ext, before_text, action, who=STAFF, nth=1):
    return await check2(rig, ext, before_text, action, who, ext)

async def check2(rig, ext, before_text, action, who, own):
    assert not await rig.visible(ext, who)
    done, log = [], []
    async def hook(url):
        # after the item's own permission read began (the expand of a permission read)
        if f"content/{ext}?" in url: log.append(url)
        if not done and before_text in url and len(log) >= (2 if ext.startswith("att") else 1):
            done.append(url); action()
    rig.transport.hook = hook
    await rig.reconcile()
    print("RESULT", ext, "let in:", await rig.visible(ext, who), "fired", len(done))
    rig.transport.hook = None
    await rig.reconcile()
    print("RESULT next:", await rig.visible(ext, who))

async def old(rig, ext, before_text, action, who=STAFF, nth=1):
    assert not await rig.visible(ext, who)
    log = at(rig, before_text, action, nth)
    await rig.reconcile()
    seen = await rig.visible(ext, who)
    rig.transport.hook = None
    print("REQ", len(log))
    await rig.reconcile()
    later = await rig.visible(ext, who)
    print("RESULT let in:", seen, "after the next reconcile:", later)
    return seen, later

async def test_page_restricted_then_space_opened(engine_url, tmp_path, monkeypatch):
    async with site_rig(engine_url, tmp_path, monkeypatch) as rig:
        rig.reads.groups["ALPHA"] = ["devs"]; rig.reads.users = []
        await rig.sync(); await rig.reconcile()
        assert await rig.visible("1005", DEVS)
        # the page's restriction was read (none); before the space grants: restrict, then open
        real = rig.reads.space_grants
        done = []
        async def grants(source, key):
            if not done and any("1005/restriction" in u for u in log):
                done.append(1)
                rig.model.restrict("1005", groups=["devs"])
                rig.reads.groups["ALPHA"] = ["devs", "staff"]
            return await real(source, key)
        monkeypatch.setattr(rig.reads, "space_grants", grants)
        log = []
        async def hook(url): log.append(url)
        rig.transport.hook = hook
        assert not await rig.visible("1005", STAFF)
        await rig.reconcile()
        assert done
        print("RESULT let in:", await rig.visible("1005", STAFF))
        rig.transport.hook = None
        await rig.reconcile()
        print("RESULT next:", await rig.visible("1005", STAFF))

@pytest.mark.parametrize("ext", ["1003", "att2001"])
async def test_restriction_moves_from_child_to_ancestor(engine_url, tmp_path, monkeypatch, ext):
    """1003 restricted; the admin restricts the root 1001 and then lifts 1003's."""
    async with site_rig(engine_url, tmp_path, monkeypatch) as rig:
        rig.model.restrict("1003", groups=["devs"])
        await rig.sync(); await rig.reconcile()
        def act():
            rig.model.restrict("1001", groups=["devs"]); rig.model.unrestrict("1003")
        await check(rig, ext, "1003/restriction", act)

async def test_move_out_of_restricted_parent(engine_url, tmp_path, monkeypatch):
    """1003 is under 1002 (open); it is moved under a restricted page, own restriction lifted."""
    async with site_rig(engine_url, tmp_path, monkeypatch) as rig:
        rig.model.restrict("1003", groups=["devs"]); rig.model.restrict("1005", groups=["devs"])
        await rig.sync(); await rig.reconcile()
        def act():
            rig.model.move("1003", parent="1005"); rig.model.unrestrict("1003")
        await check(rig, "1003", "1003/restriction", act)
