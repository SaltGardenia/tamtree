"""`tamtree app run`: an App on the author's laptop.

The command exists for one property, so that is what this file tests: **what it
prints is what the step would emit.** Not "it runs the file" — a shell can do
that — but that the calling convention
`https://docs.tamtree.io/developer-guide/add-capabilities/apps/` documents is
the one applied here, down to the asymmetry authors get wrong (envelopes in, bare
dicts out) and the refusals the App pod would have produced.

That parity is structural rather than asserted: the shim comes from
`tamtree_exec.app_calling`, which is the module the agent's `app_exec` adapts,
so a test here that passed against a *copy* of the convention would be worth
nothing. What is left to check is the wiring around it — the tree that gets
laid out, the arguments that get passed, and the three differences from a
hosted run that are refused rather than papered over.

These tests really execute Python through `run_code`, sandbox and all. They are
seconds, not milliseconds, and that is the point: a local runner mocked at the
execution boundary would pass while running nothing.
"""

import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest
from tamtree_server.cli import build_parser
from tamtree_server.cli.apps import _app_run

needs_deno = pytest.mark.skipif(
    shutil.which("deno") is None and not os.environ.get("TAMTREE_DENO_BIN"),
    reason="Deno is not installed on this machine",
)


def _app(root: Path, main: str, *, manifest: str | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "main.py").write_text(main)
    if manifest is not None:
        (root / "tamtree.yaml").write_text(manifest)
    return root


def _js_app(root: Path, main: str, *, manifest: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "main.js").write_text(main)
    (root / "tamtree.yaml").write_text(manifest)
    return root


def _run(root: Path, *flags: str) -> Any:
    return build_parser().parse_args(["app", "run", str(root), *flags])


def _items(captured: str) -> Any:
    """The step document the command printed — envelopes, `binary` and all."""
    return json.loads(captured)


def _payloads(captured: str) -> Any:
    """Just the `json` half of each item, for the tests that are about the
    App's return value rather than the envelope around it."""
    return [item["json"] for item in _items(captured)]


# -- the calling convention -----------------------------------------------------


