"""M11-3: the 20 tasks over the public corpus and the form of their marks. No service."""

from __future__ import annotations

import json
import re
import shutil
import zlib
from collections import Counter
from html import unescape
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from brain.evaluation.command_config import InvalidConfig, check_corpus, load_manifest
from brain.evaluation.tasks import Task, load_tasks
from tests.evaluation.personal_data import findings
from tests.evaluation.public_fakes import CORPUS, closed_part

TASKS = CORPUS.parent / "tasks"
MANIFEST = load_manifest(CORPUS / "manifest.toml")

# The language of the text each task seeks; every task not named here seeks English.
LANGUAGE = {
    "public-02": "sv",
    "public-03": "da",
    "public-04": "fi",
    "public-05": "no",
    "public-06": "no",
    "public-07": "no",
    "public-08": "no",
}


def _language(task: Task) -> str:
    return LANGUAGE.get(task.id, "en")


def _type(link: str) -> str:
    host = urlsplit(link).hostname or ""
    return {
        "github.com": "github",
        "jira.example.test": "jira",
        "wiki.example.test": "confluence",
        "docs.example.test": "web",
        "files.example.test": "files",
    }[host]


def _json(path: Path) -> dict[str, object]:
    record: dict[str, object] = json.loads(path.read_text(encoding="utf-8"))
    return record


def _pdf_text(path: Path) -> str:
    """The text the PDF shows: the strings of each ``TJ`` array of its streams, joined."""
    shown: list[str] = []
    for stream in re.split(rb"stream\r?\n", path.read_bytes())[1:]:
        try:
            content = zlib.decompressobj().decompress(stream).decode("cp1252", "replace")
        except zlib.error:
            continue
        for array in re.findall(r"\[((?:\((?:\\.|[^\\)])*\)|[^\]()])*)\]\s*TJ", content):
            text = "".join(re.findall(r"\(((?:\\.|[^\\)])*)\)", array))
            text = re.sub(r"\\([0-7]{3})", lambda m: bytes([int(m[1], 8)]).decode("cp1252"), text)
            shown.append(re.sub(r"\\(.)", r"\1", text))
    return " ".join(shown)


def _source(link: str) -> tuple[set[str], str]:
    """The titles and the text of the recorded item that ``link`` cites."""
    parts = urlsplit(link)
    kind = _type(link)
    if kind == "web":
        page = (CORPUS / "web" / f"{parts.path.strip('/')}.html").read_text(encoding="utf-8")
        titles = {unescape(t) for t in re.findall(r"<(?:title|h1)>(.*?)</(?:title|h1)>", page)}
        return titles, unescape(re.sub(r"<[^>]+>", " ", page))
    if kind == "files":
        path = CORPUS / "files" / parts.path.rsplit("/", 1)[1]
        return {path.name, path.stem}, _pdf_text(path)
    if kind == "confluence":
        page_record = _json(CORPUS / "confluence" / f"{parts.query.split('=')[1]}.json")
        return {str(page_record["title"])}, f"{page_record['title']} {page_record['body']}"
    if kind == "jira":
        issue = _json(CORPUS / "jira" / f"{parts.path.rsplit('/', 1)[1]}.json")
        comments = issue["comments"]
        assert isinstance(comments, dict)
        said = [comments[parts.query.split("=")[1]]] if parts.query else list(comments.values())
        text = " ".join([str(issue["summary"]), str(issue["description"]), *said])
        return {str(issue["summary"])}, text
    _, _, repository, what, rest = parts.path.split("/", 4)
    top = CORPUS / "github" / repository
    if what in ("issues", "pull"):
        thread = _json(top / "threads" / f"{rest}.json")
        comments = thread["comments"]
        assert isinstance(comments, list)
        return {str(thread["title"])}, " ".join(
            [str(thread["title"]), str(thread["body"]), *comments]
        )
    inside = rest.split("/", 1)[1]
    found = next(p for k in ("tree", "removed") if (p := top / k / inside).is_file())
    text = found.read_text(encoding="utf-8")
    titles = {found.name, inside}
    if found.name.endswith((".md", ".vm")):
        titles |= set(re.findall(r"^#\s+(.+?)\s*$", text, flags=re.MULTILINE)[:1])
    return titles, text


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"\w+", text.casefold()) if len(w) >= 6}


TASK_SET = load_tasks(TASKS)
ALL = TASK_SET.tasks
CLOSED = closed_part(MANIFEST.links)


