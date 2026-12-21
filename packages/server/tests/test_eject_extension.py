"""`tamtree extension eject`: the ramp is real, and it is one-way.

The claim eject makes is "behaviour-identical on day one". These tests are what
makes that a claim rather than a hope: the rendered package passes the same
contract suite and the same `mypy --strict` bar the scaffold does, and the
generated parity test — which freezes what the *declarative* runtime produced —
passes for both ejectable families.
"""

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from tamtree_server.plugins.eject import render_eject, spec_from_resource_file
from tamtree_server.plugins.scaffold import ScaffoldError

SOURCE_SPEC: dict[str, Any] = {
    "kind": "acme-tickets",
    "display_name": "Acme Tickets",
    "version": 3,
    "params": [{"name": "project", "label": "Project", "type": "string", "required": True}],
    "credentials": [{"type": "api_key"}],
    "operation": {
        "url": "https://api.acme.example/v2/projects/{param.project}/tickets",
        "auth": {"kind": "bearer", "credential_field": "api_key"},
        "response": {"record_path": "data.items"},
    },
    "records": {
        "id_key": "id",
        "embed_keys": ["subject", "body"],
        "metadata_keys": ["status"],
        "uri_key": "url",
    },
}

NODE_SPEC: dict[str, Any] = {
    "kind": "custom.acme-tickets",
    "display_name": "Acme Tickets",
    "version": 2,
    "params": [{"name": "project", "label": "Project", "type": "string", "required": True}],
    "operation": {
        "url": "https://api.acme.example/v2/projects/{param.project}/tickets",
        "response": {"record_path": "data.items"},
    },
    "output": {"include_keys": ["id", "subject"]},
}

CASES = [
    pytest.param("knowledge_sources", SOURCE_SPEC, id="knowledge_sources"),
    pytest.param("nodes", NODE_SPEC, id="nodes"),
]


def _write(files: dict[str, str], root: Path) -> Path:
    for rel, content in files.items():
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content)
    return root


def _env() -> dict[str, str]:
    import os

    return {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}


