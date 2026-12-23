"""Operator tooling (M12): the operator app and its metrics, kept off the caller-facing app.

``brain.operations`` never imports ``brain.api`` and ``brain.api`` never imports it
(``docs/work/M09-1.md`` decision 4), so operator data stays off the caller-facing app by
construction. ``python -m brain.operations`` serves ``app.create_operator_app``.
"""
