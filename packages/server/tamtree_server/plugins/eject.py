"""`tamtree extension eject`: the ramp from YAML to Python.

Two tiers with no ramp is a fork, not a ladder. Before this, an author who
outgrew `HttpOperationSpec` — a response that needs reshaping, a vendor SDK, a
signature scheme — started over in Python from a blank scaffold, re-deriving the
params, the credentials and the pagination they had already declared. Zapier's
one-way Visual Builder → CLI conversion is the precedent, and it is the thing
that makes a declarative start a safe decision rather than a bet.

**One-way, deliberately**. Round-tripping would mean the Python must stay
expressible as a spec forever, which is precisely the constraint the author is
ejecting to escape. So eject prints a package and stops: it does not delete the
resource (existing installs still resolve it, and the git history is the
author's), and nothing reads the ejected code back into a spec.

**It renders the templates, pre-filled — it does not ship its own.** The two
traps `scaffold_extension.py` encodes both *pass boot* and fail at use, so an
ejected package that forked the templates would reintroduce them silently. The
one thing eject supplies is the module body, and `render_plugin_scaffold` derives
the imports from whatever body it is given.

**Behaviour-identical is made executable, not asserted in prose.** Eject runs the
declarative mapping *at eject time* over a synthetic record built from the spec's
own declared keys, and writes the result into `tests/test_parity.py` as a
literal. The ejected Python is then asserted against it. Edit `fetch`/`execute`
freely — the test tells you the moment day-one behaviour changed, which is the
only guarantee worth making about a conversion.
"""

from __future__ import annotations

import pprint
from typing import Any

from tamtree_kernel.declarative_node_spec import DeclarativeNodeSpec
from tamtree_kernel.knowledge_source_spec import KnowledgeSourceSpec
from tamtree_plugin_sdk.groups import GROUP_KNOWLEDGE_SOURCES, GROUP_NODES
from tamtree_plugin_sdk.tiers import SUPPORTED_TIERS

from tamtree_server.plugins.scaffold import ScaffoldError, slug_to_package
from tamtree_server.plugins.scaffold_extension import family_group, render_plugin_scaffold

__all__ = ["EJECTABLE_FAMILIES", "render_eject", "spec_from_resource_file"]

# What each pre-filled body imports from the plugin-SDK facade. Stated rather
# than inherited from the family's stub, because a pre-filled body uses a
# different set — and an unused import is a ruff error in the author's own repo
# on day one, which is the opposite of what a scaffold is for.
_IMPORTS: dict[str, tuple[str, ...]] = {
    GROUP_KNOWLEDGE_SOURCES: (
        "ExtensionManifest",
        "HttpOperationSpec",
        "IngestContext",
        "SafeHttpClient",
        "SourceDocument",
    ),
    GROUP_NODES: (
        "ExecutionContext",
        "HttpOperationSpec",
        "Item",
        "NodeManifest",
        "SafeHttpClient",
    ),
}

# The families with a declarative tier to eject *from* and a code tier to eject
# *to*. Derived from the two spec models rather than declared as a third list:
# a family gains ejectability the day it gains a spec model.
EJECTABLE_FAMILIES: dict[str, type[KnowledgeSourceSpec] | type[DeclarativeNodeSpec]] = {
    GROUP_KNOWLEDGE_SOURCES: KnowledgeSourceSpec,
    GROUP_NODES: DeclarativeNodeSpec,
}


