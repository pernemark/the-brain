"""Random walks over the real handlers, with fixed seeds (``docs/work/M12-100.md`` criterion 12):
the source changes between any two calls, and any call can fail or meet the rate limit.

SYNTHETIC FIXTURES. Three connectors: without ``still_gives``, with it, and with it whose ``fetch``
answers from a copy. ``tests.core.confirm_walk`` holds the source and the ledger. The reading of an
older revision by its name is not asked here: it has no rule of its own before M10-17.
"""

from __future__ import annotations

import hashlib

import pytest

from brain.core import content_confirm, ingest_item, reconcile_read
from brain.testing import fake_backend, fake_connector
from tests.core.confirm_support import Calling, Callless
from tests.core.confirm_walk import Walk
from tests.core.engine_support import make_rig

pytestmark = pytest.mark.anyio
CONNECTORS = {"without the call": Callless, "with the call": Calling, "from a copy": Calling}
FAULTS = (0.0, 0.0, 0.03, 0.06)
EACH = 10


def same_until_the_mark(content: bytes) -> str:
    """The fake's revision, over what comes before ``#``."""
    return hashlib.sha256(content.split(b"#")[0]).hexdigest()


@pytest.mark.parametrize("part", range(5))
@pytest.mark.parametrize("connector", list(CONNECTORS))
async def test_walks(
    engine_url: str, monkeypatch: pytest.MonkeyPatch, connector: str, part: int
) -> None:
    for module in (fake_backend, fake_connector):
        monkeypatch.setattr(module, "revision_of", lambda c: "sha256-" + same_until_the_mark(c))
    for seed in range(part * EACH, (part + 1) * EACH):
        size = (1, 3, 50)[seed % 3]
        for module in (content_confirm, ingest_item, reconcile_read):
            monkeypatch.setattr(module, "MOST", size)
        async with make_rig(engine_url, connector_cls=CONNECTORS[connector]) as rig:
            walk = Walk(rig, seed, copy=connector == "from a copy")
            try:
                for _ in range(walk.random.randrange(4, 10)):
                    kind = walk.random.choice(["sync", "reconcile"])
                    busy = walk.random.choice([0.0, 0.2, 0.5, 0.65])
                    await walk.run(kind, busy, walk.random.choice(FAULTS))
                    for _ in range(walk.random.randrange(0, 3)):
                        walk.step()
                await walk.at_rest()
            except AssertionError as error:
                raise AssertionError(f"seed {seed}: {error}") from error