def test_items_arrive_as_envelopes_and_bare_dicts_come_back_wrapped(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Rules 3 and 4 of the convention, which are the ones people get wrong."""
    root = _app(
        tmp_path / "app",
        "def greet(items):\n"
        "    return [{'greeting': 'hello ' + i['json']['name']} for i in items]\n",
        manifest="entrypoints: [greet]\n",
    )

    rc = _app_run(_run(root, "--item", '{"name": "ada"}'))

    assert rc == 0
    assert _payloads(capsys.readouterr().out) == [{"greeting": "hello ada"}]


def test_the_printed_document_is_the_one_the_step_stores(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`code.py`'s line, through the same `Item` model — which is what makes the
    printed document the stored one rather than something that merely agrees
    with it. A dict that already carries `json` is the item and not the payload;
    an unknown key on it is dropped, exactly as the hosted step drops it; and
    `binary: null` is part of the shape.

    Verified against a real run on 2026-08-30: this output is byte-identical to
    what the same App's step wrote on the cluster."""
    root = _app(
        tmp_path / "app",
        "def greet(items):\n    return [{'json': {'n': 1}, 'unknown': 0}, {'n': 2}]\n",
        manifest="entrypoints: [greet]\n",
    )

    assert _app_run(_run(root)) == 0
    assert _items(capsys.readouterr().out) == [
        {"json": {"n": 1}, "binary": None},
        {"json": {"n": 2}, "binary": None},
    ]


def test_a_function_is_passed_only_what_it_asks_for(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _app(
        tmp_path / "app",
        "def one(items):\n    return [{'got': 'items'}]\n\n"
        "def three(items, inputs, variables):\n"
        "    return [{'i': inputs, 'v': variables, 'n': len(items)}]\n",
        manifest="entrypoints: [one, three]\n",
    )

    assert _app_run(_run(root, "--entrypoint", "one")) == 0
    assert _payloads(capsys.readouterr().out) == [{"got": "items"}]

    assert (
        _app_run(
            _run(
                root,
                "--entrypoint",
                "three",
                "--inputs",
                '{"a": 1}',
                "--variables",
                '{"b": 2}',
            )
        )
        == 0
    )
    assert _payloads(capsys.readouterr().out) == [{"i": {"a": 1}, "v": {"b": 2}, "n": 1}]


def test_print_lands_beside_the_items_and_never_inside_them(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Stdout is the items so `| jq` works; the author's output is diagnostics
    and goes to stderr, which is the same split the run view makes."""
    root = _app(
        tmp_path / "app",
        "def greet(items):\n    print('working')\n    return [{'ok': True}]\n",
        manifest="entrypoints: [greet]\n",
    )

    assert _app_run(_run(root)) == 0
    out = capsys.readouterr()
    assert _payloads(out.out) == [{"ok": True}]
    assert "working" in out.err


def test_a_failed_app_exits_one_and_keeps_what_it_printed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """(F) locally: the half of a failure worth reading is what the code
    printed before it raised."""
    root = _app(
        tmp_path / "app",
        "def greet(items):\n    print('about to fail')\n    raise ValueError('nope')\n",
        manifest="entrypoints: [greet]\n",
    )

    rc = _app_run(_run(root))

    out = capsys.readouterr()
    assert rc == 1
    assert out.out == ""
    assert "about to fail" in out.err
    assert "nope" in out.err


def test_returning_nothing_is_the_agents_sentence_not_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _app(
        tmp_path / "app",
        "def greet(items):\n    pass\n",
        manifest="entrypoints: [greet]\n",
    )

    assert _app_run(_run(root)) == 1
    assert "returned nothing" in capsys.readouterr().err


# -- the tree that runs is the tree that would publish --------------------------


def test_the_run_sees_the_publish_collectors_tree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A `.venv` that is not in the build context is not on the laptop run
    either — otherwise an App imports something locally that the image will not
    have, which is the failure this command exists to find first."""
    root = _app(
        tmp_path / "app",
        "import os\n\n"
        "def files(items):\n"
        "    here = os.path.dirname(os.path.abspath(__file__))\n"
        "    return [{'names': sorted(os.listdir(here))}]\n",
        manifest="entrypoints: [files]\n",
    )
    (root / ".secret").write_text("x")
    (root / ".venv").mkdir()
    (root / ".venv" / "lib.py").write_text("X = 1\n")
    (root / "helper.py").write_text("Y = 2\n")

    assert _app_run(_run(root)) == 0
    # `__pycache__` is CPython's, written beside `main.py` on import — the
    # launcher runs the interpreter with `-I`, which ignores
    # `PYTHONDONTWRITEBYTECODE`, so a hosted run leaves one too. What is
    # asserted is what the *collector* decided.
    names = _payloads(capsys.readouterr().out)[0]["names"]
    assert ".secret" not in names and ".venv" not in names
    assert {"helper.py", "main.py", "tamtree.yaml"} <= set(names)


def test_a_subdirectory_module_is_importable(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _app(
        tmp_path / "app",
        "from pkg.helper import VALUE\n\ndef greet(items):\n    return [{'v': VALUE}]\n",
        manifest="entrypoints: [greet]\n",
    )
    (root / "pkg").mkdir()
    (root / "pkg" / "__init__.py").write_text("")
    (root / "pkg" / "helper.py").write_text("VALUE = 7\n")

    assert _app_run(_run(root)) == 0
    assert _payloads(capsys.readouterr().out) == [{"v": 7}]


# -- the other language ---------------------------------------------------------


@needs_deno
def test_javascript_runs_through_the_same_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The JS launcher is handed all three bindings and takes what it wants —
    that half of the convention, driven end to end."""
    root = _js_app(
        tmp_path / "app",
        "export function greet(items, inputs, variables) {\n"
        "  console.log('working');\n"
        "  return items.map((i) => ({ greeting: `hello ${i.json.name}` }));\n"
        "}\n",
        manifest="language: javascript\nentrypoints: [greet]\n",
    )

    assert _app_run(_run(root, "--item", '{"name": "ada"}')) == 0
    out = capsys.readouterr()
    assert _payloads(out.out) == [{"greeting": "hello ada"}]
    assert "working" in out.err


@needs_deno
def test_a_failed_javascript_app_keeps_its_console_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _js_app(
        tmp_path / "app",
        "export function greet(items) {\n"
        "  console.log('about to fail');\n"
        "  throw new Error('nope');\n"
        "}\n",
        manifest="language: javascript\nentrypoints: [greet]\n",
    )

    assert _app_run(_run(root)) == 1
    out = capsys.readouterr()
    assert "about to fail" in out.err
    assert "nope" in out.err


# -- the differences from a hosted run, said out loud ---------------------------


def test_declared_packages_are_refused_rather_than_missing_at_import(tmp_path: Path) -> None:
    root = _app(
        tmp_path / "app",
        "def greet(items):\n    return [{}]\n",
        manifest="entrypoints: [greet]\npackages:\n  - name: httpx\n    version: 0.27.0\n",
    )

    with pytest.raises(SystemExit) as refusal:
        _app_run(_run(root))

    assert "httpx" in str(refusal.value)
    assert "--site-packages" in str(refusal.value)


def test_a_javascript_app_with_packages_is_refused_outright(tmp_path: Path) -> None:
    """`--site-packages` maps onto `PYTHONPATH` and nothing else, so for the
    other language there is no escape hatch to offer — and offering one that
    grants nothing would satisfy this check and fail on the first import."""
    root = _js_app(
        tmp_path / "app",
        "export function greet(items) { return [{}]; }\n",
        manifest="language: javascript\nentrypoints: [greet]\npackages:\n  - name: nanoid\n",
    )

    with pytest.raises(SystemExit) as refusal:
        _app_run(_run(root))

    assert "no module cache" in str(refusal.value)

    with pytest.raises(SystemExit) as wrong_flag:
        _app_run(_run(root, "--site-packages", str(tmp_path)))

    assert "is Python's" in str(wrong_flag.value)


def test_site_packages_are_readable_by_the_sandbox(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The grant follows the path: a directory outside the App's root has to be
    named in `read_roots` or the sandbox cannot read a package that is plainly
    installed."""
    site = tmp_path / "site-packages"
    site.mkdir()
    (site / "vendored.py").write_text("VALUE = 42\n")
    root = _app(
        tmp_path / "app",
        "import vendored\n\ndef greet(items):\n    return [{'v': vendored.VALUE}]\n",
        manifest="entrypoints: [greet]\npackages:\n  - name: vendored\n    version: '1'\n",
    )

    assert _app_run(_run(root, "--site-packages", str(site))) == 0
    assert _payloads(capsys.readouterr().out) == [{"v": 42}]


# -- refusals that arrive before the code runs ----------------------------------


def test_an_undeclared_entrypoint_is_refused_the_way_the_pod_refuses_it(tmp_path: Path) -> None:
    root = _app(
        tmp_path / "app",
        "def greet(items):\n    return [{}]\n",
        manifest="entrypoints: [greet]\n",
    )

    with pytest.raises(SystemExit) as refusal:
        _app_run(_run(root, "--entrypoint", "other"))

    assert "does not expose 'other'" in str(refusal.value)


def test_one_declared_entrypoint_needs_no_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _app(
        tmp_path / "app",
        "def only(items):\n    return [{'ok': 1}]\n",
        manifest="entrypoints: [only]\n",
    )

    assert _app_run(_run(root)) == 0
    assert _payloads(capsys.readouterr().out) == [{"ok": 1}]


def test_several_declared_entrypoints_ask_which(tmp_path: Path) -> None:
    root = _app(
        tmp_path / "app",
        "def a(items):\n    return [{}]\n\ndef b(items):\n    return [{}]\n",
        manifest="entrypoints: [a, b]\n",
    )

    with pytest.raises(SystemExit) as refusal:
        _app_run(_run(root))

    assert "--entrypoint" in str(refusal.value)


def test_a_manifestless_app_runs_on_the_flag_alone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The one-file App the docs open with: no manifest, one flag."""
    root = _app(tmp_path / "app", "def greet(items):\n    return [{'ok': 1}]\n")

    assert _app_run(_run(root, "--entrypoint", "greet")) == 0
    assert _payloads(capsys.readouterr().out) == [{"ok": 1}]


def test_both_entry_modules_is_ambiguous_rather_than_probably_python(tmp_path: Path) -> None:
    """In production the App *record* holds the language; locally nothing does,
    so the manifest is asked rather than the file extension guessed."""
    root = _app(tmp_path / "app", "def greet(items):\n    return [{}]\n")
    (root / "main.js").write_text("export function greet() {}\n")

    with pytest.raises(SystemExit) as refusal:
        _app_run(_run(root, "--entrypoint", "greet"))

    assert "language: python" in str(refusal.value)


def test_a_tree_with_no_entry_module_says_where_entrypoints_live(tmp_path: Path) -> None:
    root = tmp_path / "app"
    root.mkdir()
    (root / "helper.py").write_text("X = 1\n")

    with pytest.raises(SystemExit) as refusal:
        _app_run(_run(root, "--entrypoint", "greet"))

    assert "main.py" in str(refusal.value)


# -- the fixture flags ----------------------------------------------------------


def test_items_takes_envelopes_verbatim(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _app(
        tmp_path / "app",
        "def greet(items):\n    return [{'seen': [i['json']['n'] for i in items]}]\n",
        manifest="entrypoints: [greet]\n",
    )

    assert _app_run(_run(root, "--items", '[{"json": {"n": 1}}, {"json": {"n": 2}}]')) == 0
    assert _payloads(capsys.readouterr().out) == [{"seen": [1, 2]}]


def test_items_may_come_from_a_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fixture = tmp_path / "items.json"
    fixture.write_text(json.dumps([{"json": {"n": 9}}]))
    root = _app(
        tmp_path / "app",
        "def greet(items):\n    return [{'n': items[0]['json']['n']}]\n",
        manifest="entrypoints: [greet]\n",
    )

    assert _app_run(_run(root, "--items", f"@{fixture}")) == 0
    assert _payloads(capsys.readouterr().out) == [{"n": 9}]


def test_items_that_are_not_a_list_of_envelopes_are_refused(tmp_path: Path) -> None:
    root = _app(
        tmp_path / "app",
        "def greet(items):\n    return [{}]\n",
        manifest="entrypoints: [greet]\n",
    )

    with pytest.raises(SystemExit) as refusal:
        _app_run(_run(root, "--items", '{"json": {}}'))

    assert "--item" in str(refusal.value)


def test_the_default_is_one_empty_item_not_none(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The engine never hands a step an empty list, so neither does this."""
    root = _app(
        tmp_path / "app",
        "def greet(items):\n    return [{'n': len(items)}]\n",
        manifest="entrypoints: [greet]\n",
    )

    assert _app_run(_run(root)) == 0
    assert _payloads(capsys.readouterr().out) == [{"n": 1}]


# -- the parser -----------------------------------------------------------------


def test_run_defaults_leave_every_fixture_unset() -> None:
    args = build_parser().parse_args(["app", "run", "./my-app"])

    assert (args.app_command, args.entrypoint, args.items, args.item) == ("run", None, None, None)
    assert args.no_network is False
    assert args.site_packages is None
