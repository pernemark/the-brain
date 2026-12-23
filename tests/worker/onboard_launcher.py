"""A test-only entry for the onboarding command (M12-8 criterion 10): ``brain.worker.onboard.main``
with one fake connector type of ``brain.testing`` registered in place of the real ones, through the
command's own ``connectors`` parameter, as ``worker_launcher`` does for the worker.

``python -m tests.worker.onboard_launcher <type> <argument>...``. The network guard is installed
first. Synthetic data only.
"""

from __future__ import annotations

import sys

from brain.testing import netguard
from brain.testing.fake_connector import FakeBackend, FakeConnector
from brain.worker import onboard


def launch(argv: list[str]) -> int:
    netguard.install()
    connector_type, *arguments = argv
    backend = FakeBackend()
    backend.add("a", "docs/a.txt", b"synthetic", principals=["public"])

    def factory() -> FakeConnector:
        return FakeConnector(
            backend,
            connector_type=connector_type,
            principal_namespaces=frozenset({connector_type}),
        )

    return onboard.main(arguments, connectors=((connector_type, factory),))


if __name__ == "__main__":
    sys.exit(launch(sys.argv[1:]))
