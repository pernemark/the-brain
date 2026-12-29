"""M11-2, criteria 1 and 2: every file of the public corpus is accounted for, and no person's
address, account id, avatar or credential is in one. No service and no network."""

from __future__ import annotations

import hashlib
import shutil
import tomllib
import zlib
from pathlib import Path

import pytest

from brain.evaluation.command_config import load_manifest
from tests.evaluation.personal_data import findings
from tests.evaluation.public_fakes import CORPUS, WEB

OWN = {"README.md", "access.toml", "manifest.toml", "SOURCES.toml"}
PART_KEYS = {
    "name",
    "directory",
    "address",
    "version",
    "rule",
    "recorded",
    "licence",
    "attribution",
    "changed",
}


def _data(corpus: Path) -> set[str]:
    names = (p.relative_to(corpus).as_posix() for p in corpus.rglob("*") if p.is_file())
    return set(names) - OWN


def problems(corpus: Path) -> list[str]:
    """Where the directory and ``SOURCES.toml`` differ."""
    account = tomllib.loads((corpus / "SOURCES.toml").read_text(encoding="utf-8"))
    parts = {part["name"]: part for part in account["part"]}
    listed = {entry["path"]: entry for entry in account["file"]}
    found = [
        f"a part twice: {n}" for n in parts if [p["name"] for p in account["part"]].count(n) > 1
    ]
    for name, part in parts.items():
        blank = sorted(k for k in PART_KEYS if not str(part.get(k, "")).strip())
        if blank or set(part) != PART_KEYS:
            found.append(f"part {name} lacks or adds: {blank or sorted(set(part) ^ PART_KEYS)}")
        if not any(entry["part"] == name for entry in listed.values()):
            found.append(f"a part without a file: {name}")
    if len(listed) != len(account["file"]):
        found.append("a file listed twice")
    there = _data(corpus)
    found += [f"not listed: {path}" for path in sorted(there - set(listed))]
    found += [f"missing: {path}" for path in sorted(set(listed) - there)]
    for path, entry in sorted(listed.items()):
        of = parts.get(entry["part"])
        if of is None or not path.startswith(of["directory"] + "/"):
            found.append(f"of no part: {path}")
        if path in there:
            data = (corpus / path).read_bytes()
            if len(data) != entry["bytes"] or hashlib.sha256(data).hexdigest() != entry["sha256"]:
                found.append(f"changed: {path}")
    return found


def test_each_file_is_accounted_for() -> None:
    assert problems(CORPUS) == []
    sizes = [p.stat().st_size for p in CORPUS.rglob("*") if p.is_file()]
    assert max(sizes) <= 1024 * 1024
    assert sum(sizes) <= 10 * 1024 * 1024


def _more(corpus: Path) -> None:
    (corpus / "jira" / "MRESOLVER-999.json").write_text("{}", encoding="utf-8")


def _less(corpus: Path) -> None:
    next((corpus / "web").rglob("*.html")).unlink()


def _no_licence(corpus: Path) -> None:
    path = corpus / "SOURCES.toml"
    lines = path.read_text(encoding="utf-8").split("\n")
    lines.remove(next(line for line in lines if line.startswith("licence = ")))
    path.write_text("\n".join(lines), encoding="utf-8")


def _edited(corpus: Path) -> None:
    path = next((corpus / "confluence").iterdir())
    path.write_bytes(path.read_bytes() + b"\n")


@pytest.mark.parametrize("spoil", [_more, _less, _no_licence, _edited])
def test_a_difference_is_found(tmp_path: Path, spoil: object) -> None:
    corpus = tmp_path / "public"
    shutil.copytree(CORPUS, corpus)
    assert callable(spoil)
    spoil(corpus)
    assert problems(corpus)


def _link_of(path: str) -> str | None:
    """The end of the link that cites the record file ``path``, made-up hosts and all."""
    directory, _, rest = path.partition("/")
    stem = rest.rpartition("/")[2].rpartition(".")[0]
    if directory == "web":
        return f"{WEB}/{rest.removesuffix('.html')}"
    if directory == "files":
        return f"/share/{rest}"
    if directory == "confluence":
        return f"pageId={stem}"
    if directory == "jira":
        return f"/browse/{stem}"
    repository, kind, inside = rest.split("/", 2)
    if kind == "tree":
        return f"/{repository}/blob/COMMIT/{inside}"
    if kind == "threads":
        return f"/{repository}/(issues|pull)/{stem}"
    return f"/{repository}/blob/COMMIT/{inside}"  # the removed file, still there at the replay


def test_the_manifest_and_the_directory_name_the_same_items() -> None:
    manifest = load_manifest(CORPUS / "manifest.toml")
    assert (manifest.corpus, manifest.origin) == ("public-resolver", "public-corpus")
    shortened = set()
    for link in manifest.links:
        head, blob, rest = link.partition("/blob/")
        if blob:
            link = f"{head}/blob/COMMIT/{rest.partition('/')[2]}"
        shortened.add(link.split("?focusedCommentId=")[0])
    used = set()
    for path in sorted(_data(CORPUS)):
        end = _link_of(path)
        assert end is not None
        ends = [end.replace("(issues|pull)", kind) for kind in ("issues", "pull")]
        matching = {link for link in shortened if link.endswith(tuple(ends))}
        assert matching, f"not in the manifest: {path}"
        used |= matching
    # What no one file holds: the repositories, the replay's commits and the web site's index.
    others = sorted(shortened - used)
    assert [link for link in others if "/commit/" not in link] == [
        f"{WEB}/",
        "https://github.com/apache/commons-csv",
        "https://github.com/apache/maven-resolver",
    ]
    assert sum("/commit/" in link for link in others) == 2
    assert 250 <= len(manifest.links) <= 400


def _texts(path: Path) -> list[str]:
    data = path.read_bytes()
    texts = [data.decode("utf-8", "replace")]
    if path.suffix == ".pdf":  # the compressed streams; the text as read is checked end to end
        for stream in data.split(b"stream\n")[1:]:
            try:
                texts.append(zlib.decompressobj().decompress(stream).decode("latin-1"))
            except zlib.error:
                continue
    return texts


def test_no_person_and_no_secret_in_a_file() -> None:
    found = {
        path.relative_to(CORPUS).as_posix(): hits
        for path in sorted(CORPUS.rglob("*"))
        if path.is_file() and path.name != "SOURCES.toml"
        if (hits := [hit for text in _texts(path) for hit in findings(text)])
    }
    assert found == {}


@pytest.mark.parametrize(
    "text",
    [
        "ask jane.doe@corp.test",
        "ask jane at corp dot test",
        "712020:0f3a9c1e-1111-2222-3333-444455556666",
        '<ri:user ri:userkey="8aa980885b1234"/>',
        "https://www.gravatar.com/x",
        'password = "hunter2hunter2"',
        "https://user:pass@host.test/x",
        "Authorization: Bearer abcdefghijklmnopqrstuvwx",
        "[x](https://team.slack.com/team/U0AAAAAAA)",
        "hello <@U0AAAAAAA>",
    ],
)
def test_the_scan_finds_what_is_left_in(text: str) -> None:
    assert findings(text)


def test_a_copyright_line_keeps_its_address() -> None:
    assert findings(" * Copyright 2020 jane.doe@corp.test") == []
