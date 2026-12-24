"""M12-35: a pull request is judged by the strictest item it touches. `gh` is a fake in memory."""

import base64
import subprocess

import ghstate
import merge_gate
import pytest
from agentlib import Config, Item, Role
from ghstate import State
from schedule import plan
from touched import MAX_TOML_BYTES, WORK_ITEMS, judge

HEAD, OTHER_HEAD, BASE = "a" * 40, "b" * 40, "e" * 40
GREEN = {"ci": "success", "pr-title": "success"}
BRANCHES = (
    "m12-32-work-files",
    "m12-32-work-files-2",
    "m12-32-work-file",
    "m12-32-memory-amendment-work-files",
    "m12-32-content-check",
)
TITLES = ("docs(work): x", "feat(core): x")


def config() -> Config:
    items = {
        "M12-32": Item("M12-32", "core", "bucket", issue=504),
        "M12-33": Item("M12-33", "operations", "lock", issue=505),
        "M12-36": Item("M12-36", "operations", "roles", security_critical=True, issue=512),
    }
    roles = {
        "developer": Role("sonnet", 3, "opus"),
        "reviewer": Role("sonnet", 2, "haiku"),  # a tier of its own, to see which one is asked
        "security-reviewer": Role("opus"),
        "architect": Role("opus"),
    }
    lanes = {"core": ("src/brain/core/",), "operations": ("src/brain/operations/",)}
    return Config(("M12",), roles, lanes, (), (), (), items)


def entry(key, issue, flag=False, title="t", extra=""):
    flagged = "security_critical = true\n" if flag else ""
    return f'[[item]]\nkey = "{key}"\nissue = {issue}\nlane = "core"\ntitle = "{title}"\n{flagged}{extra}'


E32, E33, E36 = entry("M12-32", 504), entry("M12-33", 505), entry("M12-36", 512, True)
BEFORE = E32 + E33 + E36


def change(name, status="modified", previous=None):
    found = {"filename": name, "status": status}
    if previous:
        found["previous_filename"] = previous
    return found


class Fake:
    """The REST calls the gate and the scheduler make for one open pull request."""

    def __init__(self, files, branch="m12-32-work-files", title="docs(work): x", head_toml=BEFORE,
                 base_toml=BEFORE, comments=(), body="Part of #504", count=None, heads=(HEAD,), broken=()):
        self.files, self.branch, self.title, self.body = list(files), branch, title, body
        self.toml = {HEAD: head_toml, BASE: base_toml}
        self.comments = [{"body": c, "user": {"login": "me"}} for c in comments]
        self.count, self.heads, self.broken = count, list(heads), broken
        self.paths: list[str] = []

    def __call__(self, path, *args):
        self.paths.append(path)
        if any(part in path for part in self.broken):
            raise subprocess.CalledProcessError(1, "gh")
        if path.endswith("/pulls/7"):
            sha = self.heads.pop(0) if len(self.heads) > 1 else self.heads[0]
            return {"number": 7, "head": {"sha": sha, "ref": self.branch}, "base": {"ref": "main"},
                    "state": "open", "body": self.body, "title": self.title,
                    "changed_files": len(self.files) if self.count is None else self.count}
        if "/pulls/7/files" in path:
            page = int(path.rsplit("page=", 1)[1])
            return self.files[(page - 1) * 100 : page * 100]
        if "/issues/7/comments" in path:
            return self.comments
        if "/pulls/7/reviews" in path or "state=closed" in path or "/branches" in path:
            return []
        if "state=open" in path:
            return [{"number": 7}]
        if "/check-runs" in path:
            return {"check_runs": [{"id": i, "name": n, "status": "completed", "conclusion": c,
                                    "app": {"slug": "github-actions"}} for i, (n, c) in enumerate(GREEN.items())]}
        if "/compare/" in path:
            assert f"main...{HEAD}" in path
            return {"merge_base_commit": {"sha": BASE}}
        if "/contents/" in path:
            text = self.toml[path.split("ref=")[1]]
            if text is None:
                raise subprocess.CalledProcessError(1, "gh")
            raw = text.encode()
            return {"type": "file", "encoding": "base64", "size": len(raw),
                    "content": base64.encodebytes(raw).decode()}
        raise AssertionError(path)


