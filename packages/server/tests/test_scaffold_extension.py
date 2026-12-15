"""`tamtree new plugin` / `tamtree new extension --declarative`.

Most of these assert the two **traps**, and it is worth saying why they need
tests at all: both produce a stub that passes boot and fails at use, so neither
the registry's `isinstance` check nor a render-shape assertion would notice. The
stub is what every third party copies, which makes a wrong one worse than none.

- Trap 1 — `KnowledgeSource.fetch` written as an async generator cannot be
  awaited, and the contract base awaits it. `test_a_rendered_knowledge_source_
  survives_being_awaited` *is* the guard: the wrong shape raises there.
- Trap 2 — three families resolve by an id that is not the registered name, so a
  stub without an explicit `name` registers under the entry-point name and every
  lookup misses in silence. Asserted through a real `PluginRegistry`, with a
  deliberately different entry-point name, rather than by checking the attribute
  exists.
"""

import importlib
import subprocess
import sys
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from tamtree_kernel import PluginRegistry
from tamtree_kernel.knowledge_source_spec import KnowledgeSourceSpec
from tamtree_plugin_sdk.groups import GROUP_KNOWLEDGE_SOURCES, GROUP_NODES, GROUP_SKILL_SOURCES
from tamtree_plugin_sdk.testing import FakeIngestContext
from tamtree_plugin_sdk.tiers import SUPPORTED_TIERS, ExtensionTier
from tamtree_server.cli import main
from tamtree_server.plugins.scaffold import ScaffoldError
from tamtree_server.plugins.scaffold_extension import (
    FAMILIES,
    TIERS,
    render_declarative_extension_scaffold,
    render_plugin_scaffold,
    scaffold_blocker,
    scaffold_command,
)

# Resolution keys on something other than the registered name for exactly these
# three; every other family's canonical id *is* the entry-point name.
CANONICAL_ID_FAMILIES = {
    "knowledge_sources": GROUP_KNOWLEDGE_SOURCES,
    "skill_sources": GROUP_SKILL_SOURCES,
}


def _slug(family: str) -> str:
    """`knowledge_sources` -> `knowledge-sources`: a distribution name is hyphens."""
    return family.replace("_", "-")


def _write(files: dict[str, str], root: Path) -> Path:
    for rel, content in files.items():
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content)
    return root


@pytest.fixture
def importable(tmp_path: Path) -> Iterator[Path]:
    """A directory on `sys.path`, cleaned up afterwards."""
    sys.path.insert(0, str(tmp_path))
    try:
        yield tmp_path
    finally:
        sys.path.remove(str(tmp_path))


