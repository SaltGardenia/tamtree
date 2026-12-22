"""`local_volume` — index files from a folder mounted on the server.

**Core, not a plugin, and deliberately so.** Reading a mounted filesystem names
no vendor, so the no-vendors-in-core rule does not push it out; and its
security gating is a platform decision that must not be delegated to a third
party — deciding which path escapes are acceptable is exactly the judgement a
plugin should never be making on the platform's behalf.

The gate is one env var, `TAMTREE_KB_VOLUME_ROOTS`: colon-separated absolute
directories this server may read. Unset or empty, the source **does not
register** (`tamtree_server.knowledge.local_volume.register`), so it is absent from
`GET /api/extensions?family=knowledge_sources` and there is nothing for the UI to
hide. One mechanism for "which sources exist", not a second capability flag
beside it.

Path safety, as agreed at the checkpoint:

* **Resolve, then contain.** `Path.resolve()` follows symlinks and normalizes
  `..`, so one containment test catches traversal and symlink escape alike. A
  symlink pointing *inside* a root is fine — curated volumes are routinely built
  out of links — and one pointing outside is refused.
* **Every discovered file is re-checked**, independently. A directory that passed
  grants its contents nothing: the escape a walk actually meets is a link two
  levels down aimed at `/etc`.
* **Files are opened at their resolved path.** The link is followed exactly once,
  at check time, and never again — which closes the gap between checking a path
  and opening it without banning symlinks outright.
* **A file that escapes is skipped, not fatal**, and reported through
  `ctx.warn`. One stray link must not stop a 10,000-file sync; a silent skip
  would leave the user believing they indexed something they did not.
"""

import logging
import mimetypes
from collections.abc import AsyncIterator, Iterable, Sequence
from pathlib import Path
from typing import Any, ClassVar

from tamtree_plugin_sdk.extension_manifest import ExtensionManifest
from tamtree_plugin_sdk.extensions import IngestContext, SourceDocument
from tamtree_plugin_sdk.manifest import ParamField

from tamtree_nodes.knowledge.sources import MAX_DOCUMENT_BYTES

__all__ = [
    "DEFAULT_GLOB",
    "MAX_VOLUME_FILES",
    "LocalVolumeKnowledgeSource",
    "parse_volume_roots",
    "resolve_within",
]

logger = logging.getLogger(__name__)

#: Everything under the folder, recursively. The user's glob is the filter, so
#: the default is the least surprising thing a folder can mean.
DEFAULT_GLOB = "**/*"

#: Ceiling on how many files one volume document may discover, mirroring the
#: crawl's `MAX_CRAWL_PAGES`. A mounted archive can hold millions of files and a
#: mistyped `path` finds all of them; stopping with a warning beats emitting a
#: million `kb_documents` rows nobody asked for. A folder that genuinely needs
#: more is better modelled as several documents with narrower globs.
MAX_VOLUME_FILES = 1000

#: What the parser can actually turn into text (`parse_blocks` handles PDF, HTML
#: and anything decodable). Without a `mime_allowlist` these are what a bare
#: `**/*` indexes — a folder holding JPEGs and `.so` files should not produce
#: chunks of replacement characters, and the alternative default (index
#: everything) is one nobody would choose on purpose. An explicit allowlist
#: overrides this entirely: the user naming a type is a better signal than any
#: guess made here.
_INDEXABLE_MIME_PREFIXES = ("text/",)
_INDEXABLE_MIMES = frozenset(
    {
        "application/pdf",
        "application/json",
        "application/x-ndjson",
        "application/xml",
        "application/xhtml+xml",
        "application/yaml",
        "application/x-yaml",
        "application/csv",
        "application/markdown",
    }
)

#: A file whose type cannot be guessed at all. Kept out of the indexable set on
#: purpose — an unknown extension under `**/*` is far more often a binary than a
#: document, and naming it in `mime_allowlist` is how a user says otherwise.
_UNKNOWN_MIME = "application/octet-stream"


def parse_volume_roots(raw: str) -> tuple[Path, ...]:
    """The configured roots, resolved, with the unusable ones dropped.

    Invalid entries — relative, missing, or not a directory — are logged and
    skipped rather than raising, so a volume that has not mounted yet cannot
    stop the API from booting. That is the ordinary case on a restart racing a
    mount, and an outage is a disproportionate answer to it. If nothing survives
    the source simply does not register, which is the same state as unset.

    Roots are resolved here, once, so the containment test below compares two
    already-real paths — a root that is itself a symlink (`/data` →
    `/mnt/data`) would otherwise never match anything found beneath it.
    """
    roots: list[Path] = []
    for entry in raw.split(":"):
        candidate = entry.strip()
        if not candidate:
            continue
        path = Path(candidate)
        if not path.is_absolute():
            logger.warning(
                "TAMTREE_KB_VOLUME_ROOTS entry %r is not an absolute path; ignoring it", candidate
            )
            continue
        resolved = path.resolve()
        if not resolved.is_dir():
            logger.warning(
                "TAMTREE_KB_VOLUME_ROOTS entry %r is not a directory that exists; ignoring it",
                candidate,
            )
            continue
        if resolved not in roots:
            roots.append(resolved)
    return tuple(roots)