@pytest.fixture(scope="module")
def mypy_cache(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One mypy cache across the ejectable families — see the twin fixture in
    `test_scaffold_extension.py` for why this is module-scoped and why the
    render directory must stay per-test. Short version: mypy does not lock its
    cache, and `--dist loadfile` is what keeps one file on one worker.
    """
    return tmp_path_factory.mktemp("mypy_cache")


# -- what it renders ------------------------------------------------------------


@pytest.mark.parametrize(("family", "spec"), CASES)
def test_eject_renders_the_scaffold_prefilled(family: str, spec: dict[str, Any]) -> None:
    """Eject *uses* the code-tier scaffold rather than shipping its own — so the
    manifest, the entry point and the contract test all arrive with it."""
    files = render_eject(spec, family=family, name="acme-tickets")

    assert set(files) >= {
        "pyproject.toml",
        "README.md",
        "acme_tickets/__init__.py",
        "acme_tickets/tamtree-plugin.toml",
        "tests/test_contract.py",
        "tests/test_parity.py",
    }
    assert 'name = "acme-tickets"' in files["pyproject.toml"]
    # The runtime the embedded spec executes through has to be declared.
    assert "tamtree-nodes" in files["pyproject.toml"]


@pytest.mark.parametrize(("family", "spec"), CASES)
def test_the_spec_is_embedded_verbatim(family: str, spec: dict[str, Any]) -> None:
    module = render_eject(spec, family=family, name="acme-tickets")["acme_tickets/__init__.py"]

    assert "SPEC = HttpOperationSpec.model_validate(" in module
    assert "https://api.acme.example/v2/projects/{param.project}/tickets" in module
    assert "data.items" in module


@pytest.mark.parametrize(("family", "spec"), CASES)
def test_the_version_carries_over_and_the_tier_flips(family: str, spec: dict[str, Any]) -> None:
    """The code lineage starts where the declarative one ended, so a
    consumer that recorded version 3 never sees the ejected extension claim to
    be older than what they already ran."""
    module = render_eject(spec, family=family, name="acme-tickets")["acme_tickets/__init__.py"]

    assert f"'version': {spec['version']}" in module
    assert "'tier': 'code'" in module
    assert "'tier': 'declarative'" not in module


def test_a_source_keeps_its_canonical_id() -> None:
    """Trap 2: knowledge sources resolve by `kind`, not by the
    registered name — and eject inherits the fix rather than re-deriving it."""
    module = render_eject(SOURCE_SPEC, family="knowledge_sources", name="acme-tickets")[
        "acme_tickets/__init__.py"
    ]

    assert 'kind: ClassVar[str] = "acme-tickets"' in module


def test_an_ejected_source_does_not_claim_a_probe_it_has_not_got() -> None:
    """`supports_probe` was true because the *generic runtime* was the prober.
    A code extension claiming it without a callable `probe` is refused at boot,
    so carrying it over verbatim would ship a boot failure."""
    module = render_eject(SOURCE_SPEC, family="knowledge_sources", name="acme-tickets")[
        "acme_tickets/__init__.py"
    ]

    assert "supports_probe" not in module


def test_the_readme_states_the_conversion_is_one_way() -> None:
    readme = render_eject(SOURCE_SPEC, family="knowledge_sources", name="acme-tickets")["README.md"]

    assert "one-way" in readme
    assert "did **not** delete" in readme
    assert "acme-tickets" in readme


# -- refusals -------------------------------------------------------------------


def test_a_family_with_no_declarative_tier_is_refused() -> None:
    with pytest.raises(ScaffoldError, match="no declarative tier"):
        render_eject(SOURCE_SPEC, family="vector_stores", name="acme-tickets")


def test_an_unknown_family_is_refused() -> None:
    with pytest.raises(ScaffoldError, match="unknown family"):
        render_eject(SOURCE_SPEC, family="not_a_family", name="acme-tickets")


def test_a_spec_that_no_longer_validates_is_refused() -> None:
    """Do not launder a broken spec into Python — the error is the spec's, and
    ejecting would move a live problem somewhere nobody is looking for it."""
    broken = {**SOURCE_SPEC, "operation": {"url": "https://api.test/{param.nope}"}}
    with pytest.raises(ScaffoldError, match="does not validate"):
        render_eject(broken, family="knowledge_sources", name="acme-tickets")


# -- both spec sources produce the same package ---------------------------------


def test_a_resource_file_and_a_raw_spec_eject_identically() -> None:
    """`--file` and the store-backed path share one renderer, so they cannot
    produce different packages from the same spec."""
    import yaml

    document = yaml.safe_dump(
        {
            "apiVersion": "tamtree.dev/v1",
            "kind": "KnowledgeSource",
            "metadata": {"name": "acme-tickets"},
            "spec": SOURCE_SPEC,
        }
    )
    from_file = render_eject(
        spec_from_resource_file(document), family="knowledge_sources", name="acme-tickets"
    )
    from_store = render_eject(SOURCE_SPEC, family="knowledge_sources", name="acme-tickets")

    assert from_file == from_store


def test_a_file_that_is_not_a_resource_is_refused() -> None:
    with pytest.raises(ScaffoldError, match="has no `spec`"):
        spec_from_resource_file("apiVersion: tamtree.dev/v1\nkind: Template\n")


# -- the rendered output is green ----------------------------------------------


@pytest.mark.parametrize(("family", "spec"), CASES)
def test_the_ejected_package_passes_its_own_tests(
    family: str, spec: dict[str, Any], tmp_path: Path
) -> None:
    """What `tamtree plugin test` runs — the contract suite *and* the parity
    test. The parity test is the executable half of "behaviour-identical"."""
    root = _write(render_eject(spec, family=family, name="acme-tickets"), tmp_path)
    result = subprocess.run(
        [sys.executable, "-m", "pytest", str(root / "tests"), "-q", "-p", "no:cacheprovider"],
        capture_output=True,
        text=True,
        env={**_env(), "PYTHONPATH": str(root)},
        cwd=str(root),
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(("family", "spec"), CASES)
def test_the_ejected_package_type_checks_under_strict_mypy(
    family: str, spec: dict[str, Any], tmp_path: Path, mypy_cache: Path
) -> None:
    """The standard, applied to pre-filled output: the boot check verifies
    member presence, only mypy verifies shape."""
    root = _write(render_eject(spec, family=family, name="acme-tickets"), tmp_path)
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
            str(root / "acme_tickets"),
            str(root / "tests"),
        ],
        capture_output=True,
        text=True,
        env=_env(),
    )
    assert result.returncode == 0, result.stdout + result.stderr


# -- the CLI --------------------------------------------------------------------


def test_cli_ejects_from_a_resource_file(tmp_path: Path) -> None:
    import yaml
    from tamtree_server.cli import main

    source = tmp_path / "acme-tickets.yaml"
    source.write_text(
        yaml.safe_dump(
            {
                "apiVersion": "tamtree.dev/v1",
                "kind": "KnowledgeSource",
                "metadata": {"name": "acme-tickets"},
                "spec": SOURCE_SPEC,
            }
        )
    )
    target = tmp_path / "out"

    code = main(
        [
            "extension",
            "eject",
            "--family",
            "knowledge_sources",
            "--name",
            "acme-tickets",
            "--file",
            str(source),
            "--out",
            str(target),
        ]
    )

    assert code == 0
    assert (target / "acme_tickets" / "__init__.py").is_file()
    assert (target / "tests" / "test_parity.py").is_file()


def test_cli_requires_exactly_one_spec_source(tmp_path: Path) -> None:
    from tamtree_server.cli import main

    code = main(
        [
            "extension",
            "eject",
            "--family",
            "knowledge_sources",
            "--name",
            "acme-tickets",
            "--out",
            str(tmp_path / "out"),
        ]
    )

    assert code == 2