def test_the_tasks_load_against_the_corpus() -> None:
    assert len(ALL) == 20
    check_corpus(MANIFEST, TASK_SET)
    assert TASK_SET.corpus == "public-resolver"
    assert all(t.origin == "public-corpus" for t in ALL)


def test_a_link_changed_by_a_letter_is_refused(tmp_path: Path) -> None:
    copy = Path(shutil.copytree(TASKS, tmp_path / "tasks"))
    first = copy / "public-01.toml"
    link = ALL[0].essential[0].link
    first.write_text(first.read_text(encoding="utf-8").replace(link, link + "x"), encoding="utf-8")
    with pytest.raises(InvalidConfig):
        check_corpus(MANIFEST, load_tasks(copy))


def test_the_spread_of_the_tasks() -> None:
    types = {t.id: {e.source_type for e in t.essential} for t in ALL}
    needing = Counter(kind for found in types.values() for kind in found)
    assert set(needing) == {"web", "files", "github", "confluence", "jira"}
    assert min(needing.values()) >= 3, needing
    assert sum(len(found) >= 2 for found in types.values()) >= 8
    assert all(2 <= len(t.queries) <= 3 and not any(q.filters for q in t.queries) for t in ALL)
    assert {_language(t) for t in ALL if t.essential} == {"en", "sv", "da", "fi", "no"}
    csv = [t for t in ALL if any("/apache/commons-csv/" in e.link for e in t.essential)]
    assert len(csv) >= 2
    assert sum(t.caller == "intern" and bool(t.forbidden) for t in ALL) >= 4
    assert sum(not t.essential for t in ALL) <= 2
    assert {t.caller for t in ALL} == {"planner", "intern"}


def test_the_essential_sources_are_in_the_task_s_language() -> None:
    for task in ALL:
        language = _language(task)
        for mark in task.essential:
            folder = urlsplit(mark.link).path.split("/")[1]
            if language == "no":
                assert mark.source_type == "files", task.id
            elif language == "en":
                assert mark.source_type != "files", task.id
                assert mark.source_type != "web" or folder == "en", task.id
            else:
                assert (mark.source_type, folder) == ("web", language), task.id


def test_each_query_has_a_word_of_a_source_in_its_language() -> None:
    for task in ALL:
        # A task whose answer is nothing is checked against what is kept from its caller.
        links = [e.link for e in task.essential] or [f.link for f in task.forbidden]
        held = set().union(*(_words(_source(link)[1]) for link in links))
        for query in task.queries:
            assert _words(query.text) & held, (task.id, query.index)


def test_the_closed_part_is_no_answer_and_holds_every_forbidden_link() -> None:
    assert CLOSED
    for task in ALL:
        if task.caller == "intern":
            assert not {e.link for e in task.essential} & CLOSED, task.id
        else:
            assert not task.forbidden, task.id
        assert {f.link for f in task.forbidden} <= CLOSED, task.id


def test_each_mark_has_the_type_of_its_link() -> None:
    for task in ALL:
        for mark in task.essential:
            assert mark.source_type == _type(mark.link), (task.id, mark.link)


def test_no_query_is_the_title_of_an_essential_source() -> None:
    for task in ALL:
        titles = {t.strip().casefold() for e in task.essential for t in _source(e.link)[0]}
        for query in task.queries:
            assert query.text.strip().casefold() not in titles, (task.id, query.index)


def test_no_work_item_gives_a_source_away() -> None:
    paths = set()
    for link in MANIFEST.links:
        _, blob, rest = link.partition("/blob/")
        if blob:
            inside = rest.partition("/")[2]
            paths |= {inside, inside.rsplit("/", 1)[-1]}
    paths |= {urlsplit(link).path.rsplit("/", 1)[-1] for link in MANIFEST.links if ".pdf" in link}
    for task in ALL:
        assert not re.search(r"https?://|\b[A-Z]{2,}-\d+\b|pageId", task.work_item), task.id
        held = [
            p for p in paths if re.search(rf"(?<![\w-]){re.escape(p)}(?![\w-])", task.work_item)
        ]
        assert not held, (task.id, held)


def test_each_mark_has_the_marker_s_label_and_a_note() -> None:
    for task in ALL:
        assert len(task.essential) <= 6, task.id
        assert task.essential or task.forbidden, task.id
        for mark in task.essential:
            assert mark.marked_by == "agent-marker-a", task.id
            assert (mark.note or "").strip(), (task.id, mark.link)


def test_no_person_and_no_secret_in_a_task() -> None:
    for path in sorted(TASKS.glob("*.toml")):
        assert findings(path.read_text(encoding="utf-8")) == [], path.name
