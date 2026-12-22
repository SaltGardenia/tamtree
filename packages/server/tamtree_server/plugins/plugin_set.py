"""The declared plugin set, and the hash that proves convergence.

One vocabulary, three readers. A *plugin set* is a list of pinned pip
requirement lines naming third-party plugin distributions
(`acme-tamtree-confluence==1.2.0`). The operator declares one over the admin API
(`plugin_set_api`), the CLI renders it into the file the image build installs
(`tamtree plugins export-requirements`), and every component reports the set
it actually loaded at boot. Convergence is those hashes being equal.

**Normalizing and hashing lives here once, deliberately.** Three
implementations of "normalize and hash" is exactly how a convergence check comes
to lie: two of them agree, the third reports a permanent mismatch nobody can
explain, and the honest answer ("your worker is running last week's image") stops
being believed. Every producer and consumer of a `set_hash` in this repo calls
`plugin_set_hash`.

Writing a plugin set **cannot cause code execution**, and that is the
whole trust argument for exposing it over an API at all: a revision is data, the
code arrives only when an operator builds a new image from it, outside the
running service. The boot-only load is untouched.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_kernel.registry import LoadedPlugin

__all__ = [
    "EMPTY_SET_HASH",
    "FIRST_PARTY_DISTRIBUTIONS",
    "GENERATED_MARKER",
    "ComponentReport",
    "DeclaredPluginSet",
    "PluginSetError",
    "installed_plugin_set",
    "normalize_distribution",
    "normalize_requirements",
    "parse_requirement_line",
    "plugin_set_hash",
    "read_boot_reports",
    "read_declared_plugin_set",
    "record_plugin_set_boot",
    "refuse_unallowed_distributions",
    "render_requirements_file",
]

logger = logging.getLogger(__name__)


class PluginSetError(ValueError):
    """A declared plugin set is not a valid desired state.

    Carries an author-actionable message: every refusal names the offending
    line, because the caller is an operator typing requirement lines, not a
    program.
    """


#: Distributions this repo ships. They are in the image by construction and are
#: never part of a *declared* plugin set, so they are excluded from the installed
#: set a component reports — otherwise every deployment would report a set no
#: operator ever declared, and nothing would ever converge.
#:
#: Hand-maintained, and `test_plugin_set.py` asserts it equals the `[tool.uv.
#: workspace] members` of the root `pyproject.toml`: adding a first-party package
#: fails that test until it is listed here. A constant rather than a runtime read
#: because a built image has no `pyproject.toml` to consult.
FIRST_PARTY_DISTRIBUTIONS: frozenset[str] = frozenset(
    {
        "tamtree-ai",
        "tamtree-authoring",
        "tamtree-connector-minio",
        "tamtree-embeddings-fastembed",
        "tamtree-engine",
        "tamtree-evals",
        "tamtree-exec",
        "tamtree-guardrails",
        "tamtree-nodes",
        "tamtree-plugin-sdk",
        "tamtree-runner",
        "tamtree-runtime-proto",
        "tamtree-kernel",
        "tamtree-server",
        "tamtree-social-publish",
        "tamtree-testkit",
        "tamtree-vectorstore-opensearch",
        "tamtree-vectorstore-qdrant",
    }
)

_PINNED = re.compile(r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)==(?P<version>[^\s;#]+)$")


def normalize_distribution(name: str) -> str:
    """PEP 503 normalized distribution name: `Acme_Tamtree.Confluence` →
    `acme-tamtree-confluence`. pip treats those as one project, so a plugin set
    must too — otherwise the same declaration written two ways hashes twice."""
    return re.sub(r"[-_.]+", "-", name.strip()).lower()


@dataclass(frozen=True)
class _Requirement:
    name: str
    version: str

    @property
    def line(self) -> str:
        return f"{self.name}=={self.version}"


def parse_requirement_line(line: str) -> tuple[str, str]:
    """`(normalized name, version)` for one pinned requirement line.

    Only the `name==version` shape is accepted — the requirements file format, and the
    reason a `set_hash` means anything across builds. A range or a bare name
    would let two images that both satisfy the declaration disagree about what
    they installed, at which point convergence is unprovable rather than false.
    Comments, environment markers and hash options are refused here rather than
    stripped: silently dropping part of what an operator typed is worse than
    telling them it does not belong.
    """
    stripped = line.strip()
    if not stripped:
        raise PluginSetError("a plugin set contains a blank requirement line")
    match = _PINNED.match(stripped)
    if match is None:
        raise PluginSetError(
            f"requirement {stripped!r} is not an exact pin — every line must be "
            "`name==version` (no ranges, markers, comments or hash options): an "
            "unpinned line makes the set hash meaningless across builds"
        )
    return normalize_distribution(match.group("name")), match.group("version")


def normalize_requirements(lines: Iterable[str]) -> list[str]:
    """Validate, normalize and sort a declared plugin set.

    Duplicate distributions are refused rather than deduplicated: two pins of
    one project is a mistake with two possible fixes, and the operator picks.
    """
    seen: dict[str, str] = {}
    for line in lines:
        name, version = parse_requirement_line(line)
        if name in seen:
            raise PluginSetError(
                f"distribution {name!r} is declared twice ({seen[name]} and {version}) — "
                "a plugin set pins each distribution exactly once"
            )
        seen[name] = version
    return [_Requirement(name, version).line for name, version in sorted(seen.items())]


def plugin_set_hash(lines: Sequence[str]) -> str:
    """sha256 over the normalized, sorted lines — the convergence identity.

    Accepts un-normalized input and normalizes first, so a caller cannot make
    two hashes differ by ordering, spacing or name casing. The empty set has a
    hash like any other (`EMPTY_SET_HASH`): a stock deployment declaring no
    third-party plugins is *converged*, not unknown.
    """
    normalized = normalize_requirements(lines)
    return hashlib.sha256("\n".join(normalized).encode()).hexdigest()


#: The hash of the empty plugin set — a stock image's installed set, and the
#: desired set of an instance that has never written a revision.
EMPTY_SET_HASH: str = hashlib.sha256(b"").hexdigest()


def refuse_unallowed_distributions(lines: Sequence[str], *, allowed: frozenset[str] | None) -> None:
    """Refuse a declared set naming a distribution boot would not load.

    `allowed` is the parsed `TAMTREE_PLUGINS_ALLOWED` (`None` = unset = every
    installed plugin allowed). The desired state must not be able to *declare*
    what boot would *refuse*, or the rollout it triggers can never converge and
    the operator has no way to see why from either side.

    Matched on the normalized distribution name. The allowlist is documented as
    holding plugin *manifest* names, which usually equal the distribution name
    and occasionally do not — so a name present under either spelling passes,
    and only a name matching neither is refused. Being lenient here is right:
    boot is the authority on what loads, and this check exists to catch the
    obvious typo, not to become a second gate that disagrees with it.
    """
    if allowed is None:
        return
    permitted = {normalize_distribution(name) for name in allowed} | set(allowed)
    for line in lines:
        name, _ = parse_requirement_line(line)
        if name not in permitted:
            raise PluginSetError(
                f"distribution {name!r} is not named in TAMTREE_PLUGINS_ALLOWED — boot "
                "would refuse to load it, so declaring it could never converge"
            )


def installed_plugin_set(plugins: Mapping[str, LoadedPlugin]) -> list[str]:
    """The third-party plugin distributions this process actually loaded.

    Takes the loaded-plugin mapping (`registry.plugins()`) rather than the
    registry, so the rule is a pure function of what was loaded.

    Read from the registry's own record of where each plugin came from, not from
    a build-time stamp: a stamp says what the build *meant* to install, and the
    point of the convergence view is to catch the cases where those differ.

    First-party distributions are excluded (they ship in the image and are never
    declared), and so is any plugin whose entry point carried no distribution
    metadata — a `TAMTREE_DEV_PLUGINS_DIR` editable install or a hand-built test
    registry. Those are dev-shaped by definition; counting them would make a
    developer's box permanently divergent from every set they declare.
    """
    lines = [
        f"{normalize_distribution(loaded.distribution)}=={loaded.distribution_version}"
        for loaded in plugins.values()
        if loaded.distribution is not None
        and loaded.distribution_version is not None
        and normalize_distribution(loaded.distribution) not in FIRST_PARTY_DISTRIBUTIONS
    ]
    return normalize_requirements(lines)


_UPSERT_BOOT_REPORT = text(
    "INSERT INTO plugin_set_boot_reports (component, set_hash, requirements, booted_at)"
    " VALUES (:component, :set_hash, CAST(:requirements AS jsonb), now())"
    " ON CONFLICT (component) DO UPDATE SET"
    "  set_hash = EXCLUDED.set_hash,"
    "  requirements = EXCLUDED.requirements,"
    "  booted_at = EXCLUDED.booted_at"
)


async def record_plugin_set_boot(
    engine: AsyncEngine, registry: PluginRegistry, *, component: str
) -> list[str]:
    """Report this component's installed plugin set, at boot. Returns the lines.

    Fail-open like the audit sink it sits beside: a component that cannot write
    its report must still serve. The consequence is honest either way — the
    rollout view shows a stale `booted_at` for it, which reads as "this
    component has not reported", not as "this component has converged".
    """
    lines = installed_plugin_set(registry.plugins())
    try:
        async with engine.begin() as conn:
            await conn.execute(
                _UPSERT_BOOT_REPORT,
                {
                    "component": component,
                    "set_hash": plugin_set_hash(lines),
                    "requirements": json.dumps(lines),
                },
            )
    except Exception:
        logger.warning(
            "plugin-set boot report for component %r failed (dropped)", component, exc_info=True
        )
    return lines


# --- the operator side: render the build input, read the rollout --------


@dataclass(frozen=True)
class DeclaredPluginSet:
    """The current desired state. `revision` is `None` when none was ever
    declared — which is the empty set, not an unknown one."""

    revision: int | None
    requirements: list[str]
    set_hash: str


@dataclass(frozen=True)
class ComponentReport:
    component: str
    set_hash: str
    requirements: list[str]
    booted_at: datetime


async def read_declared_plugin_set(engine: AsyncEngine) -> DeclaredPluginSet:
    async with engine.begin() as conn:
        row = (
            (
                await conn.execute(
                    text(
                        "SELECT id, requirements, set_hash FROM plugin_set_revisions"
                        " ORDER BY id DESC LIMIT 1"
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
    if row is None:
        return DeclaredPluginSet(revision=None, requirements=[], set_hash=EMPTY_SET_HASH)
    return DeclaredPluginSet(
        revision=int(row["id"]),
        requirements=list(row["requirements"]),
        set_hash=str(row["set_hash"]),
    )


async def read_boot_reports(engine: AsyncEngine) -> list[ComponentReport]:
    async with engine.begin() as conn:
        rows = (
            (
                await conn.execute(
                    text(
                        "SELECT component, set_hash, requirements, booted_at"
                        " FROM plugin_set_boot_reports ORDER BY component"
                    )
                )
            )
            .mappings()
            .all()
        )
    return [
        ComponentReport(
            component=str(row["component"]),
            set_hash=str(row["set_hash"]),
            requirements=list(row["requirements"]),
            booted_at=row["booted_at"],
        )
        for row in rows
    ]


#: Marker the drift check and a curious reader both look for. Its presence is
#: the promise that editing the file by hand will be undone by the next export.
GENERATED_MARKER = "# GENERATED by `tamtree plugin export-requirements` — do not edit."


def render_requirements_file(declared: DeclaredPluginSet) -> str:
    """The image build's input, rendered from the declared set.

    Deterministic: same revision in, byte-identical file out, header included.
    There is no timestamp for exactly that reason — a build input that changes
    when nothing changed makes every diff unreviewable and every cache miss.

    The prose the hand-written file carried moves to
    `https://docs.tamtree.io/developer-guide/package/extension-contracts/`; what
    stays here is the part a reader needs *while looking at this file*: where it
    came from, what its hash is, and the allowlist rule that makes being
    installed insufficient.
    """
    revision = (
        "none — no plugin set declared" if declared.revision is None else str(declared.revision)
    )
    lines = [
        GENERATED_MARKER,
        "#",
        "# Third-party Tamtree plugins baked into the image.",
        f"# plugin_set revision: {revision}",
        f"# set hash: {declared.set_hash}",
        "#",
        "# Declare the desired state with `POST /api/admin/plugin-set` (owner-only),",
        "# then re-export, rebuild the image, and roll the deployments —",
        "# `make plugins-recycle` on Compose. See",
        "# https://docs.tamtree.io/developer-guide/package/publishing/ and",
        '# https://docs.tamtree.io/self-hosting/ ("Updating plugins without downtime").',
        "#",
        "# Being installed is necessary but not sufficient: every plugin must also",
        "# be named in `TAMTREE_PLUGINS_ALLOWED` or the boot refuses it. That is the",
        "# point — the loadable set stays an explicit, reviewable decision rather",
        "# than a consequence of the venv's contents.",
    ]
    if not declared.requirements:
        lines.append("#")
        lines.append("# (empty — a stock image ships no third-party code)")
    return "\n".join([*lines, *declared.requirements, ""])
