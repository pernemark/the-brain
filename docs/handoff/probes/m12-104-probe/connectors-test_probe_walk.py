from __future__ import annotations
import random, copy
import pytest
from brain.core.connector_api import CheckedConnector, ConnectorError, ItemRef, Registry
pytestmark = pytest.mark.anyio
RATE = 0.12

class Conf:
    items = ("1003", "att2001", "1005")
    def __init__(self):
        from brain.connectors.confluence.connector import ConfluenceConnector
        from tests.connectors.confluence import model as m, server as s
        self.model = m.small_site(); self.reads = m.SiteReads(lambda: s.NOW); self.reads.users = []
        self.reads.groups = {"ALPHA": ["devs"]}
        self.t = m.live(self.model); self.quiet = m.live(self.model)
        reg = Registry(); reg.register("confluence", lambda: ConfluenceConnector(self.reads, lambda: s.NOW))
        self.c = reg.get("confluence")(); self.s = s
        real = self.reads.space_grants; self.before = None
        outer = self
        async def sg(source, key):
            if outer.before and outer.busy: await outer.before("")
            return await real(source, key)
        self.reads.space_grants = sg; self.busy = False
    def step(self, r):
        # close one level, then open another: what an administrator does
        lv = ["1001", "1002", "1003", "1005", "SPACE"]; a, b = r.sample(lv, 2)
        def put(n, gs):
            if n == "SPACE": self.reads.groups["ALPHA"] = gs
            elif gs == ["devs"]: self.model.restrict(n, groups=gs)
            else: self.model.unrestrict(n)
        put(a, ["devs"]); put(b, ["devs", "staff"])
    def step_old(self, r):
        n = r.choice(["1001", "1002", "1003", "1005", "SPACE", "SPACE", "MOVE"])
        gs = r.choice([["devs"], ["staff"], ["leads"], ["devs", "staff"]])
        if n == "SPACE": self.reads.groups["ALPHA"] = gs
        elif n == "MOVE": self.model.move("1003", parent=r.choice(["1002", "1005"]))
        elif r.random() < .5: self.model.unrestrict(n)
        else: self.model.restrict(n, groups=gs)
    async def read(self, item, hook):
        t = self.t if hook else self.quiet
        t.hook = hook; self.before = hook; was, self.busy = self.busy, hook is not None
        try:
            f = await self.c.permissions(self.s.source(t, *self.model.configured), ItemRef(item))
            return {p.value for p in f.principals}
        except ConnectorError: return set()
        finally: self.busy = was

class Jira:
    items = ("20005", "comment:30005", "20004")
    def __init__(self):
        from brain.connectors.jira.connector import JiraConnector
        from tests.connectors.jira import site as m, server as s
        import datetime as d
        now = d.datetime(2026, 3, 1, 12, tzinfo=d.UTC)
        self.model = m.small_site(lambda: now); self.model.projects["10000"].users.clear(); self.model.level_users.clear()
        self.t, self.quiet = m.live(self.model), m.live(self.model)
        reads = m.SiteReads(self.model, lambda: now)
        reg = Registry(); reg.register("jira", lambda: JiraConnector(reads, lambda: now))
        self.c = reg.get("jira")(); self.s = s
    def step(self, r):
        m = self.model; P = m.projects["10000"]
        def put(n, gs):
            if n == 0: P.groups[:] = gs; P.role_groups[:] = ["devs"]
            elif n == 1: m.issues["20005"].level = None if len(gs) > 1 else "100"; m.level_groups[:] = ["devs"]
            elif n == 2: m.issues["20004"].level = None if len(gs) > 1 else "100"
            else: m.issues["20005"].comments["30005"].visibility = None if len(gs) > 1 else ("group", "devs")
        a, b = r.sample([0, 0, 1, 2, 3], 2)
        if a == b: b = 1
        put(a, ["devs"]); put(b, ["devs", "staff"])
    def step_old(self, r):
        m = self.model; P = m.projects["10000"]; G = ["devs", "staff", "testers", "leads"]
        k = r.randrange(5); g = r.sample(G, r.choice([1, 2]))
        if k == 0: P.groups[:] = g
        elif k == 1: P.role_groups[:] = g
        elif k == 2: m.level_groups[:] = g
        elif k == 3:
            i = r.choice(["20005", "20004"]); m.issues[i].level = None if m.issues[i].level else "100"
        else: m.issues["20005"].comments["30005"].visibility = r.choice([None, ("group", g[0]), ("role", "Developers")])
    async def read(self, item, hook):
        t = self.t if hook else self.quiet; t.hook = hook
        path = {"20005": "ALPHA/ALPHA-5", "20004": "ALPHA/ALPHA-4", "comment:30005": "ALPHA/ALPHA-5/comment-30005"}[item]
        try: return self.s.values(await self.c.permissions(self.s.source(t, *self.model.configured), ItemRef(item, path)))
        except ConnectorError: return set()

class Hub:
    items = ("1001",)
    def __init__(self):
        from tests.connectors.github.org_fake import GitHubModel, OrgTransport, ORG, ALPHA
        self.model = GitHubModel(); self.org, self.alpha = ORG, ALPHA
        self.model.tree[ORG] = {n: None for n in (10, 20, 30, 40, 50)}
        self.t, self.quiet = OrgTransport(self.model), OrgTransport(self.model)
        self.t.page = self.quiet.page = 2
    def step(self, r):
        repo = self.model.repos[self.alpha]; tree = self.model.tree[self.org]
        k = r.randrange(3)
        if k == 0: repo.teams = r.sample([10, 20, 30], r.choice([0, 1, 2]))
        elif k == 1: repo.collaborators = r.sample([7, 8, 9], 2)
        else:
            a, b = r.choice([(20, 10), (30, 20), (40, 30), (50, 40), (40, 10), (50, 20)]); tree[a] = None if tree[a] else b
    async def facts(self, hook):
        from tests.connectors.github import probe_client
        return await probe_client.read(self, hook)

async def one(site, item, seed, doubles, out):
    r = random.Random(seed)
    for _ in range(6): site.step(r)
    truth = [await site.read(item, None)]
    armed = [True]
    async def hook(url):
        while armed[0] and r.random() < RATE:
            site.step(r); truth.append(await site.read(item, None))
    first = await site.read(item, hook)
    allowed = set().union(*truth)
    if first - allowed: out["single"] += 1
    second = await site.read(item, hook)
    both = first & second
    allowed = set().union(*truth)
    if both - allowed: out["double"] += 1
    if first: out["known"] += 1
    if both: out["both known"] += 1
    out["n"] += 1; out["changes"] += len(truth) - 1

@pytest.mark.parametrize("rate", [0.1, 0.3])
@pytest.mark.parametrize("kind", [Conf, Jira])
async def test_walk(kind, rate, monkeypatch):
    global RATE
    RATE = rate
    from collections import Counter
    out = Counter()
    for seed in range(700):
        site = kind()
        await one(site, site.items[seed % len(site.items)], seed, True, out)
    print("WALK", kind.__name__, rate, dict(out))