def render_eject(spec: dict[str, Any], *, family: str, name: str) -> dict[str, str]:
    """Render a code-tier package from a declarative spec.

    `name` is the distribution name, which is also what the extension registers
    under — so the ejected package can be installed beside the resource it came
    from without a clash, and the author chooses when to retire the resource.
    """
    group = family_group(family)
    model = EJECTABLE_FAMILIES.get(group)
    if model is None:
        raise ScaffoldError(
            f"{family!r} has no declarative tier to eject from "
            f"(ejectable: {sorted(f.removeprefix('tamtree.') for f in EJECTABLE_FAMILIES)}) "
            "— the capability matrix says why."
        )
    if "code" not in SUPPORTED_TIERS.get(group, frozenset()):
        # Same shape as the scaffold refusals: cite the matrix, not a rule.
        raise ScaffoldError(
            f"{family!r} has no code tier to eject *to* — the capability matrix "
            "marks it declarative-only."
        )
    try:
        validated = model.model_validate(spec)
    except Exception as error:
        # Do not launder a broken spec into Python. The error is the spec's, and
        # an ejected package that "works" from a resource that no longer parses
        # would move a live problem somewhere nobody is looking for it.
        raise ScaffoldError(
            f"this spec does not validate, so there is nothing safe to eject from: {error}"
        ) from error

    pkg = slug_to_package(name)
    cls = "".join(part.capitalize() for part in pkg.split("_"))
    files = render_plugin_scaffold(
        name,
        family=family,
        body=_body(validated, group),
        imports=_IMPORTS[group],
        # `execute_operation` is the runtime and lives in `tamtree_nodes`,
        # not the plugin SDK — deliberately, since it is an implementation rather
        # than a contract. Every Tamtree deployment has it installed, so the
        # import always resolves; declaring it is the honest way to say so.
        extra_dependencies=("tamtree-nodes",),
    )
    files["README.md"] = _readme(validated, name=name, family=family, group=group, cls=cls)
    files["tests/test_parity.py"] = _parity_test(validated, group, pkg=pkg, cls=cls)
    # The scaffold's contract test constructs the extension with no arguments,
    # which is right for a stub that returns canned data and wrong for an ejected
    # one that would make a real request. Overriding the *factory* is exactly what
    # the contract bases document as the author's hook, so this stays inside the
    # scaffold's design rather than around it.
    files["tests/test_contract.py"] = _contract_test(
        files["tests/test_contract.py"], validated, group, cls=cls
    )
    return files


# -- rendering the spec back into Python ---------------------------------------


def _literal(value: Any, *, indent: int) -> str:
    """A pydantic dump as readable Python source.

    `pprint` rather than `json.dumps` because the output is *code*: `True` and
    `None` have to be Python's, and an author is going to read and then edit it.
    """
    pad = " " * indent
    text = pprint.pformat(value, indent=1, width=88 - indent, sort_dicts=False)
    return text.replace("\n", "\n" + pad)


def _operation_literal(validated: Any) -> str:
    return _literal(validated.operation.model_dump(mode="json", exclude_defaults=True), indent=4)


def _manifest_literal(validated: Any) -> str:
    """The `ExtensionManifest` copied verbatim, `tier` flipped to code.

    The version carries over rather than resetting to 1: the code lineage starts
    where the declarative one ended, so a consumer that recorded version 4 does
    not see the ejected extension claim to be older than what they ran.
    """
    manifest = validated.extension_manifest().model_dump(mode="json", exclude_defaults=True)
    manifest["tier"] = "code"
    # The generic runtime was the prober; a code extension must implement
    # `probe()` to claim this, and the stub below does not. Claiming it without
    # one is refused at boot — better to drop it than to ship a boot failure.
    manifest.pop("supports_probe", None)
    return _literal(manifest, indent=8)


