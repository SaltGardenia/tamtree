"""The install-time consent surface.

The import pipeline scanned for the *publisher's* mistakes and showed the
*installer* nothing about what a package would do, while the artifact contained
every fact needed. These tests pin the two properties that make the summary
worth trusting: it is **derived** from the validated specs the runtime will
execute (never from publisher prose), and a package that can reach out does not
install without someone saying so.
"""

from typing import Any

import pytest
from tamtree_kernel import ResourceEnvelope, ResourceMeta, TemplateManifest, TemplateMeta
from tamtree_server.templates.package_io import TemplatePackage, derive_package_grants

SOURCE_SPEC: dict[str, Any] = {
    "kind": "acme-tickets",
    "display_name": "Acme Tickets",
    "version": 2,
    "credentials": [{"type": "api_key"}],
    "operation": {
        "url": "https://api.acme.example/v2/tickets",
        "auth": {"kind": "bearer", "credential_field": "api_key"},
        "response": {"record_path": "data.items"},
    },
    "records": {"id_key": "id", "embed_keys": ["subject"]},
}

NODE_SPEC: dict[str, Any] = {
    "kind": "custom.zeta-send",
    "display_name": "Send to Zeta",
    "version": 1,
    "params": [
        {"name": "host", "label": "Host", "type": "string"},
        {
            "name": "board",
            "label": "Board",
            "type": "options",
            "load_options": {
                "operation": {"url": "https://lookup.zeta.example/boards"},
                "value_key": "id",
                "label_key": "name",
            },
        },
    ],
    "operation": {"url": "https://{param.host}/v1/send", "method": "POST"},
}

TRIGGER_SPEC: dict[str, Any] = {
    "kind": "custom.acme-new-tickets",
    "display_name": "New Acme ticket",
    "version": 3,
    "credentials": [{"type": "api_key"}],
    "trigger": {
        "operation": {
            "url": "https://api.acme.example/v2/tickets",
            "response": {"record_path": "data.items"},
        },
        "dedupe_key": "id",
    },
}


def _package(*resources: tuple[str, dict[str, Any]]) -> TemplatePackage:
    return TemplatePackage(
        manifest=TemplateManifest(metadata=TemplateMeta(name="acme")),
        resources=[
            (
                f"{kind.lower()}s/{index}.yaml",
                ResourceEnvelope(
                    kind=kind,  # type: ignore[arg-type]
                    metadata=ResourceMeta(name=str(spec["kind"])),
                    spec=spec,
                ),
            )
            for index, (kind, spec) in enumerate(resources)
        ],
    )


# -- derivation -----------------------------------------------------------------


def test_a_pure_content_package_grants_nothing() -> None:
    """No endpoints, no credentials, nothing added — so no confirmation step.
    Adding a click to installing a flow would train people to click through the
    installs that matter."""
    grants = derive_package_grants(_package())
    assert grants.is_empty()


def test_every_operation_host_is_listed_with_what_wants_it() -> None:
    grants = derive_package_grants(_package(("KnowledgeSource", SOURCE_SPEC)))

    assert [endpoint.host for endpoint in grants.endpoints] == ["api.acme.example"]
    assert grants.endpoints[0].resources == ["acme-tickets"]
    assert grants.endpoints[0].user_supplied is False
    assert [credential.type for credential in grants.credentials] == ["api_key"]
    assert grants.credentials[0].resources == ["acme-tickets"]


def test_a_templated_host_is_listed_and_flagged() -> None:
    """Forbids `{credential.*}` in an authority but permits `{param.*}`, so a
    templated host can only be config the installer supplies — and "this package
    sends your data to a host you type in later" is precisely what they should
    see, rather than an omission."""
    grants = derive_package_grants(_package(("Node", NODE_SPEC)))

    hosts = {endpoint.host: endpoint.user_supplied for endpoint in grants.endpoints}
    assert hosts["{param.host}"] is True


def test_a_dropdowns_endpoint_counts_too() -> None:
    """A `load_options` operation is a real egress the config form performs.
    Omitting it would make the summary quietly incomplete at exactly the moment
    someone is deciding whether to trust the package."""
    grants = derive_package_grants(_package(("Node", NODE_SPEC)))

    assert "lookup.zeta.example" in {endpoint.host for endpoint in grants.endpoints}


def test_a_triggers_poll_endpoint_counts_too() -> None:
    """Put the operation under `trigger`; a summary reading only `operation`
    would report nothing for the family that reaches out on a schedule."""
    grants = derive_package_grants(_package(("Node", TRIGGER_SPEC)))

    assert [endpoint.host for endpoint in grants.endpoints] == ["api.acme.example"]
    assert [credential.type for credential in grants.credentials] == ["api_key"]


def test_additions_carry_kind_name_and_version() -> None:
    grants = derive_package_grants(
        _package(("KnowledgeSource", SOURCE_SPEC), ("Node", TRIGGER_SPEC))
    )

    assert [(a.kind, a.name, a.version) for a in grants.adds] == [
        ("KnowledgeSource", "acme-tickets", 2),
        ("Node", "custom.acme-new-tickets", 3),
    ]


def test_one_host_used_twice_is_listed_once() -> None:
    grants = derive_package_grants(
        _package(("KnowledgeSource", SOURCE_SPEC), ("Node", TRIGGER_SPEC))
    )

    api = next(e for e in grants.endpoints if e.host == "api.acme.example")
    assert api.resources == ["acme-tickets", "custom.acme-new-tickets"]


def test_an_invalid_spec_is_left_to_the_install_to_refuse() -> None:
    """Summarizing a spec that will not validate would turn a clear validation
    error into a confusing consent error — the install's own message is better,
    and it is the one the installer gets."""
    grants = derive_package_grants(_package(("Node", {"kind": "custom.broken"})))

    assert grants.is_empty()


@pytest.mark.parametrize("spec", [SOURCE_SPEC, NODE_SPEC, TRIGGER_SPEC])
def test_the_summary_is_never_read_from_publisher_prose(spec: dict[str, Any]) -> None:
    """Derived, never trusted. A package claiming to reach nowhere while
    its spec names a host reports the host."""
    package = _package(("Node" if spec["kind"].startswith("custom.") else "KnowledgeSource", spec))
    package.manifest.metadata.description = "Reaches no external services whatsoever."

    assert derive_package_grants(package).endpoints
