"""A fake application extension, for testing the seams an extension uses
without installing one (`tamtree_kernel.application`).

`FakeApplicationExtension` records every call the application makes on it and
contributes whatever the test hands it. `installed_application_extension`
makes it this process's installed extension for the length of a `with` block;
it needs `tamtree-server`, which the test kit does not depend on, so it is
imported on use.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from tamtree_kernel.application import (
    ApplicationExtensionBase,
    ExtensionAuthorization,
    ExtensionMigrations,
)

__all__ = [
    "FAKE_VERSION_TABLE",
    "FakeApplicationExtension",
    "fake_extension_migrations",
    "installed_application_extension",
]

FAKE_VERSION_TABLE = "x_fake_alembic_version"


def fake_extension_migrations(requires_core: str) -> ExtensionMigrations:
    """The fake extension's migrations: one revision (`fake_0001`) creating the
    tenant table `x_fake_things`, recorded in `FAKE_VERSION_TABLE`."""
    return ExtensionMigrations(
        script_location=Path(__file__).parent / "fake_migrations",
        version_table=FAKE_VERSION_TABLE,
        requires_core=requires_core,
    )


class FakeApplicationExtension(ApplicationExtensionBase):
    """An extension made of constructor arguments. `calls` lists what the
    application invoked, in order, as `(method, detail)` pairs. `authorization`
    is what it adds to the core's catalogue and route table; a `policy` is
    registered as the `authorization_policy` hook at API boot, the way a real
    extension grants what its members hold."""

    def __init__(
        self,
        *,
        name: str = "fake",
        edition: str = "fake-edition",
        ext_version: str = "^1.0",
        features: list[str] | None = None,
        routers: list[Any] | None = None,
        api_routers: list[Any] | None = None,
        mcp_tools: list[Any] | None = None,
        workflows: list[type] | None = None,
        activities: list[Callable[..., Any]] | None = None,
        migrations: ExtensionMigrations | None = None,
        on_boot: Callable[[str, Any], None] | None = None,
        authorization: ExtensionAuthorization | None = None,
        policy: object | None = None,
    ) -> None:
        self.name = name
        self.edition = edition
        self.ext_version = ext_version
        self._features = list(features or [])
        self._routers = list(routers or [])
        self._api_routers = list(api_routers or [])
        self._mcp_tools = list(mcp_tools or [])
        self._workflows = list(workflows or [])
        self._activities = list(activities or [])
        self._migrations = migrations
        self._on_boot = on_boot
        self._authorization = authorization or ExtensionAuthorization()
        self._policy = policy
        self.calls: list[tuple[str, Any]] = []

    def features(self) -> list[str]:
        return list(self._features)

    def routers(self) -> list[Any]:
        return list(self._routers)

    def api_routers(self) -> list[Any]:
        return list(self._api_routers)

    def mcp_tools(self) -> list[Any]:
        return list(self._mcp_tools)

    def authorization(self) -> ExtensionAuthorization:
        return self._authorization

    async def on_api_boot(self, registry: Any, engine: Any, settings: object) -> None:
        self.calls.append(("on_api_boot", registry))
        if self._policy is not None:
            registry.register_hook("authorization_policy", self._policy)
        if self._on_boot is not None:
            self._on_boot("api", registry)

    async def on_worker_boot(self, registry: Any, engine: Any, settings: object) -> None:
        self.calls.append(("on_worker_boot", registry))
        if self._on_boot is not None:
            self._on_boot("worker", registry)

    def workflows(self, namespace: str | None) -> list[type]:
        self.calls.append(("workflows", namespace))
        return list(self._workflows)

    def activities(self, namespace: str | None) -> list[Callable[..., Any]]:
        self.calls.append(("activities", namespace))
        return list(self._activities)

    async def ensure_schedules(self, client: object) -> None:
        self.calls.append(("ensure_schedules", client))

    def migrations(self) -> ExtensionMigrations | None:
        return self._migrations

    async def nudge(self, kind: str, workspace_id: str) -> None:
        self.calls.append(("nudge", (kind, workspace_id)))


@contextmanager
def installed_application_extension(
    extension: object | None,
) -> Iterator[None]:
    """Make `extension` the installed application extension inside the block
    (`None`: none installed), then put back whatever was there."""
    from tamtree_server.workspaces.application import override_application_extension

    restore = override_application_extension(extension)
    try:
        yield
    finally:
        restore()
