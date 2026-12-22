"""License audit (CI-enforced): dependencies and the license boundary.

Usage: audit_licenses.py <pip-licenses.json> <pnpm-licenses.json>

Two checks, both run every time:

1. **Dependencies.** Fails (exit 1) on any forbidden or unknown license
   among third-party packages. Exceptions are explicit per-package pins recorded
   below — each needs legal sign-off before v0.1.
2. **Our own files.** Every first-party manifest and LICENSE file
   in the repository matches its folder: FSL-1.1-ALv2 by default, Apache-2.0 in
   the perimeter. Our own packages are skipped by check 1, because FSL is not
   a license we accept from a dependency — only one we grant.
"""

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

CORE_LICENSE = "FSL-1.1-ALv2"
PERIMETER_LICENSE = "Apache-2.0"
# The Apache-2.0 perimeter (architecture). Everything else is the core.
PERIMETER = (
    "packages/plugin-sdk/",
    "packages/runtime-proto/",
    "packages/widget/",
    "clients/python/",
    "clients/typescript/",
    "examples/",
    "plugins/",
    "schemas/",
)
# Folders that must ship their own LICENSE, and what it must be.
LICENSE_FILES = {
    "LICENSE": CORE_LICENSE,
    "packages/kernel/LICENSE": CORE_LICENSE,
    "packages/exec/LICENSE": CORE_LICENSE,
    **{f"{folder}LICENSE": PERIMETER_LICENSE for folder in PERIMETER},
}
LICENSE_HEADINGS = {
    CORE_LICENSE: "Functional Source License, Version 1.1, ALv2 Future License",
    PERIMETER_LICENSE: "Apache License",
}

ALLOWED = {
    "MIT",
    "Apache-2.0",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "ISC",
    "PSF-2.0",
    "PostgreSQL",
    "Zlib",
    "Unlicense",
    "0BSD",
    "Python-2.0",
    "CC0-1.0",
}

FORBIDDEN_MARKERS = (
    "GPL",  # catches GPL, LGPL, AGPL
    "SSPL",
    "BUSL",
    "SUL",
    "FAIR-CODE",
    "COMMONS-CLAUSE",
    "ELASTIC",
)

# pip-licenses classifier spellings -> SPDX
NORMALIZE = {
    "MIT LICENSE": "MIT",
    "APACHE SOFTWARE LICENSE": "Apache-2.0",
    "BSD LICENSE": "BSD-3-Clause",
    "ISC LICENSE (ISCL)": "ISC",
    "PYTHON SOFTWARE FOUNDATION LICENSE": "PSF-2.0",
    "PSF": "PSF-2.0",
    "THE UNLICENSE (UNLICENSE)": "Unlicense",
    "ZLIB/LIBPNG LICENSE": "Zlib",
    "MOZILLA PUBLIC LICENSE 2.0 (MPL 2.0)": "MPL-2.0",
    "APACHE LICENSE 2.0": "Apache-2.0",
    "3-CLAUSE BSD LICENSE": "BSD-3-Clause",
}

# Explicit, per-package exceptions — weak/file-level copyleft or vetted
# permissive licenses consumed unmodified. Legal sign-off pending; anything
# not pinned here still fails.
EXCEPTIONS: dict[str, str] = {
    "certifi": "MPL-2.0 — file-level copyleft, unmodified CA bundle",
    "pathspec": "MPL-2.0 — dev-only (mypy dependency), unmodified",
    "lightningcss": "MPL-2.0 — dev-only (Vite toolchain), unmodified",
    "lightningcss-darwin-arm64": "MPL-2.0 — platform binary of lightningcss",
    "lightningcss-linux-x64-gnu": "MPL-2.0 — platform binary of lightningcss",
    "lightningcss-linux-arm64-gnu": "MPL-2.0 — platform binary of lightningcss",
    "lightningcss-win32-x64-msvc": "MPL-2.0 — platform binary of lightningcss",
    "minimatch": "BlueOak-1.0.0 — permissive, OSI-adjacent",
    "lru-cache": "BlueOak-1.0.0 — permissive, OSI-adjacent",
    "graceful-fs": "BlueOak-1.0.0 — permissive, OSI-adjacent",
    "@isaacs/nonrecursive-glob-match": "BlueOak-1.0.0 — permissive, OSI-adjacent",
    "hypothesis": "MPL-2.0 — dev-only (test dependency), unmodified",
    "orjson": "MPL-2.0 AND (Apache-2.0 OR MIT) — file-level copyleft, unmodified",
    "tqdm": "MPL-2.0 AND MIT — file-level copyleft, unmodified",
    "regex": "Apache-2.0 AND CNRI-Python — permissive, OSI-approved",
    "pillow": "MIT-CMU — permissive (HPND family)",
    "@csstools/color-helpers": "MIT-0 — permissive, no attribution required",
    "@csstools/css-syntax-patches-for-csstree": "MIT-0 — permissive, no attribution required",
    # Mislabelled metadata: the declared licence is permissive, the field the
    # report reads is not.
    "fastembed": "Apache-2.0 — License field and upstream; classifier says Other/Proprietary",
    "py_rust_stemmers": "MIT — bundled LICENSE file; the wheel declares no licence metadata",
    "tiktoken": "MIT — the License field holds the full MIT text, not an identifier",
}


