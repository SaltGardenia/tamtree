"""`ServerHostServices`: the settings allowlist and the `database` gate.

No database needed: `setting()` reads `Settings`, and the `db()` gate is a
manifest check that refuses before touching the engine. `credential()` and
`ledger()` are covered where their backing pieces already have a live engine.
"""

from collections.abc import Iterable
from importlib.metadata import EntryPoint
from pathlib import Path
from typing import Any

import pytest
from tamtree_kernel import PluginRefusedError, PluginRegistry
from tamtree_plugin_sdk.host import HostServices
from tamtree_server.platform.host_services import SETTING_ALLOWLIST, ServerHostServices
from tamtree_server.platform.settings import Settings

DATA = Path(__file__).parent / "data"

DB_EP = EntryPoint(name="dbplugin", value="tamtree_dbplugin:register", group="tamtree.plugins")
NODB_EP = EntryPoint(
    name="nodbplugin", value="tamtree_nodbplugin:register", group="tamtree.plugins"
)

_SECRET_SHAPED = ("KEY", "SECRET", "TOKEN", "PASSWORD", "DSN")


def _host(**overrides: Any) -> ServerHostServices:
    settings = Settings(**overrides)
    return ServerHostServices(settings=settings, engine=object())  # type: ignore[arg-type]


# -- the protocol --------------------------------------------------------------


def test_server_host_satisfies_the_protocol() -> None:
    assert isinstance(_host(), HostServices)


def test_registry_host_is_none_by_default() -> None:
    """Ephemeral registries — seed, template, local run — have no host."""
    assert PluginRegistry().host is None


def test_registry_carries_the_host_it_was_given() -> None:
    host = _host()
    assert PluginRegistry(host=host).host is host


# -- setting() allowlist -------------------------------------------------------


def test_no_core_setting_is_allowlisted_any_more() -> None:
    """The allowlist held only the instance-wide Qdrant,
    which per-KB connections replaced. A vendor key belongs in that vendor's
    manifest, never here."""
    assert frozenset() == SETTING_ALLOWLIST


def test_setting_is_none_for_anything_off_the_allowlist() -> None:
    """A plugin must not be able to read its way to a secret."""
    host = _host(TAMTREE_ROOT_KEY="s3cret", TAMTREE_JWT_SECRET="s3cret")
    assert host.setting("TAMTREE_ROOT_KEY") is None
    assert host.setting("TAMTREE_JWT_SECRET") is None
    assert host.setting("TAMTREE_DATABASE_URL") is None
    assert host.setting("nonsense") is None


def test_allowlist_admits_no_secret_shaped_key() -> None:
    """Guards the list against a careless future addition: a secret belongs in
    the credential system, not an env var a plugin can read."""
    offenders = {key for key in SETTING_ALLOWLIST if any(word in key for word in _SECRET_SHAPED)}
    assert offenders == set()


def test_every_allowlisted_key_actually_exists_on_settings() -> None:
    host = _host()
    for key in SETTING_ALLOWLIST:
        assert host.setting(key) is None or isinstance(host.setting(key), str)
        assert key in {str(field.validation_alias) for field in Settings.model_fields.values()}, (
            f"{key} is allowlisted but no Settings field reads it"
        )


# -- the `database` permission ------------------------------------------


def _discover(monkeypatch: pytest.MonkeyPatch, *entry_points: EntryPoint) -> ServerHostServices:
    for entry_point in entry_points:
        monkeypatch.syspath_prepend(str(DATA / entry_point.name))
    host = _host()

    def provider() -> Iterable[EntryPoint]:
        return list(entry_points)

    registry = PluginRegistry(host=host)
    host.bind(registry)
    registry.discover(provider)
    return host


def test_db_is_granted_to_a_plugin_that_declares_the_permission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = _discover(monkeypatch, DB_EP)
    import tamtree_dbplugin  # type: ignore[import-not-found]

    assert tamtree_dbplugin.engine_seen is host._engine