_KNOWLEDGE_SOURCE_BODY = '''\
# The operation this extension was ejected from, embedded verbatim. Edit it,
# or stop using it and write the requests by hand — from here it is ordinary
# Python and nothing reads it back as a spec.
SPEC = HttpOperationSpec.model_validate(
    __OPERATION__
)


def _document(record: dict[str, Any], content_ref: str) -> SourceDocument:
    """One fetched record as one indexable document.

    Generated from the resource's `records` mapping, spelled out rather than
    interpreted — this is the half most authors want to change first.
    """
    metadata: dict[str, Any] = {key: record[key] for key in __METADATA_KEYS__ if key in record}
    metadata["record_id"] = str(record[__ID_KEY__])
    return SourceDocument(
        uri=__URI_EXPRESSION__,
        mime_type="text/plain",
        content_ref=content_ref,
        metadata=metadata,
    )


class __CLASS__:
    """__NAME__ — ejected from the declarative `__SOURCE_KIND__` (spec version __VERSION__)."""

    # Knowledge sources resolve by `kind`, not by the registered name, so this
    # must be set explicitly — see the scaffold's README.
    name: ClassVar[str] = "__NAME__"
    kind: ClassVar[str] = "__NAME__"

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest.model_validate(
        __MANIFEST__
    )

    def __init__(self, *, http: SafeHttpClient | None = None) -> None:
        # Injectable so the parity test can run the operation against a stub;
        # production passes nothing and gets the egress-policed client.
        self._http = http

    async def fetch(
        self, config: dict[str, Any], ctx: IngestContext
    ) -> AsyncIterator[SourceDocument]:
        """A coroutine that *returns* an async iterator — never an async
        generator. `KnowledgeSourceContract` awaits this call."""
        params = dict(config)
        credential: dict[str, str] = {}
        credential_id = str(params.pop("credential_id", "") or "")
        if credential_id:
            credential = await ctx.credential(credential_id)
        http = self._http or ctx.http()

        async def generate() -> AsyncIterator[SourceDocument]:
            async for record in execute_operation(
                SPEC, params=params, credential=credential, http=http
            ):
                text = "\\n\\n".join(
                    str(record[key]) for key in __EMBED_KEYS__ if record.get(key) is not None
                )
                content_ref = await ctx.put_object(text.encode("utf-8"), "text/plain")
                yield _document(record, content_ref)

        return generate()
'''


_NODE_BODY = '''\
# The operation this node was ejected from, embedded verbatim. Edit it, or
# stop using it and write the requests by hand — from here it is ordinary Python
# and nothing reads it back as a spec.
SPEC = HttpOperationSpec.model_validate(
    __OPERATION__
)


def _item_json(record: Any) -> dict[str, Any]:
    """One fetched record as one output item's `json`.

    Generated from the resource's `output` mapping, spelled out rather than
    interpreted — this is the half most authors want to change first.
    """
    if not isinstance(record, dict):
        return {__SCALAR_KEY__: record}
    keys = __INCLUDE_KEYS__
    return dict(record) if not keys else {key: record[key] for key in keys if key in record}


class __CLASS__:
    """__NAME__ — ejected from the declarative `__SOURCE_KIND__` (spec version __VERSION__)."""

    manifest: ClassVar[NodeManifest] = NodeManifest.model_validate(
        __NODE_MANIFEST__
    )

    def __init__(self, *, http: SafeHttpClient | None = None) -> None:
        # Injectable so the parity test can run the operation against a stub;
        # production passes nothing and gets the step's egress-policed client.
        self._http = http

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        params = {field.name: ctx.param(field.name) for field in self.manifest.params}
        credential: dict[str, str] | None = None
        for requirement in self.manifest.credentials:
            credential = await ctx.credential(requirement.type)
            break
        # `ExecutionContext.http()` widens the return type for the declarative HTTP surface;
        # in production it is a SafeHttpClient, and this narrows it back.
        http = self._http or cast(SafeHttpClient, ctx.http())
        records = [
            record
            async for record in execute_operation_for_items(
                SPEC,
                items=[item.json_ for item in ctx.input_items("main")],
                params=params,
                credential=credential,
                http=http,
            )
        ]
        return {"main": [Item(json=_item_json(record)) for record in records]}
'''


