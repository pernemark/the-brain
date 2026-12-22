"""Criterion 4 of M04-5: the web connector passes the shared contract kit on a snapshot scenario.

The site is the synthetic one of ``kit_site`` over the replay fetcher, with fake clocks: nothing
waits and nothing opens a socket.
"""

from __future__ import annotations

import dataclasses

import pytest

from brain.testing.connector_contract import ContractFailure, run_contract

from .crawl_support import SITE
from .kit_site import KitSite, scenario

pytestmark = pytest.mark.anyio


async def test_web_connector_passes_the_kit() -> None:
    site = KitSite()
    report = await run_contract(site.make, scenario(site))
    assert report.steps == 11
    assert {"added", "deleted"} <= report.kinds
    assert report.left_deleted >= 1
    assert report.too_large >= 1
    assert report.permission_unknown >= 1
    assert report.fetched > 0
    assert report.evidence > 0


async def test_without_snapshot_flag_fails_replay_earlier() -> None:
    site = KitSite()
    with pytest.raises(ContractFailure) as info:
        await run_contract(site.make, scenario(site, snapshot=False))
    assert info.value.rule == "replay-earlier"


async def test_the_scenario_states_its_deletions() -> None:
    """The 404 page's ``expect`` entry removed: the kit's ``deleted-expected`` rule."""
    site = KitSite()
    built = scenario(site)
    steps = list(built.steps)
    expect = {k: v for k, v in steps[2].expect.items() if k != f"{SITE}/g404"}
    steps[2] = dataclasses.replace(steps[2], expect=expect)
    with pytest.raises(ContractFailure) as info:
        await run_contract(site.make, dataclasses.replace(built, steps=steps))
    assert info.value.rule == "deleted-expected"


async def test_the_403_step_passes_only_because_it_lists_the_page_as_denied() -> None:
    """``/locked`` dropped from the 403 step's ``denied``: ``fetch`` raises ``ItemDenied``."""
    site = KitSite()
    built = scenario(site)
    steps = list(built.steps)
    index = next(i for i, step in enumerate(steps) if step.name == "403")
    assert steps[index].denied == {f"{SITE}/locked"}
    steps[index] = dataclasses.replace(steps[index], denied=frozenset())
    with pytest.raises(ContractFailure) as info:
        await run_contract(site.make, dataclasses.replace(built, steps=steps))
    assert info.value.rule == "deleted-not-present"
    assert f"'{SITE}/locked'" in str(info.value)
