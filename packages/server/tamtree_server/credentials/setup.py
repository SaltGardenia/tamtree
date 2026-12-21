"""Credential setup — rendering a credential type's setup steps.

The steps are data on the spec (`CredentialTypeSpec.setup`, or the defaults
`effective_setup()` derives); this module is the host's half:

- **Providers.** Built-ins merge with `tamtree.credential_setup` contributions,
  and a name clash stops the boot — a provider is what a user follows into their
  own cloud account, so a silent shadow is not an option.
- **The boot check.** A step naming a provider that is not installed, or that
  does not serve the step's type, is a misconfiguration nobody would otherwise
  see until a user opened that step. It stops the boot instead.
- **Rendering.** A step's blocks are its static `blocks` with `{field}` and
  `{credential_id}` filled in, then whatever its provider computes. Only
  non-secret fields reach either: everything rendered goes to a browser.
- **`setup_pending`.** The first setup step a credential has not done yet,
  which is how the listing knows a credential is half-made.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import TypeAdapter
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.credential_setup import (
    CredentialSetupProvider,
    CredentialSetupStep,
    SetupBlock,
)
from tamtree_plugin_sdk.credential_types import CredentialTypeSpec

from tamtree_server.credentials.builtin_types import merged_credential_types
from tamtree_server.credentials.setup_aws import AwsRoleSetupProvider

__all__ = [
    "BUILTIN_SETUP_PROVIDERS",
    "CredentialSetupMisconfigured",
    "HostSetupContext",
    "invalid_choice",
    "merged_setup_providers",
    "needs_fields",
    "public_fields",
    "refuse_setup_misconfiguration",
    "render_step",
    "setup_pending",
]

BUILTIN_SETUP_PROVIDERS: dict[str, CredentialSetupProvider] = {
    AwsRoleSetupProvider.name: AwsRoleSetupProvider(),
}

_BLOCKS: TypeAdapter[list[SetupBlock]] = TypeAdapter(list[SetupBlock])
_TOKEN = re.compile(r"\{([a-z_][a-z0-9_]*)\}")


class CredentialSetupMisconfigured(RuntimeError):
    """A setup provider clashes with a built-in, or a step names one that cannot
    serve it. Raised at boot."""


def merged_setup_providers(
    registry: PluginRegistry | None = None,
) -> dict[str, CredentialSetupProvider]:
    merged = dict(BUILTIN_SETUP_PROVIDERS)
    if registry is not None:
        merged.update(registry.credential_setup_providers())
    return merged


def refuse_setup_misconfiguration(registry: PluginRegistry) -> None:
    """Stop the boot on a provider clash or a step whose provider cannot serve it."""
    for name in sorted(set(registry.credential_setup_providers()) & set(BUILTIN_SETUP_PROVIDERS)):
        raise CredentialSetupMisconfigured(
            f"a plugin contributes credential setup provider {name!r}, which is already "
            "built in — refused at boot. Rename the contributed provider."
        )
    providers = merged_setup_providers(registry)
    for spec in merged_credential_types(registry).values():
        for step in spec.effective_setup():
            if step.provider is None:
                continue
            provider = providers.get(step.provider)
            if provider is None:
                raise CredentialSetupMisconfigured(
                    f"credential type {spec.type!r} step {step.id!r} names setup provider "
                    f"{step.provider!r}, which is not installed — refused at boot"
                )
            if spec.type not in provider.credential_types:
                raise CredentialSetupMisconfigured(
                    f"credential type {spec.type!r} step {step.id!r} names setup provider "
                    f"{step.provider!r}, which does not serve that type — refused at boot"
                )


def public_fields(spec: CredentialTypeSpec, data: Mapping[str, str]) -> dict[str, str]:
    """The stored values of the spec's non-secret fields — all a setup step may show."""
    return {f.name: str(data.get(f.name, "")) for f in spec.fields if not f.secret}


def invalid_choice(spec: CredentialTypeSpec, data: Mapping[str, str]) -> str | None:
    """Why `data` cannot be stored, when a field that holds a step's choice
    (`SetupChoice.field`) is given a value the step does not offer. Empty is
    allowed: nothing chosen yet."""
    for step in spec.effective_setup():
        if step.choice is None or step.choice.field is None:
            continue
        value = str(data.get(step.choice.field, "")).strip()
        offered = [option.value for option in step.choice.options]
        if value and value not in offered:
            return f"credential field {step.choice.field!r} must be one of {offered}"
    return None


@dataclass
class HostSetupContext:
    """`SetupContext` for one stored credential."""

    credential_id: str
    workspace_id: str
    credential_type: str
    public_url: str
    public_fields: Mapping[str, str] = field(default_factory=dict)


def _fill(value: Any, values: Mapping[str, str]) -> Any:
    """Replace `{name}` for the names in `values`; leave any other braces alone,
    so a JSON snippet or a shell `${VAR}` in a static block survives."""
    if isinstance(value, str):
        return _TOKEN.sub(lambda m: values.get(m.group(1), m.group(0)), value)
    if isinstance(value, list):
        return [_fill(item, values) for item in value]
    if isinstance(value, dict):
        return {key: _fill(item, values) for key, item in value.items()}
    return value


async def render_step(
    step: CredentialSetupStep,
    ctx: HostSetupContext,
    choice: str | None,
    registry: PluginRegistry | None = None,
) -> list[SetupBlock]:
    values = {**ctx.public_fields, "credential_id": ctx.credential_id}
    blocks = _BLOCKS.validate_python(_fill(_BLOCKS.dump_python(step.blocks), values))
    if step.provider is not None:
        provider = merged_setup_providers(registry)[step.provider]
        if step.choice is not None:
            offered = {option.value for option in step.choice.options}
            if choice not in offered:
                # Nothing asked for, or nothing the step offers: what was last
                # chosen, when the choice is stored, else the default.
                stored = ctx.public_fields.get(step.choice.field or "")
                choice = stored if stored in offered else step.choice.default
        # Re-validated: a contributed provider's output goes to the browser, and
        # this is where its vocabulary (https links, bounded downloads) is held.
        blocks += _BLOCKS.validate_python(
            _BLOCKS.dump_python(await provider.render(ctx, step.id, choice))
        )
    return blocks


def setup_pending(
    spec: CredentialTypeSpec,
    data: Mapping[str, str] | None,
    oauth_status: str | None,
) -> str | None:
    """The id of the first setup step this credential has not done, or `None`.

    Create steps never count: they were answered before the credential existed.
    A `fields` step is done when its required fields are stored — or, when none
    of them is required, when any one is. `data` may be `None` for a type whose
    steps never look at fields, which spares the caller a decrypt.
    """
    required = {f.name for f in spec.fields if f.required}
    for step in spec.effective_setup():
        if step.stage == "create" or step.done_when == "never":
            continue
        if step.done_when == "authorized":
            if oauth_status != "connected":
                return step.id
            continue
        stored = data or {}
        wanted = [name for name in step.fields if name in required]
        filled = [bool(str(stored.get(name, "")).strip()) for name in wanted or step.fields]
        if not (all(filled) if wanted else any(filled)):
            return step.id
    return None


def needs_fields(spec: CredentialTypeSpec) -> bool:
    """Whether `setup_pending` reads stored fields for this type."""
    return any(
        step.stage == "setup" and step.done_when == "fields" for step in spec.effective_setup()
    )