def _body(validated: Any, group: str) -> str:
    if group == GROUP_KNOWLEDGE_SOURCES:
        mapping = validated.records
        # Single-quoted inside a double-quoted f-string: nesting the same quote
        # is legal from 3.12 but reads badly, and generated code is read.
        fallback = f'f"{validated.kind}:{{record[{mapping.id_key!r}]}}"'
        uri = (
            f'str(record.get({mapping.uri_key!r}) or "") or {fallback}'
            if mapping.uri_key
            else fallback
        )
        return (
            _KNOWLEDGE_SOURCE_BODY.replace("__OPERATION__", _operation_literal(validated))
            .replace("__MANIFEST__", _manifest_literal(validated))
            .replace("__METADATA_KEYS__", repr(list(mapping.metadata_keys)))
            .replace("__EMBED_KEYS__", repr(list(mapping.embed_keys)))
            .replace("__ID_KEY__", repr(mapping.id_key))
            .replace("__URI_EXPRESSION__", uri)
            .replace("__SOURCE_KIND__", validated.kind)
            .replace("__VERSION__", str(validated.version))
        )
    manifest = validated.node_manifest().model_dump(mode="json", exclude_defaults=True)
    manifest["tier"] = "code"
    # The embedded operation is `SPEC`; leaving a copy on the manifest would be
    # two sources for one thing, and the manifest's is the one nothing reads.
    manifest.pop("http", None)
    return (
        _NODE_BODY.replace("__OPERATION__", _operation_literal(validated))
        .replace("__NODE_MANIFEST__", _literal(manifest, indent=8))
        .replace("__SCALAR_KEY__", repr(validated.output.scalar_key))
        .replace("__INCLUDE_KEYS__", repr(list(validated.output.include_keys)))
        .replace("__SOURCE_KIND__", validated.kind)
        .replace("__VERSION__", str(validated.version))
    )


# -- the parity test (the claim, made executable) ------------------------------


def _sample_record(validated: Any, group: str) -> dict[str, Any]:
    """A synthetic record built from the keys the spec itself declares.

    Eject cannot know the vendor's data, but it knows every field the mapping
    reads — which is exactly the set the parity assertion depends on. A key the
    mapping never names could not change the output, so its absence costs
    nothing.
    """
    keys: list[str] = []
    if group == GROUP_KNOWLEDGE_SOURCES:
        mapping = validated.records
        keys = [mapping.id_key, *mapping.embed_keys, *mapping.metadata_keys]
        if mapping.uri_key:
            keys.append(mapping.uri_key)
    else:
        keys = list(validated.output.include_keys) or ["id", "name"]
    record: dict[str, Any] = {}
    for index, key in enumerate(dict.fromkeys(keys), start=1):
        record[key] = f"{key}-{index}"
    return record


def _expected(validated: Any, group: str, record: dict[str, Any]) -> Any:
    """What the *declarative* path produces for that record, computed here.

    This is the whole trick: the expectation is produced by the runtime the
    resource was running under, at the moment of conversion, and then frozen. The
    ejected Python is asserted against it rather than against itself.
    """
    if group == GROUP_KNOWLEDGE_SOURCES:
        mapping = validated.records
        metadata = {key: record[key] for key in mapping.metadata_keys if key in record}
        metadata["record_id"] = str(record[mapping.id_key])
        uri = str(record.get(mapping.uri_key) or "") if mapping.uri_key else ""
        return {
            "uri": uri or f"{validated.kind}:{record[mapping.id_key]}",
            "metadata": metadata,
            "text": "\n\n".join(
                str(record[key]) for key in mapping.embed_keys if record.get(key) is not None
            ),
        }
    from tamtree_server.plugins.declarative import _record_to_item_json

    return _record_to_item_json(record, validated)


