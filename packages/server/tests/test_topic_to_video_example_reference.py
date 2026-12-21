"""The shipped `topic-to-video` worked example actually works.

`examples/packages/topic-to-video/` is the loop story's worked example: the
same job built twice, once on the implicit item fan-out and once on an explicit
`tamtree.loop`. It is a file a third party reads and copies, and the previous
build of this package shipped after validation but before anyone ran it — so
these tests read the **shipped YAML**, never a copy, and put it through the same
two checks the product applies:

- every flow validates against the **real registered node manifests**, so a
  param the palette does not have, or a graph rule the engine enforces, fails
  here rather than at install;
- every `{{ }}` expression in every flow resolves through the **real
  evaluator** against representative items, so a typo in a subscript path is
  caught here rather than three paid vendor calls into a run.

Execution is covered next door, in
`packages/engine/tests/test_topic_to_video_loop_run.py`: the shipped loop body
runs on a real Temporal workflow against a local fixture image API, which is
what proves the passes, the boundary crossing and `on_item_error: skip`. Only
the *paid* half — a real chat model behind Extract, a funded image key — is
left to the README's setup walkthrough.
"""

from __future__ import annotations

import base64
import io
import uuid
import zipfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.expressions.evaluator import ExpressionScope
from tamtree_engine.expressions.interpolate import resolve
from tamtree_engine.graph import validate_flow
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_kernel.flowdef import FlowDefinition
from tamtree_plugin_sdk import Item
from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.auth.session import AuthDeps
from tamtree_server.credentials.envelope import configure as configure_credentials
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}

REPO_ROOT = Path(__file__).resolve().parents[3]
FLOWS = REPO_ROOT / "examples" / "packages" / "topic-to-video" / "template" / "flows"
TEMPLATE = REPO_ROOT / "examples" / "packages" / "topic-to-video" / "template" / "template.yaml"

FLOW_NAMES = ("topic-to-video", "topic-to-video-loop", "generate-one-scene")


def _definition(name: str) -> FlowDefinition:
    document = yaml.safe_load((FLOWS / f"{name}.yaml").read_text())
    return FlowDefinition.model_validate(document["spec"])


def _manifests() -> dict[str, Any]:
    registry = PluginRegistry()
    registry.discover()
    return {node_name: impl.manifest for node_name, impl in registry.nodes().items()}


#: What each flow's steps actually see at run time, close enough to catch a
#: wrong subscript path. `scene` is one element of the Extract output's
#: `data.scenes`; `vendor` is the fal.ai POST reply shape; `asset` is a Save
#: Asset library record.
SCENE = {"scene_number": 1, "title": "Rain returns to the sea", "visual_prompt": "a storm"}
VENDOR = {"status": 200, "headers": {}, "body": {"images": [{"url": "https://cdn.test/1.png"}]}}
ASSET = {"id": "asset-1", "name": "Rain returns to the sea", "kind": "image"}


@pytest.mark.parametrize("name", FLOW_NAMES)
def test_the_flow_validates_against_the_real_node_manifests(name: str) -> None:
    validate_flow(_definition(name), _manifests())


@pytest.mark.parametrize("name", FLOW_NAMES)
def test_every_node_type_is_one_the_product_actually_registers(name: str) -> None:
    """No plugin, no custom node type — the whole point of the rebuild. A
    package naming a type nobody ships installs fine and fails at run time."""
    manifests = _manifests()
    for node in _definition(name).nodes:
        assert node.type in manifests, f"{name}: {node.type!r} is not a registered node"
        assert not node.type.startswith("falai."), f"{name}: {node.type!r} is a vendor node"


def test_the_template_lists_all_three_flows_and_no_plugin() -> None:
    spec = yaml.safe_load(TEMPLATE.read_text())["spec"]
    assert sorted(spec["resources"]) == sorted(f"flows/{name}.yaml" for name in FLOW_NAMES)
    assert [plugin["name"] for plugin in spec["requires"]["plugins"]] == [
        "tamtree-nodes",
        "tamtree-ai",
    ]
    assert spec["requires"]["credentials"] == [{"type": "api_key", "slot": "fal_ai"}]


def _resolved(value: Any, scope: ExpressionScope) -> Any:
    return resolve(value, scope)


