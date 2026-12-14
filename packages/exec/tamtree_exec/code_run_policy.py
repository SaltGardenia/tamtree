"""What `code_run` may run (layer 4 of six).

`code_run` executes Python an agent wrote. This module is the static pre-check
applied before the code is dispatched: imports outside the allowlist,
`eval`/`exec`/`compile`/`__import__`, dunder attribute access and oversized
code are refused with a sentence the model can act on. The launcher enforces
the same import allowlist again at run time (`run_code(import_allowlist=)`),
so a dynamic import this pass misses is still refused.

**Python can't be made safe by inspection.** These checks shrink what the
sandbox has to stop and make refusals readable. The boundary is the process
confinement in `tamtree_exec.sandbox` and the platform-fixed limits:
no network, no secrets, no packages.

Stdlib only, like the rest of this package, so the harness, the engine and the
driver all apply one definition.
"""

from __future__ import annotations

import ast

__all__ = [
    "ALLOWED_IMPORTS",
    "MAX_CODE_BYTES",
    "check_code",
]

#: (decided 2026-11-01): the standard-library data set, no pandas/numpy.
ALLOWED_IMPORTS: frozenset[str] = frozenset(
    {
        "base64",
        "bisect",
        "collections",
        "csv",
        "datetime",
        "decimal",
        "fractions",
        "functools",
        "hashlib",
        "heapq",
        "html",
        "itertools",
        "json",
        "math",
        "operator",
        "random",
        "re",
        "statistics",
        "string",
        "textwrap",
        "unicodedata",
        "uuid",
        "zoneinfo",
    }
)

MAX_CODE_BYTES = 20 * 1024

#: Builtins that run or build code, or reach the interpreter's internals.
_REFUSED_CALLS = frozenset(
    {"eval", "exec", "compile", "__import__", "breakpoint", "globals", "vars", "locals", "input"}
)


def _import_refusal(name: str) -> str | None:
    top = name.split(".", 1)[0]
    if top in ALLOWED_IMPORTS:
        return None
    allowed = ", ".join(sorted(ALLOWED_IMPORTS))
    return f"`import {name}` isn't allowed in code_run. You can import: {allowed}."


def check_code(code: str) -> str | None:  # noqa: C901
    """None when `code` passes the pre-check, else why not, in a sentence the
    model can act on. A syntax error is reported here too, so it costs no
    sandbox run."""
    if not code.strip():
        return "code_run needs some code to run."
    if len(code.encode("utf-8")) > MAX_CODE_BYTES:
        return f"The code is over the {MAX_CODE_BYTES // 1024} KB limit for code_run."
    try:
        tree = ast.parse(code, filename="<code-node>")
    except SyntaxError as error:
        return f"SyntaxError on line {error.lineno}: {error.msg}"
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                refusal = _import_refusal(alias.name)
                if refusal:
                    return refusal
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                return "Relative imports aren't allowed in code_run."
            refusal = _import_refusal(node.module or "")
            if refusal:
                return refusal
        elif isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            return f"Access to `{node.attr}` isn't allowed in code_run."
        elif isinstance(node, ast.Name) and node.id.startswith("__") and node.id.endswith("__"):
            return f"`{node.id}` isn't available in code_run."
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in _REFUSED_CALLS
        ):
            return f"`{node.func.id}()` isn't allowed in code_run."
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and len(node.args) > 1
        ):
            name = node.args[1]
            if not (isinstance(name, ast.Constant) and isinstance(name.value, str)):
                # A computed name is how `getattr(x, "__" + "class__")` gets
                # past the dunder rule above.
                return "getattr() in code_run needs a plain string attribute name."
            if name.value.startswith("__"):
                return f"Access to `{name.value}` isn't allowed in code_run."
    return None
