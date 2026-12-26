"""The onboarding command on real PostgreSQL (M12-8 criteria 1 to 5): check, add, update, show,
bind, unbind and enable. ``Desk.refused`` asserts exit code 3 and that no row of any table changed.
Synthetic names and configurations only."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from brain.config import Settings
from brain.core import secret_binding_policy
from brain.core.catalog import secret_bindings
from brain.core.source_secret_names_policy import source_secret_name
from brain.operations import onboard, onboard_calc, onboard_checks, onboard_stop
from brain.operations.console_reads import CredentialDirectory
from brain.operations.onboard_definition import Definition
from brain.operations.onboard_source import INVALID, NAME_TAKEN, NOT_READY, Refused
from tests.operations.onboard_support import EMBED, Desk, bound
from tests.operations.support import CountingConnections

pytestmark = pytest.mark.anyio

AUTH = {"login": {"credential_ref": "wiki_token"}}
ONE = {"credential_ref": "wiki_token"}
TWO = {"credential_ref": "wiki_token", "sites": [{"key_ref": "site_key"}]}
EMBEDDINGS = (
    "names the embeddings credential (the secret named by `BRAIN_EMBEDDINGS_CREDENTIAL_REF`)"
)
PLACES: dict[str, tuple[dict[str, Any], str]] = {
    "top": ({"credential_ref": "{}"}, "config.credential_ref"),
    "depth 1": ({"auth": {"credential_ref": "{}"}}, "config.auth.credential_ref"),
    "array of tables": ({"sites": [{"a": 1}, {"key_ref": "{}"}]}, "config.sites[1].key_ref"),
}


def holding(place: str, name: str) -> tuple[dict[str, Any], str]:
    config, path = PLACES[place]
    found = json.loads(json.dumps(config).replace("{}", name))
    assert isinstance(found, dict)
    return found, path


async def test_a_nested_definition_is_stored_as_written(desk: Desk) -> None:
    config = {
        "url": "https://wiki.test/\u00e9",
        "depth": 3,
        "rate": 0.5,
        "flag": True,
        "login": {"credential_ref": "wiki_token", "deep": {"list": [1, [2, "x"]]}},
        "spaces": [{"key": "A"}, {"key": "B", "tags": ["x"]}],
    }
    added = await desk.ok("add", desk.file("wiki", config, schedule="0 * * * *"))
    row = await desk.source()
    assert row.config == config
    assert (row.enabled, row.schedule, row.reconcile_schedule) == (False, "0 * * * *", None)
    assert added["source_id"] == str(row.id)
    assert added["digest"] == await desk.digest()
    assert added["enabled"] is False
    assert added["binding"] == "none"


@pytest.mark.parametrize("command", ["check", "add", "update"])
async def test_a_bad_file_writes_nothing(desk: Desk, command: str) -> None:
    await desk.ok("add", desk.file("wiki"))
    target = ["wiki"] if command == "update" else []
    text = await desk.refused(command, *target, desk.raw(b"\xff"))
    assert text == "the definition file is not UTF-8 TOML"
    assert await desk.refused(command, *target, str(desk.tmp / "missing"))


BAD: dict[str, tuple[dict[str, Any], str]] = {
    "unregistered type": ({"connector_type": "nobody"}, "not a registered connector type"),
    "secret-looking key": ({"config": {"password": "x"}}, "config must not hold secrets"),
    "another case": ({"config": {"Credential_Ref": "x"}}, "must end in lower-case _ref"),
    "a value for a name": ({"config": {"a_ref": "no name!"}}, "must hold a secret name"),
    "schedule": ({"schedule": "61 * * * *"}, "`schedule` is not a valid"),
    "reconcile schedule": ({"reconcile_schedule": "daily"}, "`reconcile_schedule` is not a valid"),
    "blank name": ({"name": "  "}, "must not be blank"),
    "a reserved name": ({"config": {"a_ref": "ui.x"}}, "`config.a_ref` holds a name that starts"),
}


@pytest.mark.parametrize(("change", "text"), BAD.values(), ids=BAD)
async def test_validation_refuses(desk: Desk, change: dict[str, Any], text: str) -> None:
    for command in ("check", "add"):
        assert text in await desk.refused(command, desk.file(**change))
    if "name" not in change:
        await desk.ok("add", desk.file("wiki"))
        assert text in await desk.refused("update", "wiki", desk.file(**change))


async def test_check_of_a_good_file_writes_nothing(desk: Desk) -> None:
    good = desk.file("wiki", TWO, reconcile_schedule="0 * * * *")
    before = await desk.everything()
    checked = await desk.ok("check", good)
    assert await desk.everything() == before
    assert checked == {
        "valid": True,
        "name": "wiki",
        "connector_type": desk.type,
        "references": [
            {"name": "site_key", "class": "bindable", "paths": ["config.sites[0].key_ref"]},
            {"name": "wiki_token", "class": "bindable", "paths": ["config.credential_ref"]},
        ],
        "warnings": [],
    }
    # Also when the source exists, enabled and with other settings.
    await desk.ready("wiki", ONE)
    before = await desk.everything()
    assert (await desk.ok("check", good))["valid"] is True
    assert await desk.everything() == before


async def test_a_reconcile_schedule_slower_than_freshness_is_a_warning(desk: Desk) -> None:
    window = Settings().permission_freshness_seconds
    slow = await desk.ok("check", desk.file(reconcile_schedule="0 3 1 * *"))
    assert len(slow["warnings"]) == 1
    assert f"freshness window of {window} seconds" in slow["warnings"][0]
    none = await desk.ok("check", desk.file())
    assert none["warnings"] == [onboard_checks.NO_RECONCILE.format(window=f"{window} seconds")]
    # The type's own window counts, as in the scheduler.
    desk.setting(f"permission_freshness__{desk.type}", "3600")
    hourly = desk.file(reconcile_schedule="0 */2 * * *")
    assert "7200 seconds" in (await desk.ok("check", hourly))["warnings"][0]


# --- criterion 3: platform names ---------------------------------------------------------------


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize(
    ("name", "text"),
    [
        (EMBED, EMBEDDINGS),
        ("database_password", "names the database password, a platform secret"),
        ("content_store_access_key", "names a content store key, a platform secret"),
        ("content_store_secret_key", "names a content store key, a platform secret"),
        ("operator_token", "names a platform secret"),
    ],
)
async def test_platform_names_are_refused(desk: Desk, place: str, name: str, text: str) -> None:
    desk.setting("embeddings_credential_ref", EMBED)
    config, path = holding(place, name)
    await desk.ok("add", desk.file("other"))
    for argv in (
        ["check", desk.file("wiki", config)],
        ["add", desk.file("wiki", config)],
        ["update", "other", desk.file("other", config)],
    ):
        said = await desk.refused(*argv)
        assert f"`{path}` {text}" in said


async def test_without_the_setting_the_name_is_ordinary(desk: Desk) -> None:
    added = await desk.ok("add", desk.file("wiki", {"credential_ref": EMBED}))
    assert added["references"][0]["class"] == "bindable"


async def test_the_embeddings_text_wins_over_the_fixed_name(desk: Desk) -> None:
    desk.setting("embeddings_credential_ref", "database_password")
    text = await desk.refused("add", desk.file("wiki", {"credential_ref": "database_password"}))
    assert EMBEDDINGS in text


# --- criterion 4: add, update, enable ----------------------------------------------------------


async def test_add_refuses_a_name_that_exists(desk: Desk) -> None:
    await desk.ok("add", desk.file("wiki", {"a": 1}))
    text = await desk.refused("add", desk.file("wiki", {"a": 2}))
    assert text == "a source with this name exists"
    await desk.rows("UPDATE sources SET removed_at = now()")
    assert "a removed source holds" in await desk.refused("add", desk.file("wiki", {"a": 2}))


async def test_update_refuses(desk: Desk) -> None:
    await desk.ok("add", desk.file("wiki"))
    await desk.rows(
        "INSERT INTO sources (name, connector_type, enabled) VALUES ('foreign', 'web', false)"
    )
    assert await desk.refused("update", "missing", desk.file("missing")) == "unknown source"
    assert "another connector type" in await desk.refused("update", "foreign", desk.file("foreign"))
    assert "is not the name of this source" in await desk.refused("update", "wiki", desk.file("x"))


async def test_update_keeps_the_flag_and_voids_the_binding(desk: Desk) -> None:
    first = await desk.ready("wiki", AUTH)
    assert (await desk.ok("show", "wiki"))["binding"] == "current"
    updated = await desk.ok("update", "wiki", desk.file("wiki", {**AUTH, "url": "https://b.test"}))
    assert updated["enabled"] is True
    assert updated["binding"] == "outdated"
    assert any("does not cover" in text for text in updated["warnings"])
    assert (await desk.source()).enabled
    shown = await desk.ok("show", "wiki")
    assert shown["binding"] == "outdated"
    assert shown["bound"] == ["wiki_token"]
    assert shown["digest"] != first


async def test_a_schedule_only_update_keeps_the_binding(desk: Desk) -> None:
    first = await desk.ready("wiki", AUTH)
    file = desk.file("wiki", AUTH, schedule="5 * * * *", reconcile_schedule="0 * * * *")
    updated = await desk.ok("update", "wiki", file)
    assert (updated["digest"], updated["binding"], updated["warnings"]) == (first, "current", [])
    row = await desk.source()
    assert (row.schedule, row.reconcile_schedule) == ("5 * * * *", "0 * * * *")


async def test_an_update_of_a_disabled_source_leaves_it_disabled(desk: Desk) -> None:
    await desk.ok("add", desk.file("wiki"))
    await desk.ok("update", "wiki", desk.file("wiki", {"a": 1}))
    assert not (await desk.source()).enabled


async def test_a_source_may_reference_its_own_entered_credential(
    desk: Desk, tmp_path: Path
) -> None:
    (tmp_path / "entered").mkdir()
    desk.setting("source_secrets_dir", str(tmp_path / "entered"))
    added = await desk.ok("add", desk.file("wiki"))
    own = source_secret_name((await desk.source()).id, "token")
    config = {"credential_ref": own}
    assert "`ui.`" in await desk.refused("add", desk.file("other", config))
    assert (await desk.ok("check", desk.file("wiki", config)))["references"][0]["name"] == own
    updated = await desk.ok("update", "wiki", desk.file("wiki", config))
    assert updated["source_id"] == added["source_id"]
    state = ("--source-state", (await desk.ok("show", "wiki"))["source_state"])
    await desk.ok("bind", "wiki", "--digest", updated["digest"], "--secret", own, *state)
    await desk.ok("enable", "wiki")
    other = {"credential_ref": source_secret_name(uuid4(), "token")}
    assert "`ui.`" in await desk.refused("update", "wiki", desk.file("wiki", other))


async def test_enable_refuses_until_the_binding_covers_everything(desk: Desk) -> None:
    digest = (await desk.ok("add", desk.file("wiki", TWO)))["digest"]
    assert "`none`" in await desk.refused("enable", "wiki")
    await desk.ok("bind", "wiki", "--digest", digest, *bound("wiki_token"))
    assert "`partial`" in await desk.refused("enable", "wiki")
    await desk.ok("bind", "wiki", "--digest", digest, *bound("wiki_token", "site_key"))
    before = await desk.source()
    enabled = await desk.ok("enable", "wiki")
    assert enabled == {"source_id": str(before.id), "name": "wiki", "enabled": True}
    after = await desk.source()
    assert after.enabled
    assert (after.config, after.schedule, after.reconcile_schedule) == (
        before.config,
        before.schedule,
        before.reconcile_schedule,
    )
    assert await desk.digest() == digest
    await desk.ok("update", "wiki", desk.file("wiki", {**TWO, "a": 1}))
    assert "`outdated`" in await desk.refused("enable", "wiki")


async def test_enable_without_references(desk: Desk) -> None:
    file = desk.file("wiki", {"a": 1}, schedule="1 * * * *", reconcile_schedule="2 * * * *")
    await desk.ok("add", file)
    await desk.ok("enable", "wiki")
    await desk.ok("enable", "wiki")  # repeating it is not an error
    row = await desk.source()
    assert (row.enabled, row.schedule, row.reconcile_schedule) == (True, "1 * * * *", "2 * * * *")
    assert await desk.refused("enable", "missing") == "unknown source"


async def test_the_embeddings_credential_at_the_gate(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    await desk.ready("wiki", {"credential_ref": EMBED}, enable=False)
    seen: list[object] = []
    real = secret_binding_policy.effective_names

    def spy(*args: Any, **kwargs: Any) -> frozenset[str]:
        seen.append(kwargs["settings_named"])
        return real(*args, **kwargs)

    monkeypatch.setattr(onboard_calc, "effective_names", spy)
    desk.setting("embeddings_credential_ref", EMBED)
    assert "`partial`" in await desk.refused("enable", "wiki")
    assert seen == [EMBED]


async def test_enable_of_a_row_the_catalog_now_refuses(desk: Desk) -> None:
    await desk.insert_source("wiki", {"password": "x", "credential_ref": "wiki_token"})
    await desk.force_binding("wiki", "wiki_token")
    assert "config must not hold secrets" in await desk.refused("enable", "wiki")


async def test_a_removed_source_is_only_shown(desk: Desk) -> None:
    digest = await desk.ready("wiki", ONE, enable=False)
    await desk.rows("UPDATE sources SET removed_at = now()")
    shown = await desk.ok("show", "wiki")
    assert (shown["removed"], shown["enabled"]) == (True, False)
    for argv in (
        ["check", desk.file("wiki", ONE)],
        ["update", "wiki", desk.file("wiki", ONE)],
        ["bind", "wiki", "--digest", digest, "--secret", "wiki_token"],
        ["unbind", "wiki"],
        ["enable", "wiki"],
        ["dry-run", "wiki"],
    ):
        assert "removed" in await desk.refused(*argv), argv


# --- criterion 5: show and bind ----------------------------------------------------------------


async def test_show_and_bind(desk: Desk) -> None:
    config = {**TWO, "backup": {"credential_ref": "wiki_token"}}
    await desk.ok("add", desk.file("wiki", config))
    shown = await desk.ok("show", "wiki")
    assert shown["digest"] == await desk.digest()
    assert (shown["binding"], shown["bound"]) == ("none", [])
    assert shown["references"] == [
        {"name": "site_key", "class": "bindable", "paths": ["config.sites[0].key_ref"]},
        {
            "name": "wiki_token",
            "class": "bindable",
            "paths": ["config.backup.credential_ref", "config.credential_ref"],
        },
    ]
    for names, state in ((["wiki_token"], "partial"), (["site_key", "wiki_token"], "current")):
        done = await desk.ok("bind", "wiki", "--digest", shown["digest"], *bound(*names))
        assert done == {"name": "wiki", "bound": names, "count": len(names)}
        after = await desk.ok("show", "wiki")
        assert (after["binding"], after["bound"]) == (state, names)
    assert await desk.ok("unbind", "wiki") == {"name": "wiki", "existed": True}
    assert (await desk.ok("show", "wiki"))["binding"] == "none"
    assert await desk.ok("unbind", "wiki") == {"name": "wiki", "existed": False}
    for argv in (["show", "missing"], ["unbind", "missing"], ["bind", "missing", "--digest", "x"]):
        assert await desk.refused(*argv) == "unknown source"


async def test_bind_refuses(desk: Desk, tmp_path: Path) -> None:
    (tmp_path / "entered").mkdir()
    desk.setting("source_secrets_dir", str(tmp_path / "entered"))
    digest = (await desk.ok("add", desk.file("wiki", TWO)))["digest"]
    await desk.ok("bind", "wiki", "--digest", digest, "--secret", "site_key")

    async def refused(*names: str, stated: str = digest) -> str:
        state = (await desk.ok("show", "wiki"))["source_state"]
        given = ("--digest", stated, "--source-state", state)
        return await desk.refused("bind", "wiki", *given, *bound(*names))

    assert "not referenced" in await refused("other_token")
    assert "1 to 64" in await refused()
    assert "once" in await refused("site_key", "site_key")
    assert "secret names only" in await refused("no name!")
    assert "reserved name" in await refused(source_secret_name(uuid4(), "token"))
    for name in ("database_password", "content_store_access_key", "content_store_secret_key"):
        assert f"`{name}` names " in await refused(name)
    await desk.ok("update", "wiki", desk.file("wiki", {**TWO, "url": "https://elsewhere.test"}))
    assert "not the one stated" in await refused("site_key")


@pytest.mark.parametrize("referenced", [True, False])
async def test_the_embeddings_credential_is_never_bound(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, referenced: bool
) -> None:
    digest = (await desk.ok("add", desk.file("wiki", {"credential_ref": EMBED})))["digest"]
    if not referenced:
        digest = (await desk.ok("update", "wiki", desk.file("wiki", ONE)))["digest"]
    desk.setting("embeddings_credential_ref", EMBED)
    if referenced:
        assert (await desk.ok("show", "wiki"))["references"][0]["class"] == "platform"

    async def never(*_: Any, **__: Any) -> None:
        raise AssertionError("the catalog was reached")

    monkeypatch.setattr(secret_bindings, "bind", never)
    text = await desk.refused("bind", "wiki", "--digest", digest, "--secret", EMBED)
    assert f"`{EMBED}` {EMBEDDINGS}" in text


async def test_the_catalog_refuses_it_on_its_own(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    digest = (await desk.ok("add", desk.file("wiki", {"credential_ref": EMBED})))["digest"]
    desk.setting("embeddings_credential_ref", EMBED)
    monkeypatch.setattr(onboard_calc, "platform_refusal", lambda *_: None)
    seen: list[object] = []
    real = secret_bindings.bind

    async def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs["settings_named"])
        return await real(*args, **kwargs)

    monkeypatch.setattr(secret_bindings, "bind", spy)
    text = await desk.refused("bind", "wiki", "--digest", digest, "--secret", EMBED)
    assert text == "a platform secret cannot be bound to a source"
    assert seen == [EMBED]


# --- for the console (M13-6): by id, in a transaction of the caller, with a code and a field ----


async def test_the_functions_take_an_id_and_join_the_callers_transaction(desk: Desk) -> None:
    settings, types = desk.settings, [desk.type]
    definition = Definition("wiki", desk.type, dict(ONE))
    async with CountingConnections(desk.url)() as conn:
        async with conn.transaction(force_rollback=True):
            await onboard.add(conn, definition, settings, types, person=True)
        assert await desk.rows("SELECT 1 FROM sources") == []
        added = await onboard.add(conn, definition, settings, types, person=True)
        source_id, digest = added.row.id, added.plan.digest
        with pytest.raises(Refused) as taken:
            await onboard.add(conn, definition, settings, types, person=True)
        assert (taken.value.code, taken.value.field) == (NAME_TAKEN, "name")
        with pytest.raises(Refused) as early:
            await onboard.enable(conn, source_id, settings, person=True)
        assert (early.value.code, early.value.source_id) == (NOT_READY, source_id)
        assert (
            await onboard.bind(
                conn,
                source_id,
                ["wiki_token"],
                expected_digest=digest,
                expected_state=None,
                look=CredentialDirectory(settings).look,
                settings=settings,
                person=True,
            )
            == 1
        )
        assert (await onboard.enable(conn, source_id, settings, person=True)).row.enabled
        changed = Definition("wiki", desk.type, {**ONE, "a": 1})
        assert (
            await onboard.update(conn, source_id, changed, settings, types, person=True)
        ).plan.state == "outdated"
        look = CredentialDirectory(settings).look
        assert (await onboard.show(conn, source_id, settings, look)).row.enabled
        assert (await onboard_stop.unbind(conn, source_id)).changed
        with pytest.raises(Refused) as bad:
            await onboard.update(
                conn,
                source_id,
                Definition("wiki", desk.type, {"password": "x"}),
                settings,
                types,
                person=True,
            )
        assert (bad.value.code, bad.value.field) == (INVALID, "config")
        with pytest.raises(Refused):
            await onboard.enable(conn, uuid4(), settings, person=True)
