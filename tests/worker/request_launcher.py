"""The worker as its entry point runs it, whose rebuild of the index stops at a barrier (M13-21
criterion 6).

``python -m tests.worker.request_launcher before|after DIRECTORY``: a rebuild that comes to the
barrier writes ``DIRECTORY/held`` and waits for good. The loop has a minute at a stop, not five
seconds, so that a slow database decides nothing. The network guard is installed first.
Synthetic data only.
"""

from __future__ import annotations

import sys
from pathlib import Path

from brain.config import Settings
from brain.search.opensearch_client import OpenSearchClient
from brain.testing import netguard
from brain.worker import main, rebuild_index, request_steps
from tests.worker.request_support import Holding


def launch(where: str, directory: Path) -> int:
    netguard.install()

    def client(settings: Settings) -> OpenSearchClient:
        return OpenSearchClient(settings, Holding(where, lambda: (directory / "held").touch()))

    setattr(rebuild_index, "OpenSearchClient", client)  # noqa: B010 (a name that it imports)
    setattr(request_steps, "STOP_SECONDS", 60.0)  # noqa: B010 (it is Final)
    return main.main([])


if __name__ == "__main__":
    sys.exit(launch(sys.argv[1], Path(sys.argv[2])))
