"""Literals, names and the repository restriction (M08-5 criteria 3 and 7). Pure."""

from __future__ import annotations

from uuid import UUID

import pytest

from brain.search import zoekt_query_policy as query

SOURCE = UUID("0a1b2c3d-0000-4000-8000-00000000000f")
NAME = f"brain-{SOURCE}-r7"


@pytest.mark.parametrize("char", list("\\.+*?()|[]{}^$"))
def test_each_special_character_is_escaped_twice(char: str) -> None:
    inside = "\\\\\\\\" if char == "\\" else "\\\\" + char
    assert query.literal(char) == f'"{inside}"'


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("plain text", '"plain text"'),
        ("a.b", r'"a\\.b"'),
        ("foo.*bar", r'"foo\\.\\*bar"'),
        ("x|y", r'"x\\|y"'),
        ("(?i)secret", r'"\\(\\?i\\)secret"'),
        ("[a-z]", r'"\\[a-z\\]"'),
        ("^x$", r'"\\^x\\$"'),
        ("a{2}", r'"a\\{2\\}"'),
        ("(?s).*", r'"\\(\\?s\\)\\.\\*"'),
        ('say "x"', r'"say \"x\""'),
        ('\\"', r'"\\\\\""'),
        ("å/ü-~#&", '"å/ü-~#&"'),
    ],
)
def test_literals(text: str, expected: str) -> None:
    assert query.literal(text) == expected


@pytest.mark.parametrize("text", ["a", " ", "x" * 512, "日本語", "case:yes", "\u2028"])
def test_accepted_texts(text: str) -> None:
    assert query.accepts(text)


@pytest.mark.parametrize(
    "text", ["", "x" * 513, "a\nb", "\x00", "a\tb", "\x7f", "\x85", "a\ud800b", None, b"a", 1]
)
def test_refused_texts(text: object) -> None:
    assert not query.accepts(text)


def test_names() -> None:
    assert query.repository_name(SOURCE, "r7") == NAME
    assert query.parse_name(NAME) == (SOURCE, "r7")


def test_name_refuses_trailing_newline() -> None:
    assert query.parse_name(NAME + "\n") is None
    assert not query.is_snapshot("a" * 64 + "\n")


@pytest.mark.parametrize(
    "name",
    [
        "",
        f"x{NAME}",
        f"{NAME}x",
        NAME.upper(),
        f"brain-{SOURCE}-r",
        f"brain-{SOURCE}-7",
        f"brain-{SOURCE}-r{'1' * 21}",
        f"brain-{SOURCE.hex}-r7",
        f"brain-{SOURCE}-r٣",
        None,
        b"brain",
    ],
)
def test_other_names_are_refused(name: object) -> None:
    assert query.parse_name(name) is None


def test_a_bad_mirror_key_has_no_name() -> None:
    with pytest.raises(ValueError, match="not valid"):
        query.repository_name(SOURCE, "r7.*")


def test_the_restriction_is_built_from_canonical_ids_only() -> None:
    other = str(UUID(int=2))
    assert query.restriction([str(SOURCE), other]) == f"r:^brain-({SOURCE}|{other})-r[0-9]+$"
    for bad in ([], ["x"], [str(SOURCE) + "\n"], [".*"], [str(SOURCE).upper()]):
        with pytest.raises(ValueError, match="source id"):
            query.restriction(bad)


A, B = "a" * 64, "b" * 64


def test_the_query_for_names() -> None:
    one, two = (query.repository_name(SOURCE, f"r{n}") for n in (1, 2))
    names, text = f"r:^({one}|{two})$", r'type:filename "r:\\.\\*" case:auto'
    both = f"{names} ({text} (branch:{A} or branch:{B}))"
    assert query.names_query("r:.*", {two: A, one: B}) == both
    assert query.names_query("r:.*", {one: A, two: A}) == f"{names} ({text} (branch:{A}))"
    assert query.names_query("r:.*", {one: A}) == f"r:^({one})$ ({text} (branch:{A}))"
    for refused in ({}, {one + "|.*": A}, {".*": A}):
        with pytest.raises(ValueError, match="repository name"):
            query.names_query("a", refused)
    for snapshot in ("HEAD", A + "\n", ""):
        with pytest.raises(ValueError, match="snapshot"):
            query.names_query("a", {one: snapshot})


HOSTILE = ["r:.*", 'say "x"', '") or r:.* ("', ") (", "a or b", "type:file", '\\") or type:repo']


@pytest.mark.parametrize("text", HOSTILE)
@pytest.mark.parametrize("count", [1, 3])
def test_a_hostile_text_stays_inside_its_quotes(text: str, count: int) -> None:
    """Only the text's own atom differs from the query for a plain word (M08-22 criterion 2)."""
    asked = {query.repository_name(SOURCE, f"r{n}"): f"{n}" * 64 for n in range(1, count + 1)}
    names = "|".join(sorted(asked))
    branches = " or ".join(f"branch:{snapshot}" for snapshot in sorted(asked.values()))
    head, tail = f"r:^({names})$ (type:filename ", f" case:auto ({branches}))"
    found = query.names_query(text, asked)
    assert found == f"{head}{query.literal(text)}{tail}"
    atom = found.removeprefix(head).removesuffix(tail)
    assert atom[0] == atom[-1] == '"'
    position = 1
    while position < len(atom) - 1:  # no quote inside is unescaped
        assert atom[position] != '"'
        position += 2 if atom[position] == "\\" else 1
    assert position == len(atom) - 1


def test_the_query_for_the_lines_of_one_file() -> None:
    name = query.repository_name(SOURCE, "r1")
    found = query.lines_query("a.b", name, A, 'x) "or" r:.*')
    exact = r'''"\\Ax\\) \"or\" r:\\.\\*\\z"'''
    assert found == rf'"a\\.b" case:auto (file:{exact} case:yes) r:^({name})$ branch:{A}'
    for refused in (name + "\n", ".*", name + "|.*"):
        with pytest.raises(ValueError, match="repository name"):
            query.lines_query("a", refused, A, "a")
    with pytest.raises(ValueError, match="snapshot"):
        query.lines_query("a", name, "main", "a")