def test_db_is_refused_when_the_permission_is_undeclared(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _discover(monkeypatch, NODB_EP)
    import tamtree_nodbplugin  # type: ignore[import-not-found]

    refusal = tamtree_nodbplugin.refusal
    assert isinstance(refusal, PluginRefusedError)
    # The message must name both the plugin and the permission, or an operator
    # reading a boot log cannot tell what to add or where.
    assert "tamtree-nodbplugin" in str(refusal)
    assert "database" in str(refusal)


def test_db_is_refused_for_an_unattributable_caller() -> None:
    """Fail-closed: `db()` can bypass FORCE RLS, so "who is asking?" must have
    an answer before the handle is handed over."""
    host = _host()
    host.bind(PluginRegistry(host=host))
    with pytest.raises(PluginRefusedError, match="not a discovered plugin"):
        host.check_database_permission("some_random_package.module")


def test_db_is_refused_to_core_server_code(monkeypatch: pytest.MonkeyPatch) -> None:
    """No first-party exemption: `tamtree-server` does not declare `database`,
    and core holds the engine directly rather than going through the host."""
    host = _discover(monkeypatch, DB_EP)
    with pytest.raises(PluginRefusedError, match="database"):
        host.check_database_permission("tamtree_server.knowledge.ingest")


def test_plugin_for_module_maps_a_submodule_to_its_plugin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = _discover(monkeypatch, DB_EP)
    registry = host._registry
    assert registry is not None
    loaded = registry.plugin_for_module("tamtree_dbplugin.deeply.nested")
    assert loaded is not None
    assert loaded.manifest.name == "tamtree-dbplugin"
    assert registry.plugin_for_module("unrelated") is None


# -- declared plugin settings --------------------------------------

SETTINGS_EP = EntryPoint(
    name="settingsplugin", value="tamtree_settingsplugin:register", group="tamtree.plugins"
)


def test_a_declared_key_resolves_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """The pattern closed: a third party's deployment config no longer needs
    a field in core's settings model."""
    monkeypatch.setenv("TAMTREE_PLUGIN_SETTINGSPLUGIN_ENDPOINT", "https://acme.internal")
    host = _discover(monkeypatch, SETTINGS_EP)
    assert host.setting("TAMTREE_PLUGIN_SETTINGSPLUGIN_ENDPOINT") == "https://acme.internal"


def test_a_plugin_reads_its_own_declared_key_during_register(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TAMTREE_PLUGIN_SETTINGSPLUGIN_ENDPOINT", "https://acme.internal")
    _discover(monkeypatch, SETTINGS_EP)
    import tamtree_settingsplugin  # type: ignore[import-not-found]

    assert tamtree_settingsplugin.setting_seen == "https://acme.internal"
    # Declaring two keys does not open the namespace: an undeclared sibling is
    # still None, so the manifest stays the honest list of what a plugin reads.
    assert tamtree_settingsplugin.undeclared_seen is None


def test_a_declared_key_with_nothing_in_the_environment_is_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TAMTREE_PLUGIN_SETTINGSPLUGIN_TIMEOUT_S", raising=False)
    host = _discover(monkeypatch, SETTINGS_EP)
    assert host.setting("TAMTREE_PLUGIN_SETTINGSPLUGIN_TIMEOUT_S") is None


def test_an_undeclared_key_is_none_even_when_the_environment_has_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Declaration is the allowlist. Reading the environment freely would make
    `setting()` a secret reader — `TAMTREE_ROOT_KEY` is right there."""
    monkeypatch.setenv("TAMTREE_PLUGIN_SETTINGSPLUGIN_SNEAKY", "value")
    monkeypatch.setenv("SOME_OTHER_SERVICE_URL", "value")
    host = _discover(monkeypatch, SETTINGS_EP)
    assert host.setting("TAMTREE_PLUGIN_SETTINGSPLUGIN_SNEAKY") is None
    assert host.setting("SOME_OTHER_SERVICE_URL") is None


def test_core_keys_are_unaffected_by_a_plugins_declarations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TAMTREE_PLUGIN_SETTINGSPLUGIN_ENDPOINT", "https://acme.internal")
    _discover(monkeypatch, SETTINGS_EP)
    host = _host()
    assert host.setting("TAMTREE_ROOT_KEY") is None


def test_no_declared_plugin_key_is_a_settings_field(monkeypatch: pytest.MonkeyPatch) -> None:
    """Declared keys must never be promoted into `Settings` — that is the
    core-commit-per-plugin problem this task exists to remove, reintroduced by
    someone being helpful."""
    host = _discover(monkeypatch, SETTINGS_EP)
    assert host._registry is not None
    aliases = {str(field.validation_alias) for field in Settings.model_fields.values()}
    assert set(host._registry.plugin_settings()) & aliases == set()


def test_a_host_with_no_registry_answers_only_core_keys() -> None:
    """The ephemeral case — a host bound to nothing must not raise."""
    host = _host()
    assert host.setting("TAMTREE_PLUGIN_SETTINGSPLUGIN_ENDPOINT") is None
