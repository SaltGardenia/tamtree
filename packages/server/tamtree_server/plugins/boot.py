"""Secure plugin-registry construction at service boot.

The single boot path for the API and the Temporal worker: editable-install
the `TAMTREE_DEV_PLUGINS_DIR` dev plugins ("local development shapes" —
dev-only; a prod boot with the variable set refuses to start,
boot-refusal pattern), then discover with the `TAMTREE_PLUGINS_ALLOWED`
allowlist applied so an unlisted plugin is refused before any code of its
runs. Dev/CLI/ephemeral registries (`tamtree seed`, `tamtree template`,
local `tamtree run`) stay on plain `PluginRegistry()` and are out of scope.
"""

import importlib
import importlib.metadata
import logging
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.host import ObjectStoreHandle

from tamtree_server.credentials.builtin_types import refuse_credential_type_clashes
from tamtree_server.credentials.setup import refuse_setup_misconfiguration
from tamtree_server.platform.host_services import ServerHostServices
from tamtree_server.platform.settings import Settings

logger = logging.getLogger(__name__)


class DevPluginsRefused(Exception):
    """`TAMTREE_DEV_PLUGINS_DIR` was set under `TAMTREE_ENV=prod` — boot must stop."""


def dev_plugin_targets(root: Path) -> list[Path]:
    """Sorted immediate subdirectories of `root` that contain a `pyproject.toml`."""
    return sorted(
        child for child in root.iterdir() if child.is_dir() and (child / "pyproject.toml").is_file()
    )


def parse_allowlist(raw: str) -> frozenset[str] | None:
    """`TAMTREE_PLUGINS_ALLOWED`: comma-separated plugin names.

    Empty/blank means "all installed plugins allowed" (`None`)."""
    names = frozenset(part.strip() for part in raw.split(",") if part.strip())
    return names or None


def _uv_editable_install(target: Path) -> None:
    subprocess.run(["uv", "pip", "install", "-e", str(target)], check=True)


def install_dev_plugins(
    settings: Settings, *, runner: Callable[[Path], None] = _uv_editable_install
) -> list[str]:
    """Editable-install every plugin under `TAMTREE_DEV_PLUGINS_DIR` (dev only).

    Raises `DevPluginsRefused` under prod — the allowlist must not be
    bypassable by pointing the dev dir at arbitrary code.
    A missing/non-directory path only warns: a misconfigured dev path must
    not hard-fail a dev boot."""
    if not settings.dev_plugins_dir.strip():
        return []
    if settings.env == "prod":
        raise DevPluginsRefused(
            "TAMTREE_DEV_PLUGINS_DIR is dev-only and must not be set in production "
            ": the plugin allowlist must not be bypassable — refusing to boot"
        )
    root = Path(settings.dev_plugins_dir).resolve()
    if not root.is_dir():
        logger.warning(
            "TAMTREE_DEV_PLUGINS_DIR=%s does not exist or is not a directory — "
            "skipping dev-plugin install",
            root,
        )
        return []
    targets = dev_plugin_targets(root)
    for target in targets:
        runner(target)
        # The editable install writes a PEP 660 finder `.pth` that is only
        # processed at interpreter startup — not mid-boot. Put the plugin dir
        # on sys.path too so its (flat-layout) package imports in *this*
        # process, which is what the subsequent discover() needs.
        target_path = str(target)
        if target_path not in sys.path:
            sys.path.insert(0, target_path)
    # Make the just-installed distributions' entry points visible to the
    # subsequent `registry.discover()` in this same process.
    importlib.invalidate_caches()
    if targets:
        logger.info(
            "editable-installed %d dev plugin(s): %s",
            len(targets),
            ", ".join(str(target) for target in targets),
        )
    return [str(target) for target in targets]


def build_registry(
    settings: Settings,
    *,
    engine: AsyncEngine | None = None,
    object_store: ObjectStoreHandle | None = None,
    groups: frozenset[str] | None = None,
) -> PluginRegistry:
    """The single secure boot path: dev-plugin install (or prod refusal),
    then allowlisted discovery — a refused plugin stops the boot.

    With an `engine`, the registry also carries `host` so a plugin can
    reach credentials, HTTP, the object store, the usage ledger, allowlisted
    settings and — if its manifest declares `database` — the engine itself.
    Without one (tests, ephemeral callers) `registry.host` is `None`, which every
    consumer must tolerate.

    `groups` limits discovery to those entry-point groups, under the same
    allowlist and the same refusals. The webhook role uses it to load only the
    telemetry exporters: a role that discovered every plugin carried
    litellm and every node for an exporter it may not even use.
    """
    install_dev_plugins(settings)
    host = (
        ServerHostServices(settings=settings, engine=engine, object_store=object_store)
        if engine is not None
        else None
    )
    registry = PluginRegistry(
        allowed_plugins=parse_allowlist(settings.plugins_allowed),
        host=host,
        # A crashing plugin is quarantined, not fatal, unless strict.
        strict=settings.plugins_strict,
    )
    if host is not None:
        # Bound before discover() so a plugin's register() can already use it.
        host.bind(registry)
    if groups is None:
        registry.discover()
    else:
        registry.discover(
            provider=lambda: [ep for ep in importlib.metadata.entry_points() if ep.group in groups]
        )
    # A contributed credential type that shadows a built-in stops the boot
    # rather than winning — a shadowed type stores a secret in the wrong shape.
    refuse_credential_type_clashes(registry)
    # Credential setup: a step naming a provider that is missing, clashes
    # with a built-in, or does not serve its type would only surface when a
    # user opened that step — so it stops the boot instead.
    refuse_setup_misconfiguration(registry)
    return registry