def load(monkeypatch, fake):
    monkeypatch.setattr(ghstate, "gh", fake)
    return ghstate.load_pr("o/r", 7)


def judged(monkeypatch, files, **kw):
    pr = load(monkeypatch, Fake(files, **kw))
    return pr, judge(config(), pr)


def schedule(monkeypatch, files, **kw) -> list[str]:
    monkeypatch.setattr(ghstate, "gh", Fake(files, **kw))
    monkeypatch.setattr(ghstate, "prepared_keys", lambda: set())
    monkeypatch.setattr(ghstate, "docs_item_keys", lambda: frozenset())
    out = plan(config(), State(open_prs=[ghstate.load_pr("o/r", 7)]))
    return [line for line in out if "PR#7" in line]


def gate(monkeypatch, capsys, files, **kw) -> tuple[int, str]:
    monkeypatch.setattr(ghstate, "gh", Fake(files, **kw))
    monkeypatch.setattr(ghstate, "docs_item_keys", lambda: frozenset())
    monkeypatch.setattr(merge_gate, "load", config)
    code = merge_gate.main(["7", "--repo", "o/r"])
    return code, capsys.readouterr().out


def passes(model_of_agent, security=False):
    found = [f"Agent review ({model_of_agent}): PASS {HEAD}", f"Architect review (opus): PASS {HEAD}"]
    return found + ([f"Security review (opus): PASS {HEAD}"] if security else [])


# Criterion 1: two keys in the branch name, in both orders.
@pytest.mark.parametrize("branch", ["m12-32-m12-36-work-files", "m12-36-m12-32-work-files"])
def test_every_key_of_a_work_files_branch_counts(monkeypatch, capsys, branch):
    code, out = gate(monkeypatch, capsys, [], branch=branch, comments=passes("sonnet"))
    assert code == 1 and "no `Security review (opus)" in out and "no `Agent review (haiku)" in out
    lines = schedule(monkeypatch, [], branch=branch)
    assert any(line.startswith("security-review PR#7") and line.endswith("model=opus") for line in lines)
    assert any(line.startswith("review PR#7") and line.endswith("model=haiku") for line in lines)
    assert gate(monkeypatch, capsys, [], branch=branch, comments=passes("haiku", True))[0] == 0


# Criterion 2: a first key that only the head knows.
@pytest.mark.parametrize("flag", [True, False])
def test_a_first_key_that_only_the_head_knows(monkeypatch, capsys, flag):
    kw = {"branch": "m12-99-work-files", "body": "Part of #600",
          "head_toml": BEFORE + entry("M12-99", 600, flag)}
    files = [change(WORK_ITEMS), change("docs/work/M12-99.md", "added")]
    model = "haiku" if flag else "sonnet"
    lines = schedule(monkeypatch, files, **kw)
    assert any(line.startswith("review PR#7 M12-99") and line.endswith(f"model={model}") for line in lines)
    assert any(line.startswith("security-review") for line in lines) is flag
    code, out = gate(monkeypatch, capsys, files, comments=passes(model, flag), **kw)
    assert code == 0, out
    assert "warning" not in out
    # its issue is the head's: closing another one blocks
    assert gate(monkeypatch, capsys, files, comments=passes(model, flag), **{**kw, "body": "Closes #512"})[0] == 1


# Amendment: an item is on `main` before its code. Every review is there, and it still does not merge.
NOT_DOCUMENTS = {
    "code": ([change("src/brain/x.py")], {}),
    "renamed out of src": ([change("docs/x.md", "renamed", "src/brain/x.py")], {}),
    "incomplete list": ([change("docs/a.md")], {"count": 9}),
    "unreadable list": ([], {"broken": ("/pulls/7/files",)}),
    "look-alike prefix": ([change("docs-x/a.py")], {}),
    "dot dot": ([change("docs/../src/brain/x.py")], {}),
    "other test directory": ([change("scripts/agents/tests.py")], {}),
}


