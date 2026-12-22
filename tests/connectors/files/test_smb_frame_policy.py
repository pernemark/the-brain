"""The receive guard's pure checks and the request bounds (``docs/work/M04-20.md`` criteria 17
and 20, decisions 17, 18 and 20)."""

from __future__ import annotations

import pytest

from brain.connectors.files import smb_frame_policy as fp
from brain.connectors.files import smb_wire
from tests.connectors.files import smb_frames as f

# --- the length header --------------------------------------------------------------------------

LENGTHS: dict[str, tuple[bytes, int | None]] = {
    "64": (b"\x00\x00\x00\x40", 64),
    "the cap": (b"\x00" + fp.FRAME_CAP.to_bytes(3, "big"), fp.FRAME_CAP),
    "one over the cap": (b"\x00" + (fp.FRAME_CAP + 1).to_bytes(3, "big"), None),
    "2**24 - 1": (b"\x00\xff\xff\xff", None),
    "2**32 - 1": (b"\xff\xff\xff\xff", None),
    "first byte not zero": (b"\x01\x00\x00\x40", None),
    "63": (b"\x00\x00\x00\x3f", None),
    "zero": (b"\x00\x00\x00\x00", None),
    "short header": (b"\x00\x00\x40", None),
    "long header": (b"\x00\x00\x00\x40\x00", None),
}


@pytest.mark.parametrize(("data", "expected"), LENGTHS.values(), ids=LENGTHS.keys())
def test_frame_length(data: bytes, expected: int | None) -> None:
    assert fp.frame_length(data) == expected


def test_the_cap_is_a_mebibyte_and_a_directory_page() -> None:
    assert fp.FRAME_CAP == 1_048_576 + 65_536
    assert fp.READ_CHUNK == 1_048_576


# --- the setup phase ---------------------------------------------------------------------------

SETUP: dict[str, tuple[bytes, int, str | None]] = {
    "negotiate": (f.negotiate_response(), 0, None),
    "session setup, more processing": (
        f.session_setup_response(0, status=f.MORE_PROCESSING),
        0,
        None,
    ),
    "session setup, success": (f.session_setup_response(0), 0, None),
    "session setup, signed success": (
        f.session_setup_response(0, flags=f.SERVER_TO_REDIR | f.SIGNED),
        0,
        None,
    ),
    "a failure status is passed on": (f.session_setup_response(0, status=0xC000006D), 1, None),
    "a second success": (f.session_setup_response(0), 1, fp.SECOND_SETUP),
    "tree connect": (f.header(f.TREE_CONNECT), 1, fp.SETUP),
    "query directory": (f.header(f.QUERY_DIRECTORY), 1, fp.SETUP),
    "a transform frame": (f.transform(), 0, fp.SETUP),
    "a compressed frame": (f.COMPRESSED + f.session_setup_response(0)[4:], 0, fp.SETUP),
    "SMB1": (b"\xffSMB" + f.session_setup_response(0)[4:], 0, fp.SETUP),
    "a request (not server to redirector)": (f.header(f.SESSION_SETUP, flags=0), 0, fp.SETUP),
    "a compound": (f.header(f.SESSION_SETUP, next_command=128), 0, fp.SETUP),
    "shorter than a header": (f.header(f.NEGOTIATE)[:63], 0, fp.SETUP),
}


@pytest.mark.parametrize(("frame", "successes", "expected"), SETUP.values(), ids=SETUP.keys())
def test_setup_phase(frame: bytes, successes: int, expected: str | None) -> None:
    assert fp.setup_refusal(frame, successes, negotiated=False) == expected


@pytest.mark.parametrize("successes", [0, 1])
def test_only_the_first_negotiate_response_is_accepted(successes: int) -> None:
    assert fp.setup_refusal(f.negotiate_response(), successes, negotiated=True) == fp.SETUP
    setup = f.session_setup_response(0, status=f.MORE_PROCESSING)
    assert fp.setup_refusal(setup, 0, negotiated=True) is None


# --- the strict phase --------------------------------------------------------------------------

STRICT: dict[str, tuple[bytes, str | None]] = {
    "an encrypted frame": (f.transform(), None),
    "the smallest encrypted frame": (f.transform(64), None),
    "too short": (f.transform(63), fp.STRICT),
    "another session": (f.transform(session_id=f.SESSION + 1), fp.STRICT),
    "flags 0": (f.transform(flags=0), fp.STRICT),
    "flags 2": (f.transform(flags=2), fp.STRICT),
    "original size one more": (f.transform(80, original=81), fp.STRICT),
    "original size one less": (f.transform(80, original=79), fp.STRICT),
    "plaintext": (f.header(f.QUERY_DIRECTORY) + b"\x00" * 60, fp.STRICT),
    "plaintext, signed": (
        f.header(f.QUERY_DIRECTORY, flags=f.SERVER_TO_REDIR | f.SIGNED) + b"\x00" * 60,
        fp.STRICT,
    ),
    "a setup-shaped plaintext frame": (f.session_setup_response(0) + b"\x00" * 60, fp.STRICT),
    "compressed": (f.transform(protocol=f.COMPRESSED), fp.STRICT),
}