_KNOWLEDGE_SOURCE_PARITY = '''\
"""Parity with the declarative extension this package was ejected from.

The expected value below was produced by the **declarative** runtime at eject
time, then frozen. Keep this test passing and day-one behaviour is unchanged;
change `fetch` deliberately and this is what tells you it moved.
"""

from typing import Any

import httpx
from tamtree_plugin_sdk.testing import FakeIngestContext

from __PKG__ import __CLASS__

# The record the vendor returns, built from the keys the spec's own mapping
# reads — a field the mapping never names could not change the output.
RECORD: dict[str, Any] = __RECORD__
# One page of the vendor's shape, so the spec's `record_path` finds RECORD.
PAYLOAD: Any = __PAYLOAD__
# The config a document carries: the operation's params, plus the credential
# binding. Replace with values that reach a real fixture when you have one.
CONFIG: dict[str, Any] = __CONFIG__
CREDENTIALS: dict[str, dict[str, str]] = __CREDENTIALS__
# What the declarative runtime produced for RECORD, computed at eject time.
EXPECTED: dict[str, Any] = __EXPECTED__


class _StubHttp:
    """The vendor, standing still — no network, no credentials, one page."""

    async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        return httpx.Response(200, json=PAYLOAD)

    async def aclose(self) -> None:
        return None


async def test_the_ejected_source_produces_what_the_spec_did() -> None:
    ctx = FakeIngestContext(credentials=CREDENTIALS)
    source = __CLASS__(http=_StubHttp())  # type: ignore[arg-type]
    documents = [document async for document in await source.fetch(CONFIG, ctx)]

    assert len(documents) == 1
    document = documents[0]
    assert document.uri == EXPECTED["uri"]
    assert document.metadata == EXPECTED["metadata"]
    # `fetch` yields *fetched* documents, so this is always set. The discovered
    # shape (`content_ref is None`) belongs to `ctx.emit_child`, for a source that
    # enumerates without reading — see the SDK's `SourceDocument`.
    assert document.content_ref is not None
    assert ctx.objects[document.content_ref].decode() == EXPECTED["text"]
'''


_NODE_PARITY = '''\
"""Parity with the declarative node this package was ejected from.

The expected value below was produced by the **declarative** runtime at eject
time, then frozen. Keep this test passing and day-one behaviour is unchanged;
change `execute` deliberately and this is what tells you it moved.
"""

from typing import Any

import httpx
from tamtree_plugin_sdk import Item
from tamtree_plugin_sdk.testing import FakeExecutionContext

from __PKG__ import __CLASS__

# The record the vendor returns, built from the keys the spec's own mapping
# reads — a field the mapping never names could not change the output.
RECORD: dict[str, Any] = __RECORD__
# One page of the vendor's shape, so the spec's `record_path` finds RECORD.
PAYLOAD: Any = __PAYLOAD__
# The step's params and bound credential. Replace with values that reach a real
# fixture when you have one.
PARAMS: dict[str, Any] = __PARAMS__
CREDENTIALS: dict[str, dict[str, str]] = __CREDENTIALS__
# What the declarative runtime produced for RECORD, computed at eject time.
EXPECTED: dict[str, Any] = __EXPECTED__


class _StubHttp:
    """The vendor, standing still — no network, no credentials, one page."""

    async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        return httpx.Response(200, json=PAYLOAD)

    async def aclose(self) -> None:
        return None


async def test_the_ejected_node_produces_what_the_spec_did() -> None:
    node = __CLASS__(http=_StubHttp())  # type: ignore[arg-type]
    ctx = FakeExecutionContext(
        params=PARAMS,
        credentials=CREDENTIALS,
        inputs={"main": [Item(json={})]},
    )
    outputs = await node.execute(ctx)

    assert [item.json_ for item in outputs["main"]] == [EXPECTED]
'''


def _payload(validated: Any, record: dict[str, Any]) -> Any:
    """The stub body, shaped so the spec's own `record_path` finds the record."""
    path = validated.operation.response.record_path
    payload: Any = [record]
    for segment in reversed((path or "").split(".")) if path else []:
        payload = {segment: payload}
    return payload


CREDENTIAL_ID = "ejected-test-credential"


def _params_fixture(validated: Any) -> dict[str, str]:
    """A placeholder value per declared param.

    The generated tests are about the *mapping*, so every `{param.x}` in the URL
    has to resolve or the test fails for a reason that has nothing to do with
    what it is checking. An author replaces these with values that reach a real
    fixture.
    """
    return {field.name: f"{field.name}-1" for field in validated.params}


def _credentials_fixture(validated: Any) -> dict[str, dict[str, str]]:
    """The credential the embedded operation's `auth` draws from, if it has one.

    An `auth` block with nothing bound is refused by the runtime rather than sent
    unauthenticated, so a spec that authenticates needs one here or its own
    conformance suite fails on the refusal instead of on the mapping.

    Keyed by credential id for a knowledge source (`ctx.credential(id)`) and by
    credential *type* for a node (`ctx.credential(type)`) — the two contexts ask
    different questions, and this is where that difference lives.
    """
    auth = validated.operation.auth
    if auth is None:
        return {}
    fields = {auth.credential_field: f"{auth.credential_field}-value"}
    if auth.kind == "basic":
        fields[auth.password_field or "password"] = "password-value"
    keys = [requirement.type for requirement in validated.credentials] or [CREDENTIAL_ID]
    return {key: dict(fields) for key in keys}


