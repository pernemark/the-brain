"""Finds a secret in what the stack and the page left behind (``docs/work/M13-13.md`` decision 4).

:func:`forms` gives the byte strings that betray a value: as it is, in base64 (standard and
URL-safe, at each of the three byte offsets), in hexadecimal, and the hexadecimal text of each of
these, as a dump shows a ``bytea`` column. :func:`find` names the forms that are there, never the
value. :func:`control` shows, before anything is searched, that each form is found in a text made
without :func:`forms`.

``python console_leaks.py show FILE SECRET_FILE...`` prints FILE only if no secret is in it.
"""

from __future__ import annotations

import base64
import secrets
import sys
from pathlib import Path

# Its base64 has "+" and "/" at every offset, so the standard and the URL-safe form differ. The
# secrets of this script are letters and digits, whose base64 has neither.
CONTROL = "control~~~>>>???~~>>??~>?~~~>>>?"


def forms(value: str) -> dict[str, bytes]:
    """Each form by its name. A base64 form is cut to the characters that depend on the value
    alone, so whatever stands before and after it does not matter."""
    raw = value.encode()
    found = {"plain": raw}
    for name, encode in (("base64", base64.b64encode), ("base64url", base64.urlsafe_b64encode)):
        for offset in range(3):
            text = encode(bytes(offset) + raw)
            whole = (offset + len(raw)) * 8 // 6  # the last character may hold bits of what follows
            found[f"{name}+{offset}"] = text[-(-offset * 8 // 6) : whole]
    found["hex"] = raw.hex().encode()
    found["HEX"] = raw.hex().upper().encode()
    for name, text in list(found.items()):
        found[f"hex of {name}"] = text.hex().encode()
    return found


def find(data: bytes, value: str) -> list[str]:
    return [name for name, form in forms(value).items() if form in data]


def _planted(value: str) -> dict[str, bytes]:
    """A text for each form, made the way a program would. ``before`` has the length that puts the
    value at the offset."""
    planted = {"plain": f'{{"value": "{value}"}}'.encode()}
    before = {0: "abc", 1: "Bearer ", 2: "token"}
    for offset, start in before.items():
        assert len(start) % 3 == offset
        text = f"{start}{value} and more".encode()
        planted[f"base64+{offset}"] = base64.b64encode(text)
        planted[f"base64url+{offset}"] = base64.urlsafe_b64encode(text)
    planted["hex"] = b"".join(b"%02x" % byte for byte in f"<{value}>".encode())
    planted["HEX"] = b"".join(b"%02X" % byte for byte in f"<{value}>".encode())
    for name, text in list(planted.items()):
        planted[f"hex of {name}"] = b"\\\\x" + b"".join(b"%02x" % byte for byte in text)
    return planted


def control(values: list[str]) -> int:
    """Fail unless each planted form is found by its name and a clean text has none. The number of
    planted texts."""
    done = 0
    for value in [CONTROL, *values]:
        planted = _planted(value)
        for name, text in planted.items():
            if name not in find(b"some text " + text + b" more", value):
                raise AssertionError(f"the finder does not find its planted form: {name}")
            done += 1
        others = b" ".join(_planted(secrets.token_hex(16)).values())
        if find(others, value):
            raise AssertionError("the finder finds a value that is not there")
    return done


def show(path: Path, secret_files: list[Path]) -> None:
    data = path.read_bytes()
    values = [file.read_text().strip() for file in secret_files if file.exists()]
    if any(value and find(data, value) for value in values):
        print("(not shown: a secret is in it)")
    else:
        print(data.decode(errors="replace"))


if __name__ == "__main__":
    assert sys.argv[1] == "show"
    show(Path(sys.argv[2]), [Path(name) for name in sys.argv[3:]])
