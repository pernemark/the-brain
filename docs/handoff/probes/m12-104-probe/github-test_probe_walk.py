from __future__ import annotations
import random
from collections import Counter
import pytest
from brain.connectors.github import connector as github, evidence_reads as er
from brain.connectors.github.records_policy import Listing, TeamTree
from brain.core.connector_api import CheckedConnector, ConnectorError, ItemRef, Registry
from tests.connectors.github.git_support import git  # noqa: F401
from tests.connectors.github.kit_scenario import source, token_settings
from tests.connectors.github.org_fake import ALPHA, ORG, GitHubModel, OrgTransport
from tests.connectors.github.org_git import build
from tests.connectors.github.rest_support import Reads
pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]
IDS = (10, 20, 30, 40, 50)
real = er._listings

def step(model, r):
    repo = model.repos[ALPHA]; tree = model.tree[ORG]
    if r.random() < .6 and repo.teams:
        t = repo.teams[0]; repo.teams = [x for x in (10, 20, 30) if x != t][:1]
        child = r.choice([x for x in IDS if x != t]); model.tree[ORG] = {**dict.fromkeys(IDS), child: t}
    elif r.randrange(2): repo.teams = r.sample([10, 20, 30], r.choice([0, 1, 2]))
    else:
        a, b = r.choice([(20, 10), (30, 20), (40, 30), (50, 40), (40, 10), (50, 20)]); tree[a] = None if tree[a] else b

plain = step
def step(model, r):
    plain(model, r); tree = model.tree[ORG]
    for k in tree:
        seen, at = set(), k
        while at is not None and at not in seen: seen.add(at); at = tree[at]
        if at is not None: tree[k] = None
def parents(l): return {e["id"]: (e["parent"] or {}).get("id") for e in l.entries}

async def cured(client, rid, org):
    c, teams, tree = await real(client, rid, org)
    if tree is None: return c, teams, tree
    again = await client.get_listing(("orgs", org.login, "teams"))
    teams2 = await client.get_listing(("repositories", rid, "teams"))
    p2 = parents(again); ids = {e["id"] for e in teams2.entries}
    keep = Listing(tuple(e for e in teams.entries if e["id"] in ids), teams.complete)
    first = tuple(e if e["parent"] is None or p2.get(e["id"]) == e["parent"]["id"] else {**e, "parent": None} for e in tree.listing.entries)
    return c, keep, TeamTree(tree.org_id, Listing(first, tree.listing.complete))

@pytest.mark.parametrize("rate", [0.1, 0.3])
@pytest.mark.parametrize("page", [2])
async def test_walk(tmp_path, monkeypatch, rate, page):
    model = GitHubModel(); model.tree[ORG] = dict.fromkeys(IDS)
    remotes = await build(model, tmp_path); root = tmp_path / "m"; root.mkdir()
    t = OrgTransport(model); q = OrgTransport(model); t.page = q.page = page
    reg = Registry(); reg.register("github", github.factory)
    c = reg.get("github")(); s = source(t, remotes, root, token_settings(), Reads().reader()); sq = source(q, remotes, root, token_settings(), Reads().reader())
    out = Counter()
    from brain.connectors.github import repository_policy as rp
    from brain.connectors.github import repository_policy
    ref = ItemRef(f"repo/{ALPHA}", source_revision=repository_policy.revision(model.record(model.repos[ALPHA])))
    async def read(src):
        try: return set((await c.permissions(src, ref)).principal_strings())
        except ConnectorError: return set()
    print("quiet", await read(sq))
    for how in ("single", "both", "cured"):
        for seed in range(400):
            r = random.Random(seed)
            for _ in range(4): step(model, r)
            monkeypatch.setattr(er, "_listings", real); t.hook = None
            truth = [await read(sq)]; tr = [(list(model.repos[ALPHA].teams), {k: v for k, v in model.tree[ORG].items() if v})]
            async def hook(url):
                tr.append(url.split("com")[-1][:60])
                while r.random() < rate:
                    was = er._listings; monkeypatch.setattr(er, "_listings", real)
                    step(model, r); truth.append(await read(sq)); tr.append(("CHANGE", list(model.repos[ALPHA].teams), {k: v for k, v in model.tree[ORG].items() if v}))
                    monkeypatch.setattr(er, "_listings", was)
            t.hook = hook
            if how == "cured": monkeypatch.setattr(er, "_listings", cured)
            got = await read(s)
            if how == "both": got &= await read(s)
            if got - set().union(*truth): 
                out[how] += 1
                if how != "single": print("TRACE", how, seed, got - set().union(*truth), *tr, sep="\n   T ")
            if got: out[how + " known"] += 1
            t.hook = None
    print("WALK Hub", rate, page, dict(out))
