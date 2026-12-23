"""Acceptance: `tamtree seed --dev` — a second run creates no
duplicates, login with the printed credentials shows the populated
gallery, and the verb exits non-zero under `TAMTREE_ENV=prod` before
touching anything (boot-refusal pattern)."""

import io
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.cli import main as cli_main
from tamtree_server.platform.app import create_app
from tamtree_server.templates.seed import (
    DEV_API_KEY_NAME,
    DEV_EMAIL,
    DEV_PASSWORD,
    HIL_CREW_NAME,
    HIL_SCRIPTED_PROFILE,
    HIL_TOOL_NAME,
    STRUCTURED_CREW_NAME,
    default_examples_dir,
    flow_corpus_dir,
    seed_dev,
)
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}


@pytest.fixture(scope="module")
def registry() -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    return reg


async def _dev_rows(engine: AsyncEngine, workspace_id: str) -> tuple[int, int, int, int]:
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        users = (
            await conn.execute(
                text("SELECT count(*) FROM users WHERE email = :email"), {"email": DEV_EMAIL}
            )
        ).scalar_one()
        memberships = (
            await conn.execute(
                text("SELECT count(*) FROM workspace_memberships WHERE workspace_id = :ws"),
                {"ws": workspace_id},
            )
        ).scalar_one()
        flows = (
            await conn.execute(
                text("SELECT count(*) FROM flows WHERE workspace_id = :ws"), {"ws": workspace_id}
            )
        ).scalar_one()
        profiles = (
            await conn.execute(
                text("SELECT count(*) FROM model_profiles WHERE workspace_id = :ws"),
                {"ws": workspace_id},
            )
        ).scalar_one()
    return int(users), int(memberships), int(flows), int(profiles)


async def test_seed_twice_creates_no_duplicates(
    admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    # seed runs as the dev-compose DB owner (`tamtree`); admin mirrors that
    corpus = len(list(flow_corpus_dir().glob("*.flow.json")))
    assert corpus >= 5  # Golden corpus

    first = await seed_dev(admin_engine, registry, ollama=True, out=io.StringIO())
    second = await seed_dev(admin_engine, registry, ollama=True, out=io.StringIO())

    # The seed installs the corpus plus two fixtures beyond it: the
    # crew-HiL demo crew (its own flow + scripted model profile) and the
    # member-events demo crew (its flow + a lead and a member profile), and the
    #  web-fetch demo crew (its flow + one profile), the loop guard demo crew
    # (its flow + one profile), and the answer-shape demo (a crew and the
    # pipeline that runs it + one profile).
    total_flows = corpus + 6
    assert second.workspace_id == first.workspace_id
    assert second.user_id == first.user_id
    assert first.flows_created + first.flows_existing == total_flows
    assert second.flows_created == 0
    assert second.flows_existing == total_flows
    assert second.profiles_created == 0
    # FakeModel + Ollama + Scripted HiL + Scripted delegation + Scripted member
    # + Scripted web fetch + Scripted loop guard + Scripted answer shape
    assert second.profiles_existing == 8

    users, memberships, flows, profiles = await _dev_rows(admin_engine, first.workspace_id)
    assert (users, memberships, flows, profiles) == (1, 1, total_flows, 8)


@pytest.mark.parametrize(
    "deleted",
    [
        "DELETE FROM flows WHERE workspace_id = :ws AND name = :flow",
        "DELETE FROM tools WHERE workspace_id = :ws",
        "DELETE FROM model_profiles WHERE workspace_id = :ws AND name = :profile",
    ],
)
async def test_seed_reconverges_after_a_hand_deleted_fixture_row(
    admin_engine: AsyncEngine, registry: PluginRegistry, deleted: str
) -> None:
    """A dev sandbox is where things get deleted by hand. Each piece of the
    crew-HiL fixture is keyed on its own name, so removing any one of them
    leaves the rest reusable — the flow-name-only guard used to re-insert the
    lead agent and hit `agents_workspace_id_name_key`, wedging `make
    bootstrap`."""
    first = await seed_dev(admin_engine, registry, out=io.StringIO())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": first.workspace_id}
        )
        await conn.execute(
            text(deleted),
            {"ws": first.workspace_id, "flow": HIL_CREW_NAME, "profile": HIL_SCRIPTED_PROFILE},
        )

    await seed_dev(admin_engine, registry, out=io.StringIO())

    async with admin_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": first.workspace_id}
        )
        counts = (
            await conn.execute(
                text(
                    "SELECT (SELECT count(*) FROM flows WHERE workspace_id = :ws AND name = :flow)"
                    " AS flows,"
                    " (SELECT count(*) FROM agents WHERE workspace_id = :ws AND name = :agent)"
                    " AS agents,"
                    " (SELECT count(*) FROM tools WHERE workspace_id = :ws AND name = :tool)"
                    " AS tools,"
                    " (SELECT count(*) FROM model_profiles WHERE workspace_id = :ws"
                    " AND name = :profile) AS profiles"
                ),
                {
                    "ws": first.workspace_id,
                    "flow": HIL_CREW_NAME,
                    "agent": f"{HIL_CREW_NAME} lead",
                    "tool": HIL_TOOL_NAME,
                    "profile": HIL_SCRIPTED_PROFILE,
                },
            )
        ).one()
        # The lead still runs on the scripted profile and still holds the tool
        # its script calls, whichever row was removed.
        wiring = (
            await conn.execute(
                text(
                    "SELECT p.name AS profile, t.name AS tool"
                    " FROM agents a"
                    " JOIN agent_versions v ON v.id = a.active_version_id"
                    " JOIN model_profiles p ON p.id = v.model_profile_id"
                    " JOIN agent_tools at ON at.agent_version_id = v.id"
                    " JOIN tools t ON t.id = at.tool_id"
                    " WHERE a.workspace_id = :ws AND a.name = :agent"
                ),
                {"ws": first.workspace_id, "agent": f"{HIL_CREW_NAME} lead"},
            )
        ).all()

    assert tuple(counts) == (1, 1, 1, 1)
    assert [(row.profile, row.tool) for row in wiring] == [(HIL_SCRIPTED_PROFILE, HIL_TOOL_NAME)]