def resolve_within(candidate: str | Path, roots: Sequence[Path]) -> Path:
    """The real path behind `candidate`, or `ValueError` if it escapes the roots.

    The single gate. Everything that reads a byte from disk goes through it —
    the configured `path`, and then every file the walk finds — and it returns
    the *resolved* path precisely so callers open that rather than re-deriving
    one from the string they were given.
    """
    if not roots:
        raise ValueError(
            "this server is not configured to read any folders (TAMTREE_KB_VOLUME_ROOTS is unset)"
        )
    path = Path(candidate)
    if not path.is_absolute():
        raise ValueError(f"{candidate!s} is not an absolute path")
    # `strict=False`: a path that does not exist still normalizes, so a missing
    # file is reported as missing rather than as a containment failure. Two
    # different problems deserve two different messages.
    resolved = path.resolve()
    for root in roots:
        if resolved == root or resolved.is_relative_to(root):
            return resolved
    raise ValueError(f"{candidate!s} is outside the folders this server is allowed to read")


def _is_indexable(mime: str, allowlist: Sequence[str]) -> bool:
    if allowlist:
        return mime in allowlist
    return mime in _INDEXABLE_MIMES or mime.startswith(_INDEXABLE_MIME_PREFIXES)


def _guess_mime(path: Path) -> str:
    guessed, _encoding = mimetypes.guess_type(path.name)
    return guessed or _UNKNOWN_MIME