@pytest.mark.parametrize("title", TITLES)
@pytest.mark.parametrize("branch", ["m12-99-work-files", "m12-99-x"])
@pytest.mark.parametrize("flag", [True, False])
@pytest.mark.parametrize("name", NOT_DOCUMENTS)
def test_a_new_own_key_never_merges_with_anything_but_documents(monkeypatch, capsys, name, flag, branch, title):
    files, extra = NOT_DOCUMENTS[name]
    listed = [] if "broken" in extra else [change(WORK_ITEMS)]
    kw = {"branch": branch, "title": title, "body": "Part of #600", "comments": passes("sonnet", True)
          + passes("haiku", True), "head_toml": BEFORE + entry("M12-99", 600, flag), **extra}
    if "count" in kw:
        kw["count"] = 9
    code, out = gate(monkeypatch, capsys, [*listed, *files], **kw)
    assert code == 1
    if "broken" not in extra:
        assert "M12-99 is not an item on main" in out and "no `" not in out
    assert not any(line.startswith("merge") for line in schedule(monkeypatch, [*listed, *files], **kw))


def test_a_new_own_key_is_blocked_by_that_rule_when_the_list_cannot_be_read(monkeypatch):
    _, result = judged(monkeypatch, [], branch="m12-99-x", broken=("/pulls/7/files",))
    assert any("not an item on main" in b for b in result.blockers)


def toml_case(head, base=BEFORE):
    return [change(WORK_ITEMS)], {"head_toml": head, "base_toml": base}


def work_file_cases(key):
    path = f"docs/work/{key}.md"
    return {
        "work file changed": ([change(path)], {}),
        "work file added": ([change(path, "added")], {}),
        "work file removed": ([change(path, "removed")], {}),
        "work file renamed away": ([change("docs/old.md", "renamed", path)], {}),
        "work file renamed to": ([change(path, "renamed", "docs/old.md")], {}),
    }


# Criterion 3. Each value: the changed files and what the two TOMLs hold.
FLAGGED_CASES = {
    **work_file_cases("M12-36"),
    "flag removed": toml_case(E32 + E33 + entry("M12-36", 512)),
    "other field changed": toml_case(E32 + E33 + entry("M12-36", 512, True, "new")),
    "flagged item added": toml_case(BEFORE + entry("M12-99", 600, True)),
    "flagged entry removed": toml_case(E32 + E33),
}
UNFLAGGED_CASES = {
    **work_file_cases("M12-33"),
    "other field changed": toml_case(E32 + entry("M12-33", 505, title="new") + E36),
    "unflagged item added": toml_case(BEFORE + entry("M12-99", 600)),
    "unflagged entry removed": toml_case(E32 + E36),
}


@pytest.mark.parametrize("title", TITLES)
@pytest.mark.parametrize("branch", BRANCHES)
@pytest.mark.parametrize("flagged,name", [(True, n) for n in FLAGGED_CASES] + [(False, n) for n in UNFLAGGED_CASES])
def test_what_is_touched_decides_whatever_the_branch_and_title(monkeypatch, flagged, name, branch, title):
    files, kw = (FLAGGED_CASES if flagged else UNFLAGGED_CASES)[name]
    _, result = judged(monkeypatch, files, branch=branch, title=title, **kw)
    assert result.security_critical is flagged, result.reasons
    assert not result.blockers


# Criterion 4: the head never lowers, may raise; every doubt is strict.
def test_the_head_cannot_lower_and_can_raise_a_flag(monkeypatch):
    files, kw = toml_case(E32 + E33 + entry("M12-36", 512), base=E32 + E33 + entry("M12-36", 512))
    assert judged(monkeypatch, [*files, change("docs/work/M12-36.md")], **kw)[1].security_critical
    files, kw = toml_case(E32 + entry("M12-33", 505, True) + E36)
    assert judged(monkeypatch, files, **kw)[1].security_critical


def test_an_entry_changed_on_main_after_the_merge_base_is_not_the_pull_requests(monkeypatch):
    old = E32 + E33 + entry("M12-36", 512, True, "before main changed it")
    _, result = judged(monkeypatch, [change(WORK_ITEMS)], head_toml=old, base_toml=old)
    assert not result.security_critical, result.reasons