@pytest.fixture
async def api(
    app_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(
        V1Deps(db=engine_role_engine, registry=registry, workspace_id=str(uuid.uuid4())),
        auth=AuthDeps(db=app_engine, jwt_secret="seed-test-secret-0123456789abcdef"),
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def test_printed_credentials_open_the_gallery(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    await seed_dev(admin_engine, registry, out=io.StringIO())

    login = await api.post(
        "/api/auth/login", json={"email": DEV_EMAIL, "password": DEV_PASSWORD}, headers=CSRF
    )
    assert login.status_code == 200, login.text
    assert login.json()["workspace_name"] == "Tamtree Dev"

    gallery = (await api.get("/api/flows")).json()
    names = [flow["name"] for flow in gallery["items"]]
    assert "Set fields with expressions" in names
    assert len(names) >= 5
    # seeded drafts are editable definitions, not empty shells
    seeded = next(f for f in gallery["items"] if f["name"] == "Set fields with expressions")
    assert seeded["step_count"] > 0  # The list sends a count, not the definition
    full = (await api.get(f"/api/flows/{seeded['id']}")).json()
    assert full["definition"]["nodes_in_order"][0] == "start"


async def test_seeded_key_carries_the_scopes_the_journey_needs(
    admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    # The first thing a developer does with the seeded key is
    # `tamtree push`, and `POST /v1/sync/import` is gated on `admin` — so a
    # non-admin seeded key would 403 the journey at step 6 (USER-GUIDE).
    summary = await seed_dev(admin_engine, registry, out=io.StringIO())

    async with admin_engine.begin() as conn:
        scopes = (
            await conn.execute(
                text(
                    "SELECT scopes FROM api_keys WHERE workspace_id = :ws"
                    " AND name = :name AND revoked_at IS NULL"
                ),
                {"ws": summary.workspace_id, "name": DEV_API_KEY_NAME},
            )
        ).scalar_one()

    assert set(scopes) == {"admin", "run:flow", "read:runs", "write:flows"}


def test_seed_refuses_prod(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAMTREE_ENV", "prod")
    assert cli_main(["seed", "--dev"]) != 0


def test_seed_installs_dev_plugins_before_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    # `make bootstrap`'s seed must editable-install TAMTREE_DEV_PLUGINS_DIR the
    # way the API and worker do, so discovery never meets a plugin whose entry
    # point is registered but whose package is not importable yet.
    import tamtree_server.plugins.boot as plugin_boot

    calls: list[str] = []

    class _Stop(Exception):
        pass

    def _install(settings: object) -> list[str]:
        calls.append("install")
        return []

    def _discover(self: PluginRegistry, *args: object, **kwargs: object) -> None:
        calls.append("discover")
        raise _Stop

    monkeypatch.setenv("TAMTREE_ENV", "dev")
    monkeypatch.setattr(plugin_boot, "install_dev_plugins", _install)
    monkeypatch.setattr(PluginRegistry, "discover", _discover)
    with pytest.raises(_Stop):
        cli_main(["seed", "--dev"])
    assert calls == ["install", "discover"]


def test_examples_dir_honors_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # The production image sets TAMTREE_EXAMPLES_DIR because a
    # --no-editable install can't resolve examples/ relative to the package.
    monkeypatch.setenv("TAMTREE_EXAMPLES_DIR", str(tmp_path))
    assert default_examples_dir() == tmp_path


def test_examples_dir_falls_back_to_source(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TAMTREE_EXAMPLES_DIR", raising=False)
    resolved = default_examples_dir()
    assert resolved.name == "examples"
    assert (flow_corpus_dir() / "kernel-smoke.flow.json").exists()


async def test_seeded_corpus_is_published_so_child_flow_steps_can_reference_it(
    admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """A Loop body, a Run Sub-workflow target and a Crew step each resolve
    against `resolve_published`, so a corpus of pure drafts leaves all three
    steps with nothing to point at — the editor's pickers offer every seeded
    flow disabled as "publish first". Version 1, active, on the first run."""
    summary = await seed_dev(admin_engine, registry, out=io.StringIO())

    async with admin_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": summary.workspace_id}
        )
        rows = (
            await conn.execute(
                text(
                    "SELECT f.name, v.version, v.status FROM flows f"
                    " JOIN flow_versions v ON v.id = f.active_version_id"
                    " WHERE f.workspace_id = :ws"
                ),
                {"ws": summary.workspace_id},
            )
        ).all()

    published = {row.name: (row.version, row.status) for row in rows}
    corpus = len(list(flow_corpus_dir().glob("*.flow.json")))
    # Every example, plus the crew a seeded Crew step runs; the other
    # demo crews stay drafts.
    assert len(published) == corpus + 1
    assert published[STRUCTURED_CREW_NAME] == (1, "published")
    assert published["Loop body"] == (1, "published")
    assert published["Support Assistant (crew)"] == (1, "published")


async def test_seed_resolves_a_corpus_stem_reference_to_the_real_flow_id(
    admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """`loop-while.flow.json` names its body the only way a flat JSON file can
    — `"flow_id": "loop-body"`, the other file's stem. Left unrewritten it is a
    flow id that never existed, and the run dies at plan time."""
    summary = await seed_dev(admin_engine, registry, out=io.StringIO())

    async with admin_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": summary.workspace_id}
        )
        body_id = (
            await conn.execute(
                text("SELECT id FROM flows WHERE workspace_id = :ws AND name = 'Loop body'"),
                {"ws": summary.workspace_id},
            )
        ).scalar_one()
        loop = (
            await conn.execute(
                text(
                    "SELECT f.draft_definition AS draft, v.definition AS published FROM flows f"
                    " JOIN flow_versions v ON v.id = f.active_version_id"
                    " WHERE f.workspace_id = :ws AND f.name = 'Loop while'"
                ),
                {"ws": summary.workspace_id},
            )
        ).one()

    def loop_target(definition: dict[str, object]) -> str:
        nodes = definition["nodes"]
        assert isinstance(nodes, list)
        node = next(n for n in nodes if n["type"] == "tamtree.loop")
        return str(node["params"]["flow_id"])

    assert loop_target(loop.draft) == str(body_id)
    # v1 must carry the resolved id too — the published copy is what runs.
    assert loop_target(loop.published) == str(body_id)


async def test_seed_repairs_a_sandbox_installed_before_the_rewrite(
    admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """The rewrite runs against pre-existing flows, not only ones created on
    this pass, so an older sandbox converges on the next `seed --dev` instead
    of needing its database dropped."""
    summary = await seed_dev(admin_engine, registry, out=io.StringIO())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": summary.workspace_id}
        )
        await conn.execute(
            text(
                "UPDATE flows SET draft_definition = jsonb_set(draft_definition,"
                " '{nodes,1,params,flow_id}', '\"loop-body\"')"
                " WHERE workspace_id = :ws AND name = 'Loop while'"
            ),
            {"ws": summary.workspace_id},
        )

    await seed_dev(admin_engine, registry, out=io.StringIO())

    async with admin_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": summary.workspace_id}
        )
        target = (
            await conn.execute(
                text(
                    "SELECT n->'params'->>'flow_id' FROM flows f,"
                    " jsonb_array_elements(f.draft_definition->'nodes') n"
                    " WHERE f.workspace_id = :ws AND f.name = 'Loop while'"
                    " AND n->>'type' = 'tamtree.loop'"
                ),
                {"ws": summary.workspace_id},
            )
        ).scalar_one()

    assert target != "loop-body"
    assert uuid.UUID(target)  # a real id, not the corpus stem