@pytest.mark.parametrize(("frame", "expected"), STRICT.values(), ids=STRICT.keys())
def test_strict_phase(frame: bytes, expected: str | None) -> None:
    assert fp.strict_refusal(frame, f.SESSION) == expected


def test_refusals_are_fixed_texts_without_frame_bytes() -> None:
    texts = {fp.LENGTH, fp.SETUP, fp.SECOND_SETUP, fp.STRICT}
    assert len(texts) == 4
    for text in texts:
        assert text.isascii()
        assert "SMB" in text


# --- session flags (criterion 17's pure cases) -------------------------------------------------


@pytest.mark.parametrize(
    ("value", "ok"),
    [
        (0, True),
        (fp.IS_GUEST, False),
        (fp.IS_NULL, False),
        (fp.IS_GUEST | fp.IS_NULL, False),
        (0x4, True),
        (None, False),
    ],
    ids=["neither", "guest", "null", "both", "encrypt data", "missing"],
)
def test_session_flags_ok(value: int | None, ok: bool) -> None:
    assert fp.session_flags_ok(value) is ok


def test_session_flags_are_read_from_the_response() -> None:
    assert fp.session_flags(f.session_setup_response(fp.IS_GUEST)) == fp.IS_GUEST
    assert fp.session_flags(f.session_setup_response(0x4)) == 0x4
    assert fp.session_flags(f.header(f.SESSION_SETUP)) is None  # no body
    assert fp.session_flags(f.header(f.TREE_CONNECT) + b"\x09\x00\x01\x00") is None
    assert fp.session_flags(f.header(f.SESSION_SETUP) + b"\x08\x00\x01\x00") is None


def test_negotiate_time() -> None:
    assert fp.negotiate_time(f.negotiate_response(123)) == 123
    assert fp.negotiate_time(f.session_setup_response(0)) is None
    assert fp.negotiate_time(f.negotiate_response()[:100]) is None


# --- request plans (decision 20) ---------------------------------------------------------------

PLANS: dict[str, tuple[list[int], bool]] = {
    "one directory page": ([smb_wire.DIRECTORY_PAGE], True),
    "a create, a descriptor and a close": ([1024, smb_wire.DESCRIPTOR_LIMIT, 1024], True),
    "one read chunk": ([fp.READ_CHUNK], True),
    "a read chunk and a page": ([fp.READ_CHUNK, smb_wire.DIRECTORY_PAGE - 2048], True),
    "exactly the cap": ([fp.FRAME_CAP - fp.REQUEST_SLACK], True),
    "one byte over": ([fp.FRAME_CAP - fp.REQUEST_SLACK + 1], False),
    "a read chunk and a full page": ([fp.READ_CHUNK, smb_wire.DIRECTORY_PAGE], False),
    "two read chunks": ([fp.READ_CHUNK, fp.READ_CHUNK], False),
    "17 directory pages": ([smb_wire.DIRECTORY_PAGE] * 17, False),
    "empty": ([], False),
    "negative": ([-1], False),
}


@pytest.mark.parametrize(("outputs", "ok"), PLANS.values(), ids=PLANS.keys())
def test_plans(outputs: list[int], ok: bool) -> None:
    assert fp.plan_ok(outputs) is ok


@pytest.mark.parametrize(
    ("max_read", "wanted", "expected"),
    [
        (8 * 1024 * 1024, 100, 100),
        (8 * 1024 * 1024, 10 * 1024 * 1024, fp.READ_CHUNK),
        (65_536, 10 * 1024 * 1024, 65_536),
        (8 * 1024 * 1024, 0, 0),
    ],
)
def test_read_length(max_read: int, wanted: int, expected: int) -> None:
    """A ``READ`` never asks for ``max_read_size`` when that is over ``READ_CHUNK``."""
    assert fp.read_length(max_read, wanted) == expected
    assert fp.plan_ok([fp.read_length(max_read, wanted)])


def test_every_bound_of_the_wire_fits_the_cap() -> None:
    for bound in (smb_wire.DIRECTORY_PAGE, smb_wire.DESCRIPTOR_LIMIT, smb_wire.NAME_LIMIT):
        assert bound <= 65_536
        assert fp.plan_ok([bound])
