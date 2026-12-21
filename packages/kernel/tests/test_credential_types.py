"""Credential types are data, contributable by either carrier."""

from importlib.metadata import EntryPoint
from pathlib import Path

import pytest
from tamtree_kernel import PluginRefusedError, PluginRegistry
from tamtree_kernel.resources import TemplateManifest
from tamtree_plugin_sdk import CredentialFieldSpec, CredentialTypeSpec
from tamtree_plugin_sdk.groups import ENTRY_POINT_GROUPS, GROUP_CREDENTIAL_TYPES
from tamtree_plugin_sdk.plugin_manifest import KIND_BY_GROUP
from tamtree_plugin_sdk.tiers import SUPPORTED_TIERS

DATA = Path(__file__).parent / "data"


def _spec(type_: str = "acme_api") -> CredentialTypeSpec:
    return CredentialTypeSpec(
        type=type_,
        display_name="Acme API",
        description="Token for the Acme API.",
        auth_kind="bearer",
        fields=[CredentialFieldSpec(name="token", label="Token", secret=True)],
    )


# -- the group -----------------------------------------------------------------


def test_the_group_is_standardized_declared_and_kinded() -> None:
    assert GROUP_CREDENTIAL_TYPES in ENTRY_POINT_GROUPS
    assert KIND_BY_GROUP[GROUP_CREDENTIAL_TYPES] == "credential_type"
    assert SUPPORTED_TIERS[GROUP_CREDENTIAL_TYPES] == frozenset({"declarative", "code"})


def test_the_spec_is_the_same_class_the_server_re_exports() -> None:
    """The `tamtree-plugin-sdk` re-export convention: one class, two import paths,
    so a plugin's spec satisfies the server's checks."""
    from tamtree_server.credentials.builtin_types import CredentialTypeSpec as ServerSpec

    assert CredentialTypeSpec is ServerSpec


# -- registration --------------------------------------------------------------


def test_a_spec_registers_and_is_looked_up_as_data() -> None:
    registry = PluginRegistry()
    registry.register(GROUP_CREDENTIAL_TYPES, "acme_api", _spec(), plugin="tamtree-acme")
    assert registry.credential_types()["acme_api"].display_name == "Acme API"
    assert registry.credential_type_plugins()["acme_api"] == "tamtree-acme"


def test_a_non_spec_under_the_group_is_refused() -> None:
    """This group carries data; a class here is an authoring mistake worth naming."""

    class NotASpec:
        pass

    registry = PluginRegistry()
    with pytest.raises(PluginRefusedError, match="not a CredentialTypeSpec"):
        registry.register(GROUP_CREDENTIAL_TYPES, "acme_api", NotASpec(), plugin="p")


def test_a_type_name_mismatch_is_refused() -> None:
    registry = PluginRegistry()
    with pytest.raises(PluginRefusedError, match="spec declares type 'acme_api'"):
        registry.register(GROUP_CREDENTIAL_TYPES, "typo", _spec(), plugin="p")


def test_two_plugins_contributing_the_same_name_is_refused_not_resolved() -> None:
    """The deliberate asymmetry with knowledge sources, where code wins a clash:
    types have no privilege ordering to appeal to, so ambiguity is an error."""
    registry = PluginRegistry()
    registry.register(GROUP_CREDENTIAL_TYPES, "acme_api", _spec(), plugin="tamtree-acme")
    with pytest.raises(PluginRefusedError) as excinfo:
        registry.register(GROUP_CREDENTIAL_TYPES, "acme_api", _spec(), plugin="tamtree-other")
    message = str(excinfo.value)
    assert "tamtree-acme" in message and "tamtree-other" in message


def test_re_registering_from_the_same_plugin_is_allowed() -> None:
    """Idempotent discovery must not look like a clash."""
    registry = PluginRegistry()
    for _ in range(2):
        registry.register(GROUP_CREDENTIAL_TYPES, "acme_api", _spec(), plugin="tamtree-acme")
    assert list(registry.credential_types()) == ["acme_api"]


def test_a_credential_types_plugin_is_discovered_end_to_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.syspath_prepend(str(DATA / "credtype_plugin"))
    registry = PluginRegistry()
    registry.discover(
        lambda: [
            EntryPoint(
                name="acme_api",
                value="tamtree_credtype:ACME_API",
                group=GROUP_CREDENTIAL_TYPES,
            )
        ]
    )
    assert registry.credential_types()["acme_api"].auth_kind == "bearer"


# -- the declarative carrier ---------------------------------------------------


def test_a_template_package_can_carry_credential_types() -> None:
    """Deliberately a list on the package, not an eighth ResourceKind: a
    credential type is install-time vocabulary, not something a user CRUDs."""
    manifest = TemplateManifest.model_validate(
        {
            "apiVersion": "tamtree.dev/v1",
            "kind": "Template",
            "metadata": {"name": "acme-suite"},
            "spec": {"credential_types": [_spec().model_dump()]},
        }
    )
    assert manifest.spec.credential_types[0].type == "acme_api"


def test_a_package_without_credential_types_still_parses() -> None:
    """Append-only: every pre-existing template.yaml is unaffected."""
    manifest = TemplateManifest.model_validate(
        {"apiVersion": "tamtree.dev/v1", "kind": "Template", "metadata": {"name": "old"}}
    )
    assert manifest.spec.credential_types == []


def test_an_unknown_field_in_a_contributed_spec_is_refused() -> None:
    """A typo would otherwise silently drop a field the author expected collected."""
    with pytest.raises(ValueError, match=r"extra_inputs_not_permitted|Extra inputs"):
        CredentialTypeSpec.model_validate(
            {
                "type": "acme_api",
                "display_name": "Acme",
                "description": "",
                "auth_kind": "bearer",
                "feilds": [],
            }
        )


# -- field defaults (CONTRACTS_VERSION 1.28.0) ---------------------------------


def test_a_field_default_round_trips_and_is_optional() -> None:
    """A spec written before 1.28.0 keeps validating; `default` is just absent."""
    field = CredentialFieldSpec(name="token_url", label="Token URL", default="https://idp/token")
    assert field.default == "https://idp/token"
    assert CredentialFieldSpec(name="token", label="Token").default is None

    spec = CredentialTypeSpec(
        type="acme_oauth",
        display_name="Acme",
        description="OAuth2 access to Acme.",
        auth_kind="oauth2",
        fields=[field],
    )
    assert CredentialTypeSpec.model_validate(spec.model_dump()).fields[0].default == field.default