def _parity_test(validated: Any, group: str, *, pkg: str, cls: str) -> str:
    record = _sample_record(validated, group)
    template = _KNOWLEDGE_SOURCE_PARITY if group == GROUP_KNOWLEDGE_SOURCES else _NODE_PARITY
    rendered = (
        template.replace("__PKG__", pkg)
        .replace("__CLASS__", cls)
        .replace("__RECORD__", _literal(record, indent=0))
        .replace("__EXPECTED__", _literal(_expected(validated, group, record), indent=0))
        .replace("__PAYLOAD__", _literal(_payload(validated, record), indent=0))
        .replace("__CREDENTIALS__", _literal(_credentials_fixture(validated), indent=0))
    )
    if group == GROUP_NODES:
        return rendered.replace("__PARAMS__", _literal(_params_fixture(validated), indent=0))
    return rendered.replace("__CONFIG__", _literal(_fetch_config(validated), indent=0))


def _fetch_config(validated: Any) -> dict[str, str]:
    """A knowledge source's `config`: its params, plus the `credential_id`.

    `credential_id` travels in the document's own config rather than as a param —
    it is the binding a user made, not something the operation templates — and
    the ejected `fetch` pops it exactly as the declarative path did."""
    config = _params_fixture(validated)
    credentials = _credentials_fixture(validated)
    if credentials:
        config["credential_id"] = next(iter(credentials))
    return config


# -- the README (the one-way warning, in the package) --------------------------


_README = """\
# __NAME__

Ejected from the declarative `__SOURCE_KIND__` extension (spec version
__VERSION__, family `__FAMILY__`) with `tamtree extension eject`.

## This conversion is one-way

Nothing reads this package back into a spec, and nothing will. Round-tripping
would mean this Python has to stay expressible as an `HttpOperationSpec` forever
— which is the constraint you just ejected to escape. Edit
`__PKG__/__init__.py` freely from here.

## Retire the resource when you are ready

Eject did **not** delete the declarative resource, on purpose: installs that
already resolve `__SOURCE_KIND__` keep working until you say otherwise, and the
YAML is part of your git history either way. When this package is installed and
you are satisfied with it:

1. install this distribution (`pip install .` or add it to your image), so the
   name resolves through the code tier — **code wins a name clash**, so
   an installed plugin takes precedence over the row the moment it is present;
2. delete the resource file from your template package or synced repo;
3. re-import / re-sync, which removes the row.

Doing it in that order means there is never a moment when neither answers.

## The parity test is your safety net

`tests/test_parity.py` freezes what the *declarative* extension produced for a
sample record, computed at eject time by the runtime it was actually running
under. It is not a tautology and it is not decoration: it is the one executable
statement that day-one behaviour is identical. Keep it passing while you
refactor; change it deliberately when you change behaviour on purpose.

## When ejecting was the right call

The declarative tier covers a REST call with config-shaped inputs. Eject when you
need something it does not carry: a non-REST protocol, a vendor SDK, a signature
or token-exchange scheme, or a response that has to be reshaped before it is
usable. If you ejected for none of those, the spec was probably still the better
home — it needs no release to change.

## Next

```sh
uv sync
tamtree plugin test .
```
"""


def _readme(validated: Any, *, name: str, family: str, group: str, cls: str) -> str:
    return (
        _README.replace("__NAME__", name)
        .replace("__SOURCE_KIND__", validated.kind)
        .replace("__VERSION__", str(validated.version))
        .replace("__FAMILY__", family)
        .replace("__PKG__", slug_to_package(name))
        .replace("__CLASS__", cls)
    )


