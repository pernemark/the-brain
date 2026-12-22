"""``python -m brain.worker``: the worker process (``brain.worker.main``)."""

import sys

import brain.worker.main

sys.exit(brain.worker.main.main())