def _normalize_allowlist(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        candidates: Iterable[str] = value.split(",")
    elif isinstance(value, list | tuple):
        candidates = [str(entry) for entry in value]
    else:
        return ()
    return tuple(entry for entry in (str(c).strip() for c in candidates) if entry)


class LocalVolumeKnowledgeSource:
    """A folder on the server, as one document per file.

    Two shapes behind one kind, chosen by what `path` points at — the same
    discovery/ingest split the crawl has, without a second registered kind to
    explain:

    * a **directory** is a discovery step: glob the tree, emit each file as a
      *discovered* child (no `content_ref`, `source_kind="local_volume"`, its
      resolved path in `source_config`) and yield nothing. Each file is then an
      ordinary document with its own status row, its own content hash and its own
      place in the sync sweep.
    * a **file** is fetched and yielded directly, which is what those children
      come back as, and also what pointing the source at a single file does.

    Reading everything during discovery is the tempting shape here and the wrong
    one: a mounted archive can be terabytes, and enumerating it must not read it.
    """

    kind: ClassVar[str] = "local_volume"
    name: ClassVar[str] = "local_volume"
    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="local_volume",
        display_name="Server folder",
        description="Index files from a folder mounted on this server.",
        tier="code",
        group_label="Built-in",
        params=[
            ParamField(
                name="path",
                label="Folder",
                type="string",
                required=True,
                description="An absolute path inside a folder this server is allowed to read.",
            ),
            ParamField(
                name="glob",
                label="Files to include",
                type="string",
                default=DEFAULT_GLOB,
                description="A pattern, e.g. **/*.md for every Markdown file in every subfolder.",
            ),
            ParamField(
                name="mime_allowlist",
                label="Only these file types",
                type="string",
                description=(
                    "Comma-separated types, e.g. text/markdown, application/pdf. "
                    "Blank indexes every readable text and PDF file."
                ),
            ),
        ],
    )

    def __init__(self, *, roots: Sequence[Path]) -> None:
        # Resolved once at boot by `parse_volume_roots`; the source never reads
        # the environment itself, so a test can hand it a tmp_path and get the
        # production code path rather than a lookalike.
        self._roots = tuple(roots)

    @property
    def roots(self) -> tuple[Path, ...]:
        return self._roots

    def validate_config(self, config: dict[str, Any]) -> None:
        """Refuse a document whose path this server may not read, at create time.

        Called reflectively by the documents API — the same shape already used for
        `re_syncable` — so core asks "can you check this?" rather than knowing
        which kinds have paths. Without it the refusal still happens, but half an
        hour later inside a sweep, on a row the user has stopped looking at.
        """
        resolve_within(str(config.get("path") or ""), self._roots)

    async def fetch(
        self, config: dict[str, Any], ctx: IngestContext
    ) -> AsyncIterator[SourceDocument]:
        # Raises rather than warns: an unreadable *configured* path is the user's
        # own setting being wrong, not data that happens to be awkward, and there
        # is no partial result worth keeping.
        target = resolve_within(str(config.get("path") or ""), self._roots)
        if not target.exists():
            raise FileNotFoundError(f"{target} does not exist on this server")
        if target.is_dir():
            await self._discover(target, config, ctx)
            return _no_documents()
        return await self._read_one(target, ctx)

    async def _discover(self, target: Path, config: dict[str, Any], ctx: IngestContext) -> None:
        glob = str(config.get("glob") or DEFAULT_GLOB).strip() or DEFAULT_GLOB
        allowlist = _normalize_allowlist(config.get("mime_allowlist"))
        await ctx.report_stage("discovering")

        escaped = 0
        oversize = 0
        unreadable = 0
        emitted = 0
        truncated = False
        # Sorted so a re-discovery emits in the same order every time: the
        # parent's content hash folds these URIs, and a hash that moved because
        # the filesystem returned entries in a different order would re-ingest a
        # folder nothing had changed in.
        for entry in sorted(target.glob(glob)):
            if emitted >= MAX_VOLUME_FILES:
                truncated = True
                break
            try:
                # Re-checked per file, independently: `entry` came from inside a
                # root, but a symlink there can point anywhere, and its parent
                # having passed says nothing about it.
                resolved = resolve_within(entry, self._roots)
            except ValueError:
                escaped += 1
                continue
            try:
                # Follows the link (already resolved above) and answers for the
                # real file. Directories, FIFOs, sockets, device nodes and broken
                # links all fail this and are skipped in silence — they are not
                # documents, and warning about them would be noise nobody can act
                # on.
                if not resolved.is_file():
                    continue
                size = resolved.stat().st_size
            except OSError:
                unreadable += 1
                continue
            if size > MAX_DOCUMENT_BYTES:
                # Warned about rather than skipped quietly: the glob asked for
                # this file, so its absence needs explaining. Skipped rather than
                # failed, so one oversized archive does not redden a whole folder.
                oversize += 1
                continue
            mime = _guess_mime(resolved)
            if not _is_indexable(mime, allowlist):
                continue
            await ctx.emit_child(
                SourceDocument(
                    uri=_relative_uri(resolved, target),
                    mime_type=mime,
                    # Discovered, not fetched. The per-child ingest reads
                    # the bytes; enumerating a mounted archive must not.
                    content_ref=None,
                    source_kind=self.kind,
                    # The resolved path, not the one the glob produced: the child
                    # re-checks it anyway, and storing the real path means a link
                    # retargeted between discovery and ingest is caught then
                    # rather than silently followed somewhere new.
                    source_config={"path": str(resolved)},
                    metadata={"filename": resolved.name, "path": _relative_uri(resolved, target)},
                )
            )
            emitted += 1

        if escaped:
            ctx.warn(
                f"{escaped} file(s) skipped: they resolve outside the folders "
                "this server is allowed to read."
            )
        if oversize:
            ctx.warn(
                f"{oversize} file(s) skipped: larger than the {_mb(MAX_DOCUMENT_BYTES)} limit."
            )
        if unreadable:
            ctx.warn(f"{unreadable} file(s) skipped: could not be read.")
        if truncated:
            ctx.warn(
                f"Stopped after {MAX_VOLUME_FILES} files. Narrow the pattern to index the rest."
            )

    async def _read_one(self, target: Path, ctx: IngestContext) -> AsyncIterator[SourceDocument]:
        mime = _guess_mime(target)
        try:
            # The resolved path, opened directly: whatever symlink led here was
            # followed once, during the containment check, and is not consulted
            # again.
            data = target.read_bytes()
        except OSError as exc:
            raise RuntimeError(f"{target} could not be read: {exc}") from exc
        if len(data) > MAX_DOCUMENT_BYTES:
            raise RuntimeError(
                f"{target} is larger than the {_mb(MAX_DOCUMENT_BYTES)} limit for one document"
            )
        content_ref = await ctx.put_object(data, mime)

        async def generate() -> AsyncIterator[SourceDocument]:
            yield SourceDocument(
                uri=str(target),
                mime_type=mime,
                content_ref=content_ref,
                metadata={"filename": target.name, "path": str(target)},
            )

        return generate()


def _relative_uri(resolved: Path, target: Path) -> str:
    """The child's identity: its path relative to the folder being indexed.

    Relative because `emit_child` dedupes on `(parent, uri)` — a root remounted
    at a different absolute path must update its children rather than duplicate
    every one of them — and because it is what a person reading the documents
    table wants to see. The absolute path travels in `source_config`, where the
    ingest needs it.
    """
    try:
        return str(resolved.relative_to(target))
    except ValueError:
        # A symlinked file whose real path lies outside the folder (but inside a
        # root, or it would not be here). Its absolute path is the only honest
        # identity left.
        return str(resolved)


def _mb(size: int) -> str:
    return f"{size // (1024 * 1024)} MB"


async def _no_documents() -> AsyncIterator[SourceDocument]:
    """A discovery run holds no content of its own. The parent's status records
    whether the walk succeeded; `ingest` treats "no pieces" as a clean zero-chunk
    result, exactly as it does for a crawl."""
    return
    yield  # pragma: no cover - unreachable, present to make this a generator
