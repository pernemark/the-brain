"""The worker process and composition root (ADR 0003 as amended by M09-1, decision 2).

``python -m brain.worker`` runs ``brain.core.engine.serve``: the scheduler, the worker and the queue
maintenance, with every registered connector type (``connectors.py``) and pipeline job handler
(``registry.py``). ``composition`` builds and runs the engine; ``main`` is the process entry.
"""
