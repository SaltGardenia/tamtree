"""Plugin manifest — every plugin package ships a `tamtree-plugin.toml`.

Loading convention: the manifest lives inside the plugin's root import package
(`importlib.resources.files(root_package) / "tamtree-plugin.toml"`), which
works identically for wheels and editable installs.
"""

import re
import tomllib
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from tamtree_plugin_sdk.groups import (
    GROUP_CHUNK_ENRICHERS,
    GROUP_CHUNKERS,
    GROUP_CREDENTIAL_PROVIDERS,
    GROUP_CREDENTIAL_SETUP,
    GROUP_CREDENTIAL_TYPES,
    GROUP_CURATED_BACKENDS,
    GROUP_DOCUMENT_PARSERS,
    GROUP_EMBEDDING_PROVIDERS,
    GROUP_EVAL_JUDGES,
    GROUP_FUNCTION_PROVIDERS,
    GROUP_GUARDRAILS,
    GROUP_KNOWLEDGE_PROVIDERS,
    GROUP_KNOWLEDGE_SOURCES,
    GROUP_MEMORY_STORES,
    GROUP_MODEL_PROVIDERS,
    GROUP_NODES,
    GROUP_PLUGINS,
    GROUP_QUERY_TRANSFORMS,
    GROUP_RECORD_SOURCES,
    GROUP_RERANKERS,
    GROUP_SEARCH_PROVIDERS,
    GROUP_SKILL_SOURCES,
    GROUP_TELEMETRY_EXPORTERS,
    GROUP_TOOLBOX_IMAGES,
    GROUP_TOOLS,
    GROUP_VECTOR_STORES,
)
from tamtree_plugin_sdk.licensing import warn_if_not_spdx

# `database` gates `HostServices.db()`, the one host service that can
# defeat FORCE RLS — a superuser connection ignores it. Like the other three it
# is an install-time declaration, not a runtime jail; what it buys is
# that the boot inventory and the marketplace listing tell the truth about which
# plugins asked for raw database access.
Permission = Literal["network", "secrets", "filesystem", "database"]

KIND_BY_GROUP: dict[str, str] = {
    GROUP_NODES: "node",
    GROUP_TOOLS: "tool",
    GROUP_GUARDRAILS: "guardrail",
    GROUP_EVAL_JUDGES: "eval_judge",
    GROUP_MEMORY_STORES: "memory_store",
    GROUP_SKILL_SOURCES: "skill_source",
    GROUP_KNOWLEDGE_SOURCES: "knowledge_source",
    GROUP_VECTOR_STORES: "vector_store",
    GROUP_EMBEDDING_PROVIDERS: "embedding_provider",
    GROUP_RERANKERS: "reranker",
    GROUP_CREDENTIAL_PROVIDERS: "credential_provider",
    GROUP_CREDENTIAL_TYPES: "credential_type",
    GROUP_CREDENTIAL_SETUP: "credential_setup",
    GROUP_CURATED_BACKENDS: "curated_backend",
    GROUP_TELEMETRY_EXPORTERS: "telemetry_exporter",
    GROUP_FUNCTION_PROVIDERS: "function_provider",
    GROUP_RECORD_SOURCES: "record_source",
    GROUP_KNOWLEDGE_PROVIDERS: "knowledge_provider",
    GROUP_DOCUMENT_PARSERS: "document_parser",
    GROUP_CHUNKERS: "chunker",
    GROUP_CHUNK_ENRICHERS: "chunk_enricher",
    GROUP_QUERY_TRANSFORMS: "query_transform",
    GROUP_SEARCH_PROVIDERS: "search_provider",
    GROUP_TOOLBOX_IMAGES: "toolbox_image",
    GROUP_MODEL_PROVIDERS: "model_provider",
    GROUP_PLUGINS: "plugin",
}


# Substrings that make a settings key secret-shaped. Declared settings
# resolve from the process environment and are written, by name, into the boot
# inventory — both correct for deployment config and wrong for secrets, which
# belong in the credential system with envelope encryption and a decrypt audit.
_SECRET_SHAPED: tuple[str, ...] = ("KEY", "SECRET", "TOKEN", "PASSWORD", "DSN")

_NON_ALNUM = re.compile(r"[^A-Z0-9]+")


def plugin_settings_prefix(name: str) -> str:
    """The env-var prefix a plugin's declared settings must carry.

    One helper so the validator, the docs and the scaffold cannot disagree about
    what a plugin's namespace is. `acme.tickets-source` → `TAMTREE_PLUGIN_ACME_TICKETS_SOURCE_`.
    """
    slug = _NON_ALNUM.sub("_", name.upper()).strip("_")
    return f"TAMTREE_PLUGIN_{slug}_"


