"""The two invariants that keep the catalog rung un-poisonable.

The Router-poisoning bug was silent for ten days across three surfaces, and the
reason it was silent is that nothing anywhere asserted the pricing path still
knew anything. The fix — `tamtree_kernel.pricing.snapshot_catalog()`, called from
`tamtree_ai.providers.models` at import — rests on two structural facts, neither of which
any other test would notice the loss of:

1. the snapshot is taken when `tamtree_ai.providers.models` is imported, not lazily on
   first price; and
2. nothing builds a `Router` earlier than that, because `build_router` is the
   only place one is built.

Break either and the rung silently starts pricing against a mutable global
again, answering `$0` for models it cannot price and labelling that `catalog`.
So both are asserted directly rather than inferred from a priced figure.
"""

import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]

#: `\bRouter(` matches `Router(` and `router.Router(` but not `APIRouter(` —
#: there is no word boundary inside `APIRouter`.
#: `Router(` or the model layer's own subclass, `_Router(` (which also matches
#: its `class _Router(Router)` line, in the same file).
_ROUTER_CALL = re.compile(r"\b_?Router\(")


def test_importing_the_model_layer_takes_the_catalog_snapshot() -> None:
    """In a fresh interpreter, so import order is the thing being tested.

    In-process this would prove nothing: by the time this file runs, something
    else has already imported the model layer and priced something. The
    subprocess imports `tamtree_ai.providers.models` and nothing else, then asks the
    pricing module whether it already holds rates — which is only true if the
    import itself took them.
    """
    probe = (
        "import tamtree_ai.providers.models;"
        " from tamtree_kernel import pricing;"
        " snapshot = pricing._CATALOG;"
        " assert snapshot is not None, 'importing the model layer did not snapshot the catalog';"
        " assert len(snapshot) > 100, f'snapshot holds only {len(snapshot)} entries';"
        " rates = pricing.catalog_rates('openrouter', 'openai/gpt-4o-mini');"
        " assert rates is not None and rates[0] > 0, f'a known model priced at {rates}';"
        " print('ok')"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, cwd=REPO, timeout=180
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip().endswith("ok")


def test_the_router_has_exactly_one_construction_site() -> None:
    """`snapshot_catalog()` is placed *before* `build_router` in one module, so
    "before any Router exists" holds only while that module is the only builder.

    A second `Router(...)` elsewhere — in a gateway, a probe, a script — could
    run before the model layer is imported and poison the map ahead of the
    snapshot. Reject-zero would still stop it pricing a poisoned key, but the
    guarantee this file exists to protect would be gone, so it should be a
    deliberate decision rather than a quiet one.
    """
    builders: list[str] = []
    for path in sorted(REPO.glob("packages/*/tamtree_*/**/*.py")) + sorted(REPO.glob("ee/**/*.py")):
        if "/tests/" in path.as_posix():
            continue
        for number, line in enumerate(path.read_text().splitlines(), start=1):
            if _ROUTER_CALL.search(line):
                builders.append(f"{path.relative_to(REPO)}:{number}")
    # The file, not the line — asserting a line number would make every edit
    # above `build_router` look like a new Router.
    assert sorted({site.rsplit(":", 1)[0] for site in builders}) == [
        "packages/ai/tamtree_ai/providers/models.py"
    ], f"the LiteLLM Router is built somewhere new — see this test's docstring; found {builders}"