def normalize(expression: str) -> str:
    return NORMALIZE.get(expression.strip().upper(), expression.strip())


def token_allowed(token: str) -> bool:
    return normalize(token) in ALLOWED


def expression_allowed(expression: str) -> bool:
    """AND requires all sides allowed; OR requires any side allowed."""
    expression = normalize(expression)
    if expression in ALLOWED:
        return True
    if "; " in expression:
        # pip-licenses joins several classifiers with "; ". Treated as AND so a
        # package passes only when every licence it lists is allowed.
        return all(expression_allowed(part) for part in expression.split("; "))
    if " OR " in expression:
        return any(token_allowed(t) for t in expression.split(" OR "))
    if " AND " in expression:
        return all(token_allowed(t) for t in expression.split(" AND "))
    return False


# Pins that override a forbidden marker. Kept apart from EXCEPTIONS so a copyleft
# licence is never waved through by accident: each one is a named decision.
FORBIDDEN_EXCEPTIONS: dict[str, str] = {
    # The crew checkpointer (langgraph-checkpoint-postgres) needs psycopg.
    # LGPL library imported unmodified as an ordinary pip dependency, so users
    # can replace it; no psycopg source is vendored or changed.
    "psycopg": "LGPL-3.0-only — unmodified library dependency (crew checkpointer)",
    "psycopg-binary": "LGPL-3.0-only — binary wheel of psycopg",
    "psycopg-pool": "LGPL-3.0-only — psycopg's connection pool",
}


def check(name: str, expression: str, violations: list[str]) -> None:
    if name in FORBIDDEN_EXCEPTIONS:
        return
    upper = expression.upper()
    if any(marker in upper for marker in FORBIDDEN_MARKERS):
        violations.append(f"FORBIDDEN  {name}: {expression}")
        return
    if expression_allowed(expression):
        return
    if name in EXCEPTIONS:
        return
    violations.append(f"UNKNOWN    {name}: {expression} (not in allowlist, no exception pin)")


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def expected_license(path: str) -> str:
    """What a manifest at `path` must declare."""
    if path.startswith(PERIMETER):
        return PERIMETER_LICENSE
    return CORE_LICENSE


def read_manifest(path: Path) -> tuple[str | None, str | None]:
    """(name, license) of a pyproject.toml or package.json; (None, None) if it names no package."""
    if path.name == "package.json":
        data = json.loads(path.read_text())
        return data.get("name"), data.get("license")
    project = tomllib.loads(path.read_text()).get("project")
    if not project:
        return None, None
    license_value = project.get("license")
    if isinstance(license_value, dict):  # legacy `{text = ...}` / `{file = ...}` form
        license_value = license_value.get("text")
    return project.get("name"), license_value


def tracked(root: Path, *patterns: str) -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "--", *patterns], cwd=root, check=True, capture_output=True, text=True
    )
    return sorted(line for line in out.stdout.splitlines() if line)


def audit_repository(root: Path, violations: list[str]) -> set[str]:
    """License boundary check over our own files. Returns the first-party package names."""
    first_party: set[str] = set()
    patterns = ("pyproject.toml", "*/pyproject.toml", "package.json", "*/package.json")
    manifests = tracked(root, *patterns)
    for rel in manifests:
        name, declared = read_manifest(root / rel)
        if name is None:
            continue
        first_party.add(canonical(name))
        want = expected_license(rel)
        if declared != want:
            violations.append(f"BOUNDARY   {rel}: declares {declared!r}, its folder is {want}")

    for rel, want in LICENSE_FILES.items():
        path = root / rel
        if not path.is_file():
            violations.append(f"BOUNDARY   {rel}: missing, its folder is {want}")
        elif LICENSE_HEADINGS[want] not in path.read_text()[:400]:
            violations.append(f"BOUNDARY   {rel}: is not the {want} text")
    for folder in PERIMETER:
        if not (root / folder / "NOTICE").is_file():
            violations.append(f"BOUNDARY   {folder}NOTICE: missing (perimeter copyright notice)")
    return first_party


def main(py_report: Path, js_report: Path, root: Path = REPO_ROOT) -> int:
    violations: list[str] = []
    first_party = audit_repository(root, violations)

    for dist in json.loads(py_report.read_text()):
        if canonical(dist["Name"]) not in first_party:
            check(dist["Name"], dist["License"], violations)

    for license_expr, packages in json.loads(js_report.read_text()).items():
        for package in packages:
            if canonical(package["name"]) not in first_party:
                check(package["name"], license_expr, violations)

    if violations:
        print("License audit FAILED (dependencies, license boundary):")
        for violation in sorted(set(violations)):
            print(f"  {violation}")
        return 1
    print("License audit passed (allowlist, license boundary).")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2])))