BAD_TOML = {
    "missing": None,
    "too big": BEFORE + "#" * MAX_TOML_BYTES,
    "not toml": "[[item",
    "no items": "",
    "another table": BEFORE + "[other]\n",
    "item is no list": 'item = "x"\n',
    "item is no table": "item = [1]\n",
    "no key": "[[item]]\nissue = 1\n",
    "bad key": entry("M12-36\\n", 512),
    "key twice": BEFORE + entry("M12-32", 900),
    "issue twice": BEFORE + entry("M12-98", 504),
    "issue is a bool": E32 + entry("M12-98", "true"),
    "flag is no bool": E32 + entry("M12-98", 600, extra="security_critical = 1\n"),
    "too deeply nested": BEFORE + "x = " + "[" * 5000 + "]" * 5000 + "\n",
}


@pytest.mark.parametrize("side", ["head_toml", "base_toml"])
@pytest.mark.parametrize("name", BAD_TOML)
def test_a_work_items_file_that_cannot_be_judged_is_strict(monkeypatch, capsys, name, side):
    _, result = judged(monkeypatch, [change(WORK_ITEMS)], **{side: BAD_TOML[name]})
    assert result.security_critical and any(WORK_ITEMS in r for r in result.reasons)
    code, out = gate(monkeypatch, capsys, [change(WORK_ITEMS)], comments=passes("sonnet"), **{side: BAD_TOML[name]})
    assert code == 1 and f"security-critical: {WORK_ITEMS} at" in out


@pytest.mark.parametrize("files,kw", [
    ([change("docs/a.md")], {"count": 2}),
    ([change("docs/a.md")], {"count": 0}),
    ([change("docs/a.md"), change("docs/a.md")], {}),  # one file twice hides a missing one
    ([change(f"docs/{i}.md") for i in range(3000)], {"count": 3200}),
    ([change("docs/a.md")], {"broken": ("/pulls/7/files",)}),
    ([change("docs/new.md", "renamed")], {}),
    ([{"status": "modified"}], {}),
    ([change("docs/work/M13-plan.md")], {}),
    ([change("docs/work/M12-99.md")], {}),
    ([change("docs/work/sub/M12-32.md")], {}),
    ([change("docs/work/m12-32.md")], {}),
    ([change("docs/plan.md", "renamed", "docs/work/notes.txt")], {}),
    ([change("scripts/agents/merge_gate.py")], {}),
    ([change("docs/x.md", "renamed", "src/brain/x.py")], {}),
    ([change("src/brain/x.py")], {"branch": "m12-32-other", "title": "docs: x"}),
    ([change("src/brain/x.py")], {"branch": "m12-32-some-work-files", "title": "x"}),
], ids=str)
def test_every_doubt_is_security_critical(monkeypatch, capsys, files, kw):
    _, result = judged(monkeypatch, files, **kw)
    assert result.security_critical and result.reasons
    code, out = gate(monkeypatch, capsys, files, comments=passes("sonnet"), **kw)
    assert code == 1 and "security-critical: " in out and "no `Security review" in out


@pytest.mark.parametrize("files", [
    [change("docs/work/README.md")],
    [change("docs/x.md"), change("scripts/agents/tests/test_config.py"), change(WORK_ITEMS)],
    [change(f"docs/{i}.md") for i in range(250)],
])
def test_an_ordinary_documentation_pull_request_is_not_security_critical(monkeypatch, files):
    _, result = judged(monkeypatch, files)
    assert not result.security_critical, result.reasons


def test_a_key_that_nobody_knows_blocks(monkeypatch, capsys):
    kw = {"branch": "m12-99-work-files", "body": "Part of #1"}
    for files in ([], [change(WORK_ITEMS)]):
        code, out = gate(monkeypatch, capsys, files, comments=passes("haiku", True), **kw)
        assert code == 1 and "no such work item in agents/work-items.toml: M12-99" in out
        assert schedule(monkeypatch, files, **kw) == ["wait PR#7: branch `m12-99-work-files` matches no work item"]
    # a second key of the branch that nobody knows: reviews are asked for, but it never merges
    kw = {"branch": "m12-32-m12-99-work-files", "comments": passes("sonnet", True)}
    assert gate(monkeypatch, capsys, [], **kw)[0] == 1
    lines = schedule(monkeypatch, [], **kw)
    assert not any(line.startswith("merge") for line in lines)


