"""Look at the console page by hand, against the stub: ``uv run python -m tests.console.serve``."""

from __future__ import annotations

import threading

from tests.console.fake import FakeConsole, Row
from tests.console.stub import TOKEN, Stub


def main() -> None:
    fake = FakeConsole()
    fake.rows.append(Row("old-archive", "web", state="removed", removed_at="2026-12-01T10:00:00Z"))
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
