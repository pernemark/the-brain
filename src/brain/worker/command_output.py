"""What the operator's commands of the worker print on stderr (``rebuild_index``, ``reindex``).

A settings error names its keys and fixed messages, never a value.
"""

from __future__ import annotations

import sys

from pydantic import ValidationError


def say(message: str) -> None:
    print(message, file=sys.stderr)


def settings_error(command: str, error: ValidationError) -> str:
    """The keys and fixed messages of a settings error, never a value (as the worker's)."""
    lines = [
        f"  {'.'.join(str(part) for part in entry['loc']) or '(settings)'}: {entry['msg']}"
        for entry in error.errors(include_url=False, include_input=False, include_context=False)
    ]
    return "\n".join([f"{command}: invalid settings", *lines])
