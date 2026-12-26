"""The scene of ``docs/work/M13-40.md``: somebody else changes the settings of a source, enters the
credential for them and puts the old settings back. Their digest is the same again, and the stored
credential is the other one. Synthetic data only."""

from __future__ import annotations

from typing import Any

from tests.operations.console_write_support import Bench

A = {"token_ref": "console:token", "url": "https://a.invalid"}
B = {**A, "url": "https://b.invalid"}
FOR_B = "synthetic-value-for-b"
Json = dict[str, Any]


async def away_and_back(bench: Bench, source: Json) -> Json:
    """The source after it: the settings that it has now, with every credential entered for B."""
    old = await bench.detail(source)
    changed = await bench.edited(old, {**old["settings"], "url": B["url"]})
    for each in old["references"]:
        name: str = each["name"]
        if name.startswith("console:"):
            changed = await bench.store(changed, FOR_B, name.removeprefix("console:"))
    return await bench.edited(changed, old["settings"])


def held(bench: Bench) -> dict[str, str]:
    """The stored credentials: the text of each file."""
    return {name: (bench.entered / name).read_text() for name in bench.files()}