@pytest.fixture(scope="module")
def mypy_cache(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One mypy cache for the whole family matrix.

    Each family renders a different package, but every one of them imports the
    same SDK and the same stdlib behind it, and analysing *those* is ~95% of an
    invocation. On a per-test `tmp_path` the cache is empty every time and all
    thirteen families re-analyse them from cold: 30s, against 4s shared.

    Module-scoped, not session-scoped, and that is load-bearing: mypy does not
    lock its cache directory, so two workers writing one cache would corrupt it.
    `--dist loadfile` (see the addopts note in pyproject.toml) keeps a file's
    tests on a single worker, which is what makes one cache per *file* safe.
    Sharing this across files would not be.

    The render directory must stay per-test for the same reason it is safe to
    share this: distinct source paths per family. Two families rendering to one
    path would mean same-path-different-content, where mtime granularity decides
    whether mypy notices — and a stale pass here defeats the point of the test.
    """
    return tmp_path_factory.mktemp("mypy_cache")


def _load(family: str, root: Path, *, name: str) -> Any:
    _write(render_plugin_scaffold(name, family=family), root)
    module = importlib.import_module(name.replace("-", "_"))
    return importlib.reload(module)


# -- both verbs render ---------------------------------------------------------


@pytest.mark.parametrize("family", sorted(FAMILIES))
def test_every_family_renders_a_complete_distribution(family: str, tmp_path: Path) -> None:
    files = render_plugin_scaffold("acme-ext", family=family)
    assert "pyproject.toml" in files
    assert "acme_ext/tamtree-plugin.toml" in files, "the manifest lives inside the import package"
    assert "README.md" in files
    assert any(rel.startswith("tests/test_") for rel in files)
    for content in files.values():
        assert "__NAME__" not in content
        assert "__CLASS__" not in content
        assert "__PKG__" not in content
        assert "__GROUP__" not in content


@pytest.mark.parametrize("family", sorted(FAMILIES))
def test_manifest_and_entry_point_agree(family: str) -> None:
    """A group mismatch between the two is refused at boot; catch it here."""
    files = render_plugin_scaffold("acme-ext", family=family)
    manifest = tomllib.loads(files["acme_ext/tamtree-plugin.toml"])
    pyproject = tomllib.loads(files["pyproject.toml"])
    group = FAMILIES[family]
    assert manifest["plugin"]["name"] == "acme-ext"
    assert list(manifest["entry_points"]) == [group]
    declared = pyproject["project"]["entry-points"][group]["acme-ext"]
    assert manifest["entry_points"][group] == declared


def test_credential_providers_declare_the_secrets_permission() -> None:
    """The registry refuses this family without it — a scaffold that omitted it
    would render a plugin that cannot boot."""
    files = render_plugin_scaffold("acme-vault", family="credential_providers")
    manifest = tomllib.loads(files["acme_vault/tamtree-plugin.toml"])
    assert manifest["capabilities"]["permissions"] == ["secrets"]


def test_declarative_renders_a_resource_and_a_readme() -> None:
    files = render_declarative_extension_scaffold("acme-tickets", family="knowledge_sources")
    assert set(files) == {"knowledge-sources/acme-tickets.yaml", "README.md"}


def test_the_declarative_resource_validates_against_its_schema() -> None:
    """The whole point of the tier: this file is data the platform parses."""
    files = render_declarative_extension_scaffold("acme-tickets", family="knowledge_sources")
    document = yaml.safe_load(files["knowledge-sources/acme-tickets.yaml"])
    assert document["apiVersion"] == "tamtree.dev/v1"
    assert document["kind"] == "KnowledgeSource"
    spec = KnowledgeSourceSpec.model_validate(document["spec"])
    assert spec.kind == "acme-tickets"
    # `tier` is forced, not read — a resource cannot claim to be code.
    assert spec.extension_manifest().tier == "declarative"


def test_the_declarative_resource_shows_the_whole_surface() -> None:
    """Templated params, credential auth, pagination, record_path and the record
    mapping — a reference that omits one of them sends its reader to the source."""
    files = render_declarative_extension_scaffold("acme-tickets", family="knowledge_sources")
    spec = KnowledgeSourceSpec.model_validate(
        yaml.safe_load(files["knowledge-sources/acme-tickets.yaml"])["spec"]
    )
    assert "{param." in spec.operation.url
    assert spec.credentials and spec.operation.auth is not None
    assert spec.operation.pagination.mode == "cursor"
    assert spec.operation.response.record_path
    assert spec.records.embed_keys and spec.records.metadata_keys


# -- the wrong-tier refusals ---------------------------------------------------


def test_declarative_refuses_a_code_only_family() -> None:
    with pytest.raises(ScaffoldError) as excinfo:
        render_declarative_extension_scaffold("acme", family="vector_stores")
    message = str(excinfo.value)
    assert "does not support the declarative tier" in message
    assert "supported: code" in message
    assert "tamtree new plugin" in message  # names the tier that would work


def test_plugin_refuses_a_family_the_matrix_denies_the_code_tier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every live family accepts `code` today, so this guard fires only for a
    family added later that does not. Exercised against the matrix directly —
    the check reads `SUPPORTED_TIERS`, so moving a row moves the answer."""
    monkeypatch.setitem(SUPPORTED_TIERS, GROUP_KNOWLEDGE_SOURCES, frozenset({"declarative"}))
    with pytest.raises(ScaffoldError) as excinfo:
        render_plugin_scaffold("acme", family="knowledge_sources")
    message = str(excinfo.value)
    assert "does not support the code tier" in message
    assert "tamtree new extension" in message


def test_a_reserved_family_is_refused_by_name() -> None:
    """`model_providers` is reserved. A scaffold for it would advertise an
    authoring path that does not exist."""
    with pytest.raises(ScaffoldError, match="reserved"):
        render_plugin_scaffold("acme", family="model_providers")


def test_an_unknown_family_lists_the_known_ones() -> None:
    with pytest.raises(ScaffoldError, match="knowledge_sources"):
        render_plugin_scaffold("acme", family="nonsense")


def test_a_name_starting_with_test_is_refused() -> None:
    """pytest would collect the plugin module itself, which is baffling."""
    with pytest.raises(ScaffoldError, match="pytest"):
        render_plugin_scaffold("test-thing", family="guardrails")


# -- trap 1: `fetch` is a coroutine, not an async generator --------------------


async def test_a_rendered_knowledge_source_survives_being_awaited(importable: Path) -> None:
    """The async-generator form raises `TypeError` on the `await` below, so this
    test *is* the guard rather than a check of one."""
    module = _load("knowledge_sources", importable, name="acme-kb")
    iterator = await module.EXTENSION.fetch({"endpoint": "https://x.example"}, FakeIngestContext())
    documents = [doc async for doc in iterator]
    assert documents and documents[0].content_ref


async def test_a_rendered_skill_source_returns_a_list(importable: Path) -> None:
    """`SkillSource.fetch` returns a plain list — the trap above cannot arise
    here, and a stub that made it an iterator would be wrong in the other
    direction."""
    module = _load("skill_sources", importable, name="acme-skills")
    documents = await module.EXTENSION.fetch({})
    assert isinstance(documents, list) and documents


# -- trap 2: the source families need an explicit `name` ----------------------


@pytest.mark.parametrize("family", sorted(CANONICAL_ID_FAMILIES))
def test_a_canonical_id_family_registers_under_its_own_id(family: str, importable: Path) -> None:
    """Through a real registry, with an entry-point name that deliberately
    differs — the whole failure is that the two silently diverge."""
    group = CANONICAL_ID_FAMILIES[family]
    module = _load(family, importable, name=f"acme-{_slug(family)}")
    instance = module.EXTENSION
    canonical = instance.kind

    # Exactly what `PluginRegistry._load_entry_point` does.
    registered = str(getattr(instance, "name", "some-entry-point-name"))
    assert registered == canonical, "the stub must set `name` to the id it resolves under"

    registry = PluginRegistry()
    registry.register(group, registered, instance, plugin=f"acme-{_slug(family)}")
    assert canonical in registry.families(group)


def test_a_node_stub_needs_no_name(importable: Path) -> None:
    """Since contracts 2.16.0 the registry keys a node by `manifest.name`, and
    refuses a `name` that differs, so the stub declares none."""
    module = _load("nodes", importable, name="acme-nodes")
    instance = module.EXTENSION
    assert not hasattr(instance, "name")
    registry = PluginRegistry()
    registry.register(GROUP_NODES, instance.manifest.name, instance, plugin="acme-nodes")
    assert instance.manifest.name in registry.nodes()


@pytest.mark.parametrize("family", ["memory_stores", "vector_stores", "credential_providers"])
def test_the_other_name_less_families_stay_name_less(family: str, importable: Path) -> None:
    """For these the entry-point name *is* the id, so adding `name` would be the
    mistake — it would let the two disagree where today they cannot."""
    module = _load(family, importable, name=f"acme-{_slug(family)}")
    assert not hasattr(module.EXTENSION, "name")


# -- the rendered output is green ----------------------------------------------


@pytest.mark.parametrize("family", sorted(FAMILIES))
def test_the_rendered_contract_suite_passes(family: str, tmp_path: Path) -> None:
    """What `tamtree plugin test` runs. A stub that fails its own family's
    conformance suite is not a starting point, it is a bug report."""
    root = _write(render_plugin_scaffold("acme-ext", family=family), tmp_path)
    result = subprocess.run(
        [sys.executable, "-m", "pytest", str(root / "tests"), "-q", "-p", "no:cacheprovider"],
        capture_output=True,
        text=True,
        env={**_env(), "PYTHONPATH": str(root)},
        cwd=str(root),
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("family", sorted(FAMILIES))
def test_the_rendered_plugin_type_checks_under_strict_mypy(
    family: str, tmp_path: Path, mypy_cache: Path
) -> None:
    """The boot check verifies member *presence*; only mypy over the rendered
    implementation-plus-contract-test pair verifies **shape**. That pair is why
    the scaffold emits the test by default, so it is checked rather than assumed.

    One family per invocation: every rendered distribution ships `tests/`, so a
    single pass over all twelve makes mypy see twelve modules named `tests` and
    fail on the clash rather than on anything real.
    """
    pkg = f"acme_{family}"
    root = _write(render_plugin_scaffold(f"acme-{_slug(family)}", family=family), tmp_path)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "mypy",
            "--strict",
            "--explicit-package-bases",
            "--namespace-packages",
            "--cache-dir",
            str(mypy_cache),
            str(root / pkg),
            str(root / "tests"),
        ],
        capture_output=True,
        text=True,
        env=_env(),
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _env() -> dict[str, str]:
    import os

    return {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}


# -- the CLI -------------------------------------------------------------------


def test_cli_writes_a_plugin(tmp_path: Path) -> None:
    target = tmp_path / "acme-ext"
    assert main(["new", "plugin", "acme-ext", "--family", "guardrails", "--dir", str(target)]) == 0
    assert (target / "acme_ext" / "tamtree-plugin.toml").is_file()


def test_cli_writes_a_declarative_extension(tmp_path: Path) -> None:
    target = tmp_path / "acme-tickets"
    rc = main(
        [
            "new",
            "extension",
            "acme-tickets",
            "--declarative",
            "--family",
            "knowledge_sources",
            "--dir",
            str(target),
        ]
    )
    assert rc == 0
    assert (target / "knowledge-sources" / "acme-tickets.yaml").is_file()


def test_cli_requires_the_declarative_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = main(
        ["new", "extension", "acme", "--family", "knowledge_sources", "--dir", str(tmp_path / "x")]
    )
    assert rc == 2
    assert "tamtree new plugin" in capsys.readouterr().err


def test_cli_reports_a_wrong_tier_as_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = main(
        [
            "new",
            "extension",
            "acme",
            "--declarative",
            "--family",
            "vector_stores",
            "--dir",
            str(tmp_path / "x"),
        ]
    )
    assert rc == 2
    assert "does not support the declarative tier" in capsys.readouterr().err


# -- the commands `/api/extensions/scaffolds` publishes --------------------


def _argv(command: str, name: str, target: Path) -> list[str]:
    """A published command string as `main()` argv: `tamtree` dropped, the
    `<name>` placeholder filled, and the scaffold pointed at a temp dir."""
    head, *rest = command.split()
    assert head == "tamtree", command
    return [name if word == "<name>" else word for word in rest] + ["--dir", str(target)]


@pytest.mark.parametrize("family", sorted(FAMILIES))
@pytest.mark.parametrize("tier", TIERS)
def test_every_published_command_is_one_the_cli_accepts(
    family: str, tier: ExtensionTier, tmp_path: Path
) -> None:
    """The Develop tab prints these verbatim for a developer to paste.

    A command that is *plausible* — a renamed flag, the wrong verb for the tier —
    reads exactly like a correct one and fails only in the reader's terminal, so
    each is driven through the CLI's own parser and renderer end to end. The pair
    the matrix refuses is asserted to be refused, and to publish no command at
    all, so the two branches cannot swap without failing here.
    """
    blocker = scaffold_blocker(family, tier)
    target = tmp_path / f"{family}-{tier}"
    if blocker is not None:
        # Nothing is published for a refused pair; the reason is, and the CLI
        # must agree it is refused rather than quietly scaffolding something.
        assert main(_argv(scaffold_command(family, tier), "acme", target)) == 2
        assert not target.exists()
        return

    assert main(_argv(scaffold_command(family, tier), "acme", target)) == 0
    assert list(target.iterdir()), family