def test_a_path_cannot_forge_a_line_of_the_report(monkeypatch, capsys):
    _, out = gate(monkeypatch, capsys, [change("docs/work/x\ngate open")])
    assert "\ngate open" not in out


# Criterion 5: as today.
@pytest.mark.parametrize("key,flag,model", [("M12-32", False, "sonnet"), ("M12-36", True, "haiku")])
def test_an_implementation_pull_request_is_judged_by_its_own_item(monkeypatch, capsys, key, flag, model):
    issue = config().items[key].issue
    changed = BEFORE.replace(f'issue = {issue}\nlane = "core"', f'issue = {issue}\nlane = "operations"')
    files = [change("src/brain/x.py"), change(f"docs/work/{key}.md"), change(WORK_ITEMS)]
    kw = {"branch": f"{key.lower()}-impl", "title": "feat(core): x", "head_toml": changed, "body": f"Closes #{issue}"}
    _, result = judged(monkeypatch, files, **kw)
    assert (result.security_critical, result.issue, result.blockers) == (flag, issue, ())
    assert gate(monkeypatch, capsys, files, comments=passes(model, flag), **kw)[0] == 0
    lines = schedule(monkeypatch, files, comments=passes(model, flag), **kw)
    assert lines == [f"merge PR#7 {key} sha={HEAD}"]


def test_a_flagged_item_stays_flagged_when_it_also_touches_an_unflagged_one(monkeypatch):
    files = [change("docs/work/M12-33.md"), change("src/brain/x.py")]
    _, result = judged(monkeypatch, files, branch="m12-36-roles", title="feat: x")
    assert result.security_critical


def test_the_work_items_are_read_only_when_listed(monkeypatch):
    fake = Fake([change("src/brain/x.py")], branch="m12-32-x", title="feat: x")
    load(monkeypatch, fake)
    assert not any("/contents/" in p or "/compare/" in p for p in fake.paths)


# Criterion 6.
def test_the_work_items_are_read_at_the_reviewed_commit_and_a_moved_head_blocks(monkeypatch, capsys):
    fake = Fake([change(WORK_ITEMS)])
    load(monkeypatch, fake)
    assert sorted(p.split("ref=")[1] for p in fake.paths if "/contents/" in p) == sorted([HEAD, BASE])
    kw = {"heads": (HEAD, OTHER_HEAD), "comments": passes("sonnet", True)}
    code, out = gate(monkeypatch, capsys, [], **kw)
    assert code == 1 and "the head moved" in out
    assert schedule(monkeypatch, [], **kw) == [f"wait PR#7 M12-32 sha={HEAD} head moved while reading"]


@pytest.mark.parametrize("broken", ["/contents/", "/compare/"])
def test_a_read_that_fails_is_strict(monkeypatch, broken):
    _, result = judged(monkeypatch, [change(WORK_ITEMS)], broken=(broken,))
    assert result.security_critical


def test_a_second_read_that_fails_blocks(monkeypatch):
    fake = Fake([])
    reads = []

    def once(path, *args):
        if path.endswith("/pulls/7"):
            reads.append(path)
            if len(reads) > 1:
                raise subprocess.CalledProcessError(1, "gh")
        return fake(path, *args)

    monkeypatch.setattr(ghstate, "gh", once)
    result = judge(config(), ghstate.load_pr("o/r", 7))
    assert result.security_critical and result.blockers


@pytest.mark.parametrize("answer", [{"type": "submodule"}, {"encoding": "none"}, {"size": MAX_TOML_BYTES + 1}])
def test_a_contents_answer_that_is_not_a_small_file_is_not_used(monkeypatch, answer):
    good = {"type": "file", "encoding": "base64", "size": 1, "content": base64.b64encode(BEFORE.encode()).decode()}
    monkeypatch.setattr(ghstate, "gh", lambda *_: {**good, **answer})
    assert ghstate.toml_at("o/r", HEAD) is None


def test_a_pull_request_whose_changes_were_not_read_is_strict():
    from reviews import PR

    assert judge(config(), PR(7, HEAD, "m12-32-x", key="M12-32")).security_critical