def test_flow_one_expressions_resolve_against_representative_items() -> None:
    """Flow 1's steps, in order, each against the item its predecessor emits."""
    nodes = {node.id: node for node in _definition("topic-to-video").nodes}

    topic_item = Item.model_validate({"json": {"topic": "the water cycle"}})
    assert _resolved(nodes["scenes"].params["text"], ExpressionScope(item=topic_item)) == (
        "the water cycle"
    )

    scene_item = Item.model_validate({"json": SCENE})
    body = _resolved(nodes["generate_image"].params["body"], ExpressionScope(item=scene_item))
    assert body == {"prompt": "a storm", "image_size": "landscape_16_9"}

    vendor_item = Item.model_validate({"json": VENDOR})
    assert _resolved(nodes["fetch_image"].params["url"], ExpressionScope(item=vendor_item)) == (
        "https://cdn.test/1.png"
    )

    # The index recipe: the third scene's name comes from the third split item.
    scenes = [
        Item.model_validate({"json": dict(SCENE, scene_number=n, title=f"Scene {n}")})
        for n in (1, 2, 3)
    ]
    name = _resolved(
        nodes["save_image"].params["name"],
        ExpressionScope(
            item=Item.model_validate({"json": VENDOR}),
            item_index=2,
            node_items={"split_scenes": {"main": scenes}},
        ),
    )
    assert name == "Scene 3"

    asset_item = Item.model_validate({"json": ASSET})
    assert _resolved(nodes["load_image"].params["asset_id"], ExpressionScope(item=asset_item)) == (
        "asset-1"
    )


def test_flow_two_expressions_resolve_and_need_no_index_recipe() -> None:
    """The body puts the title back on the item, so the parent reads `$json`
    directly. That is not cosmetic: `on_item_error: skip` can drop a scene, and
    an index-based lookup would then name the wrong one."""
    body = {node.id: node for node in _definition("generate-one-scene").nodes}
    parent = {node.id: node for node in _definition("topic-to-video-loop").nodes}

    scene_item = Item.model_validate({"json": SCENE})
    assert _resolved(body["generate_image"].params["body"], ExpressionScope(item=scene_item)) == {
        "prompt": "a storm",
        "image_size": "landscape_16_9",
    }

    # The body's label step reads the pass's own trigger item — one item per
    # pass, so index 0 is the only index there is.
    fields = _resolved(
        body["label_image"].params["fields"],
        ExpressionScope(
            item=Item.model_validate({"json": VENDOR}),
            item_index=0,
            node_items={"start": {"main": [scene_item]}},
        ),
    )
    assert fields == {"title": "Rain returns to the sea"}

    labelled = Item.model_validate({"json": {"title": "Rain returns to the sea"}})
    assert _resolved(parent["save_image"].params["name"], ExpressionScope(item=labelled)) == (
        "Rain returns to the sea"
    )
    assert "$node(" not in str(parent["save_image"].params["name"])


def test_the_loop_names_its_body_and_isolates_a_failing_scene() -> None:
    parent = {node.id: node for node in _definition("topic-to-video-loop").nodes}
    loop = parent["per_scene"].params
    assert loop["flow_id"] == "generate-one-scene"  # rewritten to an id on install
    assert loop["mode"] == "for_each"
    assert loop["batch_size"] == 1  # one scene per pass = one budget per scene
    assert loop["on_item_error"] == "skip"

    body = _definition("generate-one-scene")
    assert body.nodes[0].type == "tamtree.subworkflow_trigger"
    # The body's last node in stored order is what the pass hands back, and it
    # must be one that carries the image attachment — Save Asset would not.
    assert body.nodes_in_order[-1] == "label_image"


def test_the_two_flows_differ_only_where_the_showcase_says_they_do() -> None:
    """The teaching claim: the tail is identical and only the middle changes.
    If someone edits one flow's tail and not the other's, this fails."""
    simple = {node.id: node for node in _definition("topic-to-video").nodes}
    resilient = {node.id: node for node in _definition("topic-to-video-loop").nodes}

    shared = ["topic", "scenes", "split_scenes", "load_image", "slideshow", "save_video"]
    for node_id in shared:
        assert simple[node_id].type == resilient[node_id].type
        assert simple[node_id].params == resilient[node_id].params, node_id

    # `save_image` differs in exactly one param, the name expression.
    assert simple["save_image"].type == resilient["save_image"].type
    differing = {
        key
        for key in set(simple["save_image"].params) | set(resilient["save_image"].params)
        if simple["save_image"].params.get(key) != resilient["save_image"].params.get(key)
    }
    assert differing == {"name"}

    # The vendor calls live inline in one flow and inside the body in the other.
    assert "generate_image" in simple and "generate_image" not in resilient
    assert "per_scene" in resilient and "per_scene" not in simple


