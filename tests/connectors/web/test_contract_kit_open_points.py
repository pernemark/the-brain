"""Two cases of M04-5 criterion 4 that break kit rules (criterion 9, the stop clause).

They are recorded here so the Architect can see the exact failures; nothing in the connector or the
kit was changed to hide them. Each passes today because the kit raises the named rule, and turns
green-for-the-kit (this test then fails) when the Architect settles the point.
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
    """The later URL of a duplicate pair is ``deleted`` by the pass; a connector without that
    pass's memory (the kit's fresh one) fetches it as present."""
    site = KitSite()
    with pytest.raises(ContractFailure) as info:
        await run_contract(site.make, scenario(site, duplicates=True))
    assert info.value.rule == "deleted-not-present"
    assert "'https://site.test/d2'" in str(info.value)
