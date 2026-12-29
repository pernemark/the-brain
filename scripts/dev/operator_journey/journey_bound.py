"""The fourth reason not to begin (``docs/work/M13-24.md`` decisions 1 and 14): the hour has too
few requests left. ``--query`` prints what the shell asks the database; with a number of requests
it reads the answer and prints why not to begin, or nothing."""

from __future__ import annotations

import sys

from brain.core.operator_request_bounds import MAX_PER_HOUR

# The seconds until each row of the last hour stops counting, the oldest first.
QUERY = (
    "SELECT ceil(extract(epoch FROM asked_at + interval '1 hour' - now())) FROM operator_requests "
    "WHERE channel = 'mcp' AND asked_at > now() - interval '1 hour' ORDER BY asked_at"
)


def refusal(needed: int, ends: list[int]) -> str | None:
    left = max(0, MAX_PER_HOUR - len(ends))
    if left >= needed:
        return None
    wait = ends[len(ends) - (MAX_PER_HOUR - needed) - 1]
    return f"the run asks {needed} requests and the hour has {left} left: wait {wait} seconds"


def main(arguments: list[str]) -> None:
    if arguments == ["--query"]:
        print(QUERY)
        return
    said = refusal(int(arguments[0]), [int(line) for line in sys.stdin.read().split()])
    if said:
        print(said)


if __name__ == "__main__":
    main(sys.argv[1:])
