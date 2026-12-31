"""The settings the form proposes are ones the connectors accept (criterion 11)."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

from brain.connectors.confluence import config as confluence
from brain.connectors.confluencecloud import config as confluencecloud
from brain.connectors.files import config_policy as files
from brain.connectors.github import sync_config_policy as github
from brain.connectors.jira import config as jira
from brain.connectors.jiracloud import config as jiracloud
from brain.connectors.web import connector_config_policy as web
from tests.console.fake import TYPES, FakeConsole
from tests.console.operator import Operator
from tests.console.page import Page
from tests.console.test_form import press

PARSERS: dict[str, Callable[[Any], object]] = {
    "confluence": confluence.parse_config,
    "confluencecloud": confluencecloud.parse_config,
    "files": files.parse,
    "github": github.parse_settings,
    "jira": jira.parse_config,
    "jiracloud": jiracloud.parse_config,
    "web": web.parse_web_config,
}


@pytest.mark.parametrize("kind", TYPES)
def test_the_template_is_sent_and_accepted(
    kind: str, operator: Operator, page: Page, fake: FakeConsole
) -> None:
    operator.add()
    page.js(
        "(() => { const e = document.querySelector('select'); e.value = $0;"
        " e.dispatchEvent(new Event('change', { bubbles: true })); })()",
        kind,
    )
    page.fill("Name", "untouched")
    proposed = page.value("Settings")
    if page.exists(".secret"):
        page.fill("Access token", "synthetic")
    press(operator)
    page.wait_text("untouched is saved")
    row = fake.row("untouched")
    assert row.connector_type == kind
    assert row.settings == json.loads(proposed)
    accepted = json.loads(proposed.replace("console:", "stored_"))
    assert PARSERS[kind](accepted) is not None


def test_the_jira_hint_names_the_second_way_to_sign_in(operator: Operator, page: Page) -> None:
    """M06-17: the hint of the form, and the settings it describes are accepted."""
    operator.add()
    page.js(
        "(() => { const e = document.querySelector('select'); e.value = 'jira';"
        " e.dispatchEvent(new Event('change', { bubbles: true })); })()"
    )
    (found,) = [text for text in page.texts("#main .hint") if "access tokens" in text]
    for part in ("before 8.14", "username and password_ref", "https only", "console:password"):
        assert part in found
    settings = json.loads(page.value("Settings"))
    del settings["token_ref"]
    settings.update(username="bot", password_ref="console_password")
    assert jira.parse_config(settings).username == "bot"


def test_the_confluence_hint_names_the_second_way_to_sign_in(
    operator: Operator, page: Page
) -> None:
    """M06-18: the hint of the form, and the settings it describes are accepted."""
    operator.add()
    page.js(
        "(() => { const e = document.querySelector('select'); e.value = 'confluence';"
        " e.dispatchEvent(new Event('change', { bubbles: true })); })()"
    )
    (found,) = [text for text in page.texts("#main .hint") if "access tokens" in text]
    for part in ("9.1", "before 7.9", "username and password_ref", "https only"):
        assert part in found
    settings = json.loads(page.value("Settings"))
    del settings["token_ref"]
    settings.update(username="bot", password_ref="console_password")
    assert confluence.parse_config(settings).username == "bot"
