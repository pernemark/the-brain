"""The run headers, parsed strictly (M03-3 criteria 1 and 6). Pure: no service needed."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from brain.api.run_headers import (
    MAX_RUN_SOURCES,
    InvalidRunHeader,
    bearer_token,
    path_id,
    run_scope,
)

A = UUID("0b8f6a52-3d0e-4c39-9a51-6f1d2a3b4c5d")
B = UUID("9e2c1d4f-7a6b-4e3d-8c2b-1a0f9e8d7c6b")


@pytest.mark.parametrize(
    ("header", "token"),
    [
        ("Bearer abc", "abc"),
        ("bearer abc", "abc"),
        ("BeArEr a.b-c_d~e+f/g==", "a.b-c_d~e+f/g=="),
    ],
)
def test_bearer_token(header: str, token: str) -> None:
    assert bearer_token([header]) == token


@pytest.mark.parametrize(
    "values",
    [
        [],
        ["Bearer a", "Bearer a"],
        [""],
        ["Bearer"],
        ["Bearer "],
        ["Bearer  a"],
        [" Bearer a"],
        ["Bearer a "],
        ["Bearer a\n"],
        ["Bearer\ta"],
        ["Bearer a b"],
        ["Bearer =a"],
        ["Bearer a=b"],
        ["Bearer a\u00e9"],
        ["Bearer \uff41"],  # fullwidth letter: never an ASCII match
        ["Basic YTpi"],
        ["Bearera"],
        ["Bearer\u00a0a"],
    ],
)
def test_bearer_token_refusals(values: list[str]) -> None:
    with pytest.raises(InvalidRunHeader) as caught:
        bearer_token(values)
    assert str(caught.value) in {
        "exactly one Authorization header is required",
        "the Authorization header is not Bearer <token>",
    }


def test_no_sources_header_is_none() -> None:
    assert run_scope([]) is None


@pytest.mark.parametrize("value", ["", " ", "\t", " \t "])
def test_blank_sources_header_is_empty_not_none(value: str) -> None:
    assert run_scope([value]) == frozenset()


def test_sources_are_parsed_and_deduplicated() -> None:
    assert run_scope([f"{A},{B}"]) == frozenset({A, B})
    assert run_scope([f" {A} ,\t{B}\t"]) == frozenset({A, B})
    assert run_scope([f"{A},{A}"]) == frozenset({A})
    assert run_scope([str(A).upper()]) == frozenset({A})


def test_at_most_100_entries() -> None:
    hundred = [uuid4() for _ in range(MAX_RUN_SOURCES)]
    assert run_scope([",".join(map(str, hundred))]) == frozenset(hundred)
    with pytest.raises(InvalidRunHeader):
        run_scope([",".join(map(str, [*hundred, uuid4()]))])
    with pytest.raises(InvalidRunHeader):
        run_scope([",".join([str(A)] * (MAX_RUN_SOURCES + 1))])


@pytest.mark.parametrize(
    "value",
    [
        "x",
        ",",
        f"{A},",
        f",{A}",
        f"{A},,{B}",
        f"{{{A}}}",
        f"urn:uuid:{A}",
        A.hex,
        f"{A}0",
        str(A)[:-1],
        f"{A};{B}",
        f"{A} {B}",
        f"{A}\u00a0",
        f"{A}\n",
        str(A).replace("0", "\uff10"),  # fullwidth digit
        str(A).replace("-", "\u2010"),  # hyphen look-alike
    ],
)
def test_malformed_sources(value: str) -> None:
    with pytest.raises(InvalidRunHeader) as caught:
        run_scope([value])
    assert str(A) not in str(caught.value)


def test_sources_header_twice_is_refused() -> None:
    with pytest.raises(InvalidRunHeader):
        run_scope([str(A), str(B)])
    with pytest.raises(InvalidRunHeader):
        run_scope(["", ""])


# --- M10-1 criterion 7: path ids ----------------------------------------------------------------


@pytest.mark.parametrize("text", [str(A), str(A).upper(), str(A)[:9] + str(A)[9:].upper()])
def test_path_id_parses_either_case_and_normalises(text: str) -> None:
    parsed = path_id(text)
    assert parsed == A
    assert str(parsed) == str(A)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not-a-uuid",
        str(A).replace("-", ""),
        "{" + str(A) + "}",
        "urn:uuid:" + str(A),
        " " + str(A),
        str(A) + " ",
        str(A) + "\n",
        str(A)[:-1] + "g",
        str(A)[:-1] + "\u0661",  # a non-ASCII digit
        str(A) + "0",
    ],
)
def test_path_id_refuses_anything_else(text: str) -> None:
    assert path_id(text) is None


def test_path_id_refuses_what_is_not_a_string() -> None:
    assert path_id(A) is None  # type: ignore[arg-type]
    assert path_id(b"0b8f6a52-3d0e-4c39-9a51-6f1d2a3b4c5d") is None  # type: ignore[arg-type]
