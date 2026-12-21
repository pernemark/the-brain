"""JSON rules of the Jira connector (M06-6 criterion 6, decision 8). Synthetic inputs."""

from __future__ import annotations

import pytest

from brain.connectors.jira.json_policy import MAX_DEPTH, JsonRefused, depth, parse_json

REFUSED = {
    "duplicate key": b'{"a": 1, "a": 2}',
    "nested duplicate key": b'{"x": [{"holder": {}, "holder": {}}]}',
    "NaN": b'{"a": NaN}',
    "Infinity": b'{"a": Infinity}',
    "minus Infinity": b"[-Infinity]",
    "float overflow": b"[1e999]",
    "huge integer": b"[" + b"9" * 31 + b"]",
    "byte order mark": b'\xef\xbb\xbf{"a": 1}',
    "invalid UTF-8": b'{"a": "\xff"}',
    "too deep": b"[" * (MAX_DEPTH + 1) + b"]" * (MAX_DEPTH + 1),
    "not JSON": b"<html>JIRA-CANARY-1</html>",
    "trailing text": b'{"a": 1} x',
    "empty": b"",
}


@pytest.mark.parametrize("name", sorted(REFUSED))
def test_refused_inputs(name: str) -> None:
    with pytest.raises(JsonRefused) as caught:
        parse_json(REFUSED[name])
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert "JIRA-CANARY" not in str(caught.value)


def test_accepted_inputs() -> None:
    assert parse_json(b'{"a": [1, 2.5, "x", null, true]}') == {"a": [1, 2.5, "x", None, True]}
    assert parse_json(b"[" + b"9" * 30 + b"]") == [int("9" * 30)]
    nested = b"[" * MAX_DEPTH + b"]" * MAX_DEPTH
    assert parse_json(nested) is not None


def test_depth_ignores_brackets_in_strings() -> None:
    text = '{"a": "' + "[{" * 200 + '\\"' + "]}" * 3 + '"}'
    assert depth(text) == 1
    assert parse_json(text.encode()) == {"a": "[{" * 200 + '"' + "]}" * 3}
    assert depth('[["\\\\"], [[]]]') == 3
