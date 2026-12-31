"""Task format and loader (M11-1 criteria 1 and 2). Synthetic data only."""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.evaluation.tasks import InvalidTask, load_tasks
from tests.evaluation.support import VALID, task_text, write


def one(tmp_path: Path, text: str, name: str = "t1") -> None:
    write(tmp_path, name, text)


def refused(tmp_path: Path) -> str:
    with pytest.raises(InvalidTask) as caught:
        load_tasks(tmp_path)
    return str(caught.value)


def test_valid_task_loads(tmp_path: Path) -> None:
    one(tmp_path, VALID)
    tasks = load_tasks(tmp_path)
    assert tasks.corpus == "synthetic-test"
    task = tasks.tasks[0]
    assert (task.id, task.caller, len(task.queries), task.queries[0].index) == (
        "t1",
        "planner",
        1,
        0,
    )
    assert len(task.digest) == 64
    assert len(tasks.digest) == 64


CASES = {
    "missing key": VALID.replace('caller = "planner"\n', ""),
    "unknown key token": VALID.replace("format = 1\n", 'format = 1\ntoken = "x"\n'),
    "format true": VALID.replace("format = 1", "format = true"),
    "format float": VALID.replace("format = 1", "format = 1.0"),
    "format two": VALID.replace("format = 1", "format = 2"),
    "id not stem": VALID.replace('id = "t1"', 'id = "t2"'),
    "id upper": VALID.replace('id = "t1"', 'id = "T1"'),
    "title wrong type": VALID.replace('title = "Synthetic task"', "title = 5"),
    "title empty": VALID.replace('title = "Synthetic task"', 'title = ""'),
    "title long": VALID.replace("Synthetic task", "x" * 201),
    "origin other": VALID.replace('"synthetic"', '"private"'),
    "corpus bad": VALID.replace("synthetic-test", "Bad Corpus"),
    "caller bad": VALID.replace('"planner"', '"1planner"'),
    "work_item long": VALID.replace("A synthetic work item.", "x" * 4001),
    "work_item empty": VALID.replace("A synthetic work item.", ""),
    "date value": VALID.replace('title = "Synthetic task"', "title = 1979-05-27"),
    "query blank": VALID.replace('text = "alpha"', 'text = "   "'),
    "query long": VALID.replace("alpha", "x" * 1001),
    "query unknown key": VALID.replace('text = "alpha"', 'text = "alpha"\nlimit = 3'),
    "filters key bad": VALID.replace('text = "alpha"', 'text = "alpha"\nfilters = { Bad = "x" }'),
    "filters value int": VALID.replace('text = "alpha"', 'text = "alpha"\nfilters = { a = 1 }'),
    "filters nine keys": VALID.replace(
        'text = "alpha"',
        'text = "alpha"\nfilters = { ' + ", ".join(f'k{"a" * i} = "x"' for i in range(9)) + " }",
    ),
    "filters 51 values": VALID.replace(
        'text = "alpha"', 'text = "alpha"\nfilters = { a = [' + ",".join(['"x"'] * 51) + "] }"
    ),
    "file link": VALID.replace("https://a.example.org/one", "file:///etc/passwd"),
    "credential link": VALID.replace("https://a.example.org", "https://u:p@a.example.org"),
    "source type": VALID.replace('"web"', '"ftp"'),
    "marked_by long": VALID.replace("reviewer-a", "r" * 65),
    "note long": VALID.replace(
        'marked_by = "reviewer-a"', 'marked_by = "r"\nnote = "' + "n" * 501 + '"'
    ),
    "surrogate": VALID.replace('title = "Synthetic task"', 'title = "a\\ud800b"'),
    "nul": VALID.replace('title = "Synthetic task"', 'title = "a\\u0000b"'),
    "control": VALID.replace('title = "Synthetic task"', 'title = "a\\u0007b"'),
    "newline in title": VALID.replace('title = "Synthetic task"', 'title = "a\\nb"'),
    "essential empty": VALID.split("[[essential]]")[0],
    "queries empty": VALID.replace('[[queries]]\ntext = "alpha"\n', ""),
    "forbidden also essential": VALID + '[[forbidden]]\nlink = "https://a.example.org/one"\n',
    "forbidden twice": VALID
    + '[[forbidden]]\nlink = "https://a.example.org/x"\n[[forbidden]]\nlink = "https://a.example.org/x"\n',
    "essential twice": VALID + VALID.split("[[essential]]")[1].join(["[[essential]]", ""]),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_refuses(tmp_path: Path, name: str) -> None:
    one(tmp_path, CASES[name])
    message = refused(tmp_path)
    assert message.startswith("t1.toml")


def test_boundaries_accepted_and_exceeded(tmp_path: Path) -> None:
    ok = task_text(queries=20, essential=tuple((f"e{i}", "web") for i in range(50)))
    ok += "".join(f'[[forbidden]]\nlink = "https://a.example.org/f{i}"\n' for i in range(50))
    one(tmp_path, ok)
    assert len(load_tasks(tmp_path).tasks[0].essential) == 50
    one(tmp_path, task_text(queries=21))
    assert "queries" in refused(tmp_path)
    one(tmp_path, task_text(essential=tuple((f"e{i}", "web") for i in range(51))))
    assert "essential" in refused(tmp_path)
    one(tmp_path, ok + '[[forbidden]]\nlink = "https://a.example.org/f50"\n')
    assert "forbidden" in refused(tmp_path)
    edge = VALID.replace("Synthetic task", "x" * 200).replace("alpha", "x" * 1000)
    one(tmp_path, edge)
    assert load_tasks(tmp_path).tasks[0].title == "x" * 200


def test_filters_pass_as_given(tmp_path: Path) -> None:
    text = VALID.replace(
        'text = "alpha"', 'text = "alpha"\nfilters = { kind = ["a", "b"], one = "x" }'
    )
    one(tmp_path, text)
    query = load_tasks(tmp_path).tasks[0].queries[0]
    assert query.filter_map() == {"kind": ["a", "b"], "one": "x"}


def test_directory_rules(tmp_path: Path) -> None:
    assert "no task file" in refused(tmp_path)
    one(tmp_path, task_text("a"), "a")
    one(tmp_path, task_text("b", corpus="other"), "b")
    assert "more than one corpus" in refused(tmp_path)
    (tmp_path / "b.toml").unlink()
    one(tmp_path, task_text("a"), "c")
    assert "id must equal" in refused(tmp_path)


def test_size_limit(tmp_path: Path) -> None:
    one(tmp_path, VALID + "# " + "x" * 262_144)
    assert "larger than" in refused(tmp_path)


def test_not_utf8(tmp_path: Path) -> None:
    (tmp_path / "t1.toml").write_bytes(b'title = "\xff"')
    assert "UTF-8" in refused(tmp_path)


def test_malformed_message_quotes_nothing(tmp_path: Path) -> None:
    one(tmp_path, 'canary-7f3a = "unterminated\nCANARY-SECRET ===\n')
    message = refused(tmp_path)
    assert "canary" not in message.lower()
    assert message == "t1.toml: is not valid TOML"


def test_refusal_never_quotes_a_value(tmp_path: Path) -> None:
    one(tmp_path, VALID.replace("https://a.example.org/one", "file:///CANARY-LINK"))
    assert "CANARY" not in refused(tmp_path)
    one(tmp_path, VALID.replace("format = 1\n", 'format = 1\nCANARY-KEY = "x"\n'))
    assert "CANARY" not in refused(tmp_path)


def test_symlink_refused(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    inside = tmp_path / "inside"
    outside.mkdir()
    inside.mkdir()
    target = write(outside, "t1", VALID)
    (inside / "t1.toml").symlink_to(target)
    assert "not a link" in refused(inside)


def test_non_regular_file_refused(tmp_path: Path) -> None:
    (tmp_path / "t1.toml").mkdir()
    assert "regular file" in refused(tmp_path)


def test_directory_not_recursive(tmp_path: Path) -> None:
    sub = tmp_path / "sub"
    sub.mkdir()
    write(sub, "t1", VALID)
    assert "no task file" in refused(tmp_path)


def test_digest_changes_with_one_byte_not_with_order(tmp_path: Path) -> None:
    one(tmp_path, task_text("a"), "a")
    one(tmp_path, task_text("b"), "b")
    first = load_tasks(tmp_path)
    again = load_tasks(tmp_path)
    assert first.digest == again.digest
    assert [t.id for t in first.tasks] == ["a", "b"]
    one(tmp_path, task_text("b") + " ", "b")
    assert load_tasks(tmp_path).digest != first.digest
    assert load_tasks(tmp_path).tasks[0].digest == first.tasks[0].digest
    # Created in another order, the same bytes give the same set digest.
    other = tmp_path / "other"
    other.mkdir()
    one(other, task_text("b"), "b")
    one(other, task_text("a"), "a")
    assert load_tasks(other).digest == first.digest


@pytest.mark.parametrize("kind", ["jiracloud", "confluencecloud"])
def test_cloud_source_types_are_accepted(tmp_path: Path, kind: str) -> None:
    one(tmp_path, VALID.replace('"web"', f'"{kind}"'))
    assert load_tasks(tmp_path).tasks[0].essential[0].source_type == kind