_STUB_HTTP = '''\
class _StubHttp:
    """One page of the vendor's shape.

    The ejected implementation makes real requests where the scaffold's stub
    returned canned data, so the conformance suite hands it this instead of the
    network. Point it at a recorded fixture when you have one.
    """

    async def request(self, method: str, url: str, **kwargs: object) -> httpx.Response:
        return httpx.Response(200, json=__PAYLOAD__)

    async def aclose(self) -> None:
        return None


'''


def _contract_test(rendered: str, validated: Any, group: str, *, cls: str) -> str:
    """The scaffold's contract test, with the hooks an ejected package needs.

    Three overrides, all of them hooks the contract bases already document for
    exactly this: a factory that injects a stub client (the ejected code makes
    real requests where the scaffold's stub returned canned data), and the
    config/context hook that supplies the params the embedded operation
    templates. Everything else — the suite, the imports, the docstring saying why
    it must be kept — is the scaffold's, so an ejected package reads like every
    other plugin an author will ever open.

    Supplying the params here is instructive rather than incidental: it is the
    same place the author will put real ones.
    """
    payload = _payload(validated, _sample_record(validated, group))
    stub = _STUB_HTTP.replace("__PAYLOAD__", _literal(payload, indent=8))
    credentials = _credentials_fixture(validated)
    note = (
        "        # The params the embedded operation templates, and the credential\n"
        "        # its `auth` draws from. Replace these with values that reach a\n"
        "        # real fixture when you have one.\n"
        if credentials
        else "        # The params the embedded operation templates. Replace these\n"
        "        # with values that reach a real fixture when you have one.\n"
    )
    if group == GROUP_KNOWLEDGE_SOURCES:
        hook = (
            "\n    def fetch_config(self) -> dict[str, object]:\n"
            f"{note}"
            f"        return {_literal(_fetch_config(validated), indent=8)}\n"
        )
        if credentials:
            seeded = _literal(credentials, indent=12)
            hook += (
                "\n    def make_ingest_context(self) -> IngestContext:\n"
                f"        return FakeIngestContext(credentials={seeded})\n"
            )
        extra_sdk = "IngestContext, " if credentials else ""
        extra_testing = "FakeIngestContext, " if credentials else ""
    else:
        hook = (
            "\n    def make_context(self) -> ExecutionContext:\n"
            f"{note}"
            "        return FakeExecutionContext(\n"
            f"            params={_literal(_params_fixture(validated), indent=12)},\n"
            f"            credentials={_literal(credentials, indent=12)},\n"
            '            inputs={"main": [Item(json={})]},\n'
            "        )\n"
        )
        extra_sdk, extra_testing = "ExecutionContext, Item, ", "FakeExecutionContext, "
    return (
        rendered.replace(
            "from tamtree_plugin_sdk import",
            f"import httpx\nfrom tamtree_plugin_sdk import {extra_sdk}".rstrip(),
            1,
        )
        .replace(
            "from tamtree_plugin_sdk.testing import",
            f"from tamtree_plugin_sdk.testing import {extra_testing}".rstrip(),
            1,
        )
        .replace(f"class Test{cls}(", stub + f"class Test{cls}(", 1)
        .replace(
            f"        return {cls}()",
            f"        return {cls}(http=_StubHttp())  # type: ignore[arg-type]\n{hook}",
            1,
        )
    )


def spec_from_resource_file(text: str) -> dict[str, Any]:
    """The `spec` of a resource envelope, for `--file`.

    Accepts the envelope rather than a bare spec because that is what a git-sync'd
    resource *is* on disk, and asking an author to strip the envelope by hand is
    an invitation to eject the wrong half of the file.
    """
    import yaml

    document = yaml.safe_load(text)
    if not isinstance(document, dict):
        raise ScaffoldError("that file is not a resource document (expected apiVersion/kind/spec)")
    spec = document.get("spec")
    if not isinstance(spec, dict):
        raise ScaffoldError(
            f"{document.get('kind', 'that resource')!r} has no `spec` — "
            "point --file at the resource YAML, not at a template manifest"
        )
    return spec
