"""What a code search reads to select its repositories (M08-26 criteria 3 to 5): one file of a
hidden repository, the same statements whatever the sources hold, and nothing hidden when the
catalog changes between them. A scripted Zoekt; real PostgreSQL; synthetic data only.
"""

from __future__ import annotations

from uuid import UUID

import pytest

from tests.search import code_support as c
from tests.search import query_support as q
from tests.search.code_support import CodeWorld
from tests.search.selection_support import NEW, SELECTION, repository, watch
from tests.search.test_code_index_groups import named

pytestmark = pytest.mark.anyio

FILES = 50


def serving(source: UUID, *repositories: int) -> q.Tapped:
    """A Zoekt that serves these at their newest snapshots and finds nothing in them."""
    return c.scripted(listed={c.repository_name(source, repo): NEW for repo in repositories})


def asked(tapped: q.Tapped) -> list[str]:
    """The repositories that Zoekt's list was asked about."""
    return [name for done in tapped.of("/api/list") for name in named(done.request["Q"])]


def ids(value: object) -> set[UUID]:
    """Every id in the parameters of a statement."""
    if isinstance(value, UUID):
        return {value}
    if isinstance(value, (list, tuple)):
        return {one for part in value for one in ids(part)}
    return set()


# --- criterion 3: a hidden repository is read by one file ----------------------------------------


async def test_a_hidden_repository_is_read_by_one_file(code: CodeWorld) -> None:
    """Alone in its source, and beside a readable one."""
    alone, both = await code.source(), await code.source()
    await repository(code, both, 3, FILES)
    for source, readable in ((alone, set[str]()), (both, {"r3"})):
        hidden = await repository(code, source, 1, FILES, range(FILES + 1))
        watched = watch(code)
        tapped = serving(source, 1, 3)
        await code.find("needle", source, transport=tapped)
        ids_sent = {asset for one in watched.sent for asset in ids(one.params)}
        assert ids_sent & set(hidden.assets.values()) == {hidden.first}
        read = {repo for one in watched.sent for _, repo in one.repositories}
        assert read == readable
        assert asked(tapped) == [c.repository_name(source, 3)] * len(readable)


# --- criterion 5: the same statements ------------------------------------------------------------


async def test_the_same_statements_are_sent_whatever_the_sources_hold(code: CodeWorld) -> None:
    empty, hidden, part, mine = [await code.source() for _ in range(4)]
    await repository(code, hidden, 1, FILES, range(FILES + 1))
    await repository(code, part, 1, FILES, {FILES // 2})
    await repository(code, mine, 1, FILES)
    watched = watch(code)
    for scope in ((empty,), (hidden,), (part,), (mine,), (empty, hidden, part, mine)):
        watched.sent.clear()
        await code.find("needle", *scope, transport=c.scripted())
        assert [one.kind for one in watched.sent] == SELECTION, scope