def test_both_vendor_calls_set_an_explicit_timeout_and_use_the_credential() -> None:
    """The sizing claim the README makes only holds if the flows actually say
    what their budget is; and a literal key in `headers` would fail the package
    secret scan, which is why `auth: credential` exists."""
    for flow_name, node_id in (
        ("topic-to-video", "generate_image"),
        ("generate-one-scene", "generate_image"),
    ):
        node = next(n for n in _definition(flow_name).nodes if n.id == node_id)
        assert node.params["auth"] == "credential"
        assert node.credentials == {"api_key": "fal_ai"}
        assert node.settings.timeout_s is not None
        assert "headers" not in node.params  # nothing hand-rolled alongside the credential

    # Flow 1's single step pays for all five images, so its budget is larger.
    inline = next(n for n in _definition("topic-to-video").nodes if n.id == "generate_image")
    per_pass = next(n for n in _definition("generate-one-scene").nodes if n.id == "generate_image")
    assert inline.settings.timeout_s is not None and per_pass.settings.timeout_s is not None
    assert inline.settings.timeout_s > per_pass.settings.timeout_s


# -- the package installs, and the loop lands wired ---------------------------


@pytest.fixture
def installer_app(app_engine: AsyncEngine) -> FastAPI:
    crypto = EnvelopeCrypto(b"\x07" * 32)
    configure_credentials(engine=app_engine, crypto=crypto)
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
            crypto=crypto,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="topic-to-video-secret-0123456789ab"),
    )


@pytest.fixture
async def installer(installer_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=installer_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Showcase installer",
                "email": f"ttv-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


def _package_zip() -> bytes:
    root = TEMPLATE.parent
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path in sorted(root.rglob("*.yaml")):
            archive.writestr(str(path.relative_to(root)), path.read_text())
    return buffer.getvalue()


async def test_the_package_installs_and_the_loop_points_at_the_installed_body(
    installer: httpx.AsyncClient,
) -> None:
    """Installed from the shipped files, not a copy: all three flows arrive and
    the parent's Loop points at the body *as installed here*. Until the loop
    reference joined the template rewrite, this package installed happily and
    then failed on its first pass — which is the failure this test exists to
    keep out."""
    package = _package_zip()
    key = await installer.post(
        "/api/credentials",
        json={"name": "fal.ai", "type": "api_key", "data": {"api_key": "Key sk-test"}},
        headers=CSRF,
    )
    assert key.status_code == 201, key.text

    inspect = await installer.post(
        "/api/templates/inspect",
        json={"data_base64": base64.b64encode(package).decode()},
        headers=CSRF,
    )
    assert inspect.status_code == 200, inspect.text
    assert [slot["slot"] for slot in inspect.json()["credentials"]] == ["fal_ai"]

    imported = await installer.post(
        "/api/templates/import",
        json={
            "data_base64": base64.b64encode(package).decode(),
            "credentials": {"fal_ai": key.json()["id"]},
        },
        headers=CSRF,
    )
    assert imported.status_code == 201, imported.text
    created = imported.json()
    assert set(created["flows"]) == set(FLOW_NAMES)

    parent = await installer.get(f"/api/flows/{created['flows']['topic-to-video-loop']}")
    assert parent.status_code == 200, parent.text
    loop_step = next(
        node for node in parent.json()["definition"]["nodes"] if node["type"] == "tamtree.loop"
    )
    assert loop_step["params"]["flow_id"] == created["flows"]["generate-one-scene"]

    # The body arrives as a draft — which is exactly why the README's
    # setup says to publish it before running the parent.
    body = await installer.get(f"/api/flows/{created['flows']['generate-one-scene']}")
    assert body.json()["published_version"] == 0
    vendor_step = next(
        node for node in body.json()["definition"]["nodes"] if node["id"] == "generate_image"
    )
    assert vendor_step["credentials"]["api_key"] == key.json()["id"]
