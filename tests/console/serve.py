"""Look at the console page by hand, against the stub: ``uv run python -m tests.console.serve``."""

from __future__ import annotations

import threading

from tests.console.fake import Row
from tests.console.fake_requests import ENABLE, TEST, RequestConsole, result
from tests.console.stub import TOKEN, Stub


def main() -> None:
    fake = RequestConsole()
    fake.rows.append(Row("old-archive", "web", state="removed", removed_at="2026-12-01T10:00:00Z"))
    fake.row("issue-tracker").unconfirmed = True
    ended = result(("test", "failed", "test_failed"))
    fake.ask("team-share", steps=[TEST]).moved("failed", failed_code="test_failed", result=ended)
    fake.ask("eng-wiki", steps=[ENABLE]).moved("running")
    fake.ask("issue-tracker")
    stub = Stub(fake)
    print(f"{stub.origin}/  (synthetic data; the token is {TOKEN}; stop with Ctrl-C)", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        stub.close()


if __name__ == "__main__":
    main()