class PluginManifestError(Exception):
    """A tamtree-plugin.toml is missing, unparsable, or invalid."""


class PluginContracts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sdk: str  # semver requirement the plugin was built against, e.g. "^1.0"


class PluginCapabilities(BaseModel):
    model_config = ConfigDict(extra="forbid")

    permissions: list[Permission] = Field(default_factory=list)
    egress_allowlist: list[str] = Field(default_factory=list)
    # Deployment config a plugin reads through `host.setting()` — its
    # service URL, a timeout, a feature toggle. Declared here so a third party's
    # config no longer needs a core commit to join the allowlist, and so the boot
    # inventory can name what an instance's plugins are configured by. The
    # namespace check needs the plugin's name and so lives on `PluginManifest`.
    settings: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _egress_requires_network(self) -> "PluginCapabilities":
        if self.egress_allowlist and "network" not in self.permissions:
            raise ValueError(
                "egress_allowlist declared without the 'network' permission — "
                "undeclared capability use is refused"
            )
        return self

    @model_validator(mode="after")
    def _settings_are_not_secret_shaped(self) -> "PluginCapabilities":
        """Refuse a settings key that looks like a secret.

        Shape rather than intent, deliberately: the check cannot know what a
        value holds, and a plugin author reaching for `..._API_KEY` here is
        reaching for the wrong home. Env vars are readable from the process, are
        not encrypted at rest, and are never decrypt-audited.
        """
        for key in self.settings:
            hit = next((word for word in _SECRET_SHAPED if word in key), None)
            if hit is not None:
                raise ValueError(
                    f"settings key {key!r} contains {hit!r} and is refused — declared "
                    "settings are deployment config, read from the environment and "
                    "listed by name in the boot inventory. A secret belongs in the "
                    "credential system: declare a credential type and require it on "
                    "the extension's manifest instead"
                )
        duplicates = sorted({key for key in self.settings if self.settings.count(key) > 1})
        if duplicates:
            raise ValueError(f"settings declares {duplicates} more than once")
        return self


class PluginManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    version: str
    kinds: list[str]
    contracts: PluginContracts
    capabilities: PluginCapabilities = PluginCapabilities()
    entry_points: dict[str, str] = Field(default_factory=dict)
    # Marketplace lifecycle metadata (append-only). Optional so every
    # earlier manifest still validates; the registry listing renders these.
    license: str | None = None
    publisher: str | None = None
    homepage: str | None = None
    repository: str | None = None

    @model_validator(mode="after")
    def _warn_non_spdx_license(self) -> "PluginManifest":
        warn_if_not_spdx(self.license, source=f"plugin {self.name!r}")
        return self

    @model_validator(mode="after")
    def _settings_are_namespaced(self) -> "PluginManifest":
        """Every declared settings key sits under this plugin's prefix.

        Two things at once: a plugin cannot claim a core key (`TAMTREE_QDRANT_URL`
        stays the server's), and two plugins cannot collide by accident, since
        the prefix is derived from a name the registry already keeps unique.
        """
        prefix = plugin_settings_prefix(self.name)
        stray = [key for key in self.capabilities.settings if not key.startswith(prefix)]
        if stray:
            raise ValueError(
                f"settings keys {sorted(stray)} are outside this plugin's namespace — "
                f"every declared key must start with {prefix!r}. The prefix is what stops "
                "a plugin claiming a core setting or colliding with another plugin"
            )
        return self

    @classmethod
    def from_toml(cls, text: str, *, source: str = "tamtree-plugin.toml") -> "PluginManifest":
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            raise PluginManifestError(f"{source}: not valid TOML: {exc}") from exc
        plugin_table = data.get("plugin")
        if not isinstance(plugin_table, dict):
            raise PluginManifestError(f"{source}: missing [plugin] table")
        try:
            return cls.model_validate(
                {
                    "name": plugin_table.get("name"),
                    "version": plugin_table.get("version"),
                    "kinds": plugin_table.get("kinds"),
                    "license": plugin_table.get("license"),
                    "publisher": plugin_table.get("publisher"),
                    "homepage": plugin_table.get("homepage"),
                    "repository": plugin_table.get("repository"),
                    "contracts": data.get("contracts"),
                    "capabilities": data.get("capabilities", {}),
                    "entry_points": data.get("entry_points", {}),
                }
            )
        except ValidationError as exc:
            raise PluginManifestError(f"{source}: invalid manifest: {exc}") from exc
