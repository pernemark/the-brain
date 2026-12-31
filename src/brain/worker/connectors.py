"""Every connector type the worker registers, with its factory (shared file, M04-12 decision 2).

Binding convention for every connector item (M04-5, M04-8, M05-6, M06-3, M06-7, M06-13, M06-16).
A connector package ``brain.connectors.<name>`` that is ready to run has a module
``brain.connectors.<name>.connector`` defining ``CONNECTOR_TYPE: str`` and a module-level
``def factory()`` of the type ``brain.core.connector_api.ConnectorFactory``. The item that completes
the package imports that module here and adds the entry
``(<module>.CONNECTOR_TYPE, <module>.factory)`` to ``CONNECTORS``, in alphabetical order of the
type. Nothing else belongs in this file.

A connector module that defines ``CONNECTOR_TYPE`` but no ``factory`` is not ready: it is not
registered, and that is not an error. ``tests/worker/test_connector_registrations.py`` scans
``src/brain/connectors/*/connector.py`` (by ``ast``, never importing them) and fails when a module
with both is missing here, or an entry here names a module without both.

``brain.worker.composition.register_connectors`` registers the entries, in order, through
``connector_api.register`` before the scheduler starts.
"""

from __future__ import annotations

from brain.connectors.confluence import connector as confluence
from brain.connectors.confluencecloud import connector as confluencecloud
from brain.connectors.files import connector as files
from brain.connectors.github import connector as github
from brain.connectors.jira import connector as jira
from brain.connectors.jiracloud import connector as jiracloud
from brain.connectors.web import connector as web
from brain.core import connector_api

CONNECTORS: tuple[tuple[str, connector_api.ConnectorFactory], ...] = (
    (confluence.CONNECTOR_TYPE, confluence.factory),
    (confluencecloud.CONNECTOR_TYPE, confluencecloud.factory),
    (files.CONNECTOR_TYPE, files.factory),
    (github.CONNECTOR_TYPE, github.factory),
    (jira.CONNECTOR_TYPE, jira.factory),
    (jiracloud.CONNECTOR_TYPE, jiracloud.factory),
    (web.CONNECTOR_TYPE, web.factory),
)
