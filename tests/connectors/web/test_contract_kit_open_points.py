"""Two cases of M04-5 criterion 4 that the contract kit cannot accept, kept out of the passing
scenario (``docs/work/M04-5.md``, amendment of 2026-12-22). Each test passes because the kit raises
the named rule.

The 403 case is a pin until M04-17 narrows ``deleted-not-present``; this test then fails and M04-17
moves the step into the scenario. The duplicate case is a documented limit of the kit, not a
pending point.
"""

from __future__ import annotations

import pytest

from brain.testing.connector_contract import ContractFailure, run_contract

from .kit_site import KitSite, scenario

pytestmark = pytest.mark.anyio


async def test_a_403_page_reported_deleted_is_fetched_as_denied() -> None:
    """M04-4 reports a 403 page ``deleted`` and its ``fetch`` raises ``ItemDenied``; the kit's
    ``deleted-not-present`` accepts only ``ItemGone`` from the ``fetch`` of a deleted item."""
    site = KitSite()
    with pytest.raises(ContractFailure) as info:
        await run_contract(site.make, scenario(site, denied=True))
    assert info.value.rule == "deleted-not-present"
    assert "'https://site.test/locked'" in str(info.value)


async def test_a_duplicate_reported_deleted_is_fetched_as_present() -> None:
    """A documented limit of the kit for a source that de-duplicates across items.

    De-duplication is a judgement over one pass (the first URL in crawl order is kept), and
    ``fetch`` of one URL cannot repeat it without that pass's memory, so a fresh connector fetches
    the later URL as present. It is no access question: both URLs serve the same public content,
    the engine never fetches an item reported ``deleted``, and reconcile deletes the duplicate.
    Duplicates are covered by M04-4's tests and by ``test_second_pass_changes_and_deletions``."""
    site = KitSite()
    with pytest.raises(ContractFailure) as info:
        await run_contract(site.make, scenario(site, duplicates=True))
    assert info.value.rule == "deleted-not-present"
    assert "'https://site.test/d2'" in str(info.value)
