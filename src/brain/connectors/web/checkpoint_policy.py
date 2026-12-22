"""The web connector's checkpoint: ``web1:<epoch>:<position>`` (pure; criterion 5 of M04-4).

``epoch`` is the pass number (at least 1) and ``position`` the number of frontier steps of that
pass already reported (at least 0), each decimal ASCII without a leading zero and at most
``MAX_DIGITS`` digits. ``None`` is the start, ``web1:1:0``. The checkpoint holds no frontier, URL
or digest: a pass is replayed from its start to reach a position. Any other value raises
``WebCheckpointError`` with fixed text.
"""

from __future__ import annotations

from brain.core import connector_api

PREFIX = "web1"
MAX_DIGITS = 12
FIRST = (1, 0)
_DIGITS = frozenset("0123456789")


class WebCheckpointError(connector_api.ConnectorError):
    """The checkpoint is not one this connector made. The text is fixed."""

    def __init__(self) -> None:
        super().__init__("the web checkpoint is invalid")


def _number(text: str) -> int | None:
    if not 1 <= len(text) <= MAX_DIGITS or not set(text) <= _DIGITS:
        return None
    if len(text) > 1 and text[0] == "0":
        return None
    return int(text)


def parse_checkpoint(checkpoint: connector_api.Checkpoint | None) -> tuple[int, int]:
    """The ``(epoch, position)`` of ``checkpoint``; ``None`` is ``(1, 0)``."""
    if checkpoint is None:
        return FIRST
    if type(checkpoint) is not connector_api.Checkpoint or type(checkpoint.value) is not str:
        raise WebCheckpointError
    parts = checkpoint.value.split(":")
    if len(parts) != 3 or parts[0] != PREFIX:
        raise WebCheckpointError
    epoch, position = _number(parts[1]), _number(parts[2])
    if epoch is None or position is None or epoch < 1:
        raise WebCheckpointError
    return epoch, position


def checkpoint_of(epoch: int, position: int) -> connector_api.Checkpoint:
    """The checkpoint of ``position`` steps into pass ``epoch``."""
    if type(epoch) is not int or type(position) is not int or epoch < 1 or position < 0:
        raise WebCheckpointError
    if len(str(epoch)) > MAX_DIGITS or len(str(position)) > MAX_DIGITS:
        raise WebCheckpointError
    return connector_api.Checkpoint(f"{PREFIX}:{epoch}:{position}")
