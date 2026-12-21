"""Wave C — the community catalog's registry configuration.

Two settings decide whether this instance ever talks to a registry at all:

- `community_catalog_enabled` (workspace `settings` jsonb, default **false**)
  is the gate. **The feature is gated by this flag, never by the presence of a
  URL** — an instance ships with a working default registry URL and still
  fetches nothing until a workspace turns the flag on.
- `community_catalog_url` (same jsonb, default unset) is an optional
  per-workspace override of `Settings.registry_url`. An enterprise points it
  at their own mirror; an air-gapped org points it at a file they control
  (catalog spec).

Both live in the workspace `settings` jsonb rather than in new columns, the
same way `guardrail_model_profile` does (0022) — no migration, and the row is
already inside the caller's RLS scope.

The fetch, signature verification and cache land beside this.
"""

import base64
import binascii
import hashlib
import hmac
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

logger = logging.getLogger(__name__)

__all__ = [
    "ENABLED_SETTING",
    "MAX_INDEX_BYTES",
    "REFRESH_INTERVAL_S",
    "URL_SETTING",
    "IndexResult",
    "IndexState",
    "PackageVerificationError",
    "RegistryConfig",
    "RegistryEntry",
    "RegistryIndex",
    "clear_index_cache",
    "fetch_package",
    "find_entry",
    "load_index",
    "read_registry_config",
    "verify_detached",
    "write_registry_config",
]

ENABLED_SETTING = "community_catalog_enabled"
URL_SETTING = "community_catalog_url"

_WS = "id = NULLIF(current_setting('app.workspace_id', true), '')::uuid"


@dataclass(frozen=True)
class RegistryConfig:
    """The effective registry configuration for one workspace."""

    enabled: bool
    url: str
    #: True when `url` came from the workspace override rather than the
    #: instance default. The settings UI renders the advanced field differently
    #: for the two, and logs which one it fetched.
    url_is_override: bool


async def read_registry_config(conn: AsyncConnection, *, default_url: str) -> RegistryConfig:
    """Read the caller's workspace registry config, instance defaults filled in.

    A workspace with no `settings` keys at all reads as disabled on the
    instance default URL, which is the shipped state.
    """
    row = (
        await conn.execute(
            text(
                f"SELECT settings->>:enabled_key AS enabled, settings->>:url_key AS url"
                f" FROM workspaces WHERE {_WS}"
            ),
            {"enabled_key": ENABLED_SETTING, "url_key": URL_SETTING},
        )
    ).first()
    if row is None:
        return RegistryConfig(enabled=False, url=default_url, url_is_override=False)
    override = row.url or None
    return RegistryConfig(
        # The jsonb value is a real boolean, so `->>` renders it "true"/"false";
        # anything else (a hand-edited row, a legacy string) is not "on".
        enabled=row.enabled == "true",
        url=override or default_url,
        url_is_override=override is not None,
    )


async def write_registry_config(
    conn: AsyncConnection, *, enabled: bool, url_override: str | None
) -> None:
    """Set the gate and the URL override. `url_override=None` clears the override
    so the workspace follows the instance default again."""
    await conn.execute(
        text(
            f"UPDATE workspaces SET settings = jsonb_set(settings, :path,"
            f" to_jsonb(CAST(:value AS boolean)), true), updated_at = now() WHERE {_WS}"
        ),
        # asyncpg binds the text[] path from a Python list — a "{key}" literal
        # string raises DataError at execute time (the 0022 lesson).
        {"path": [ENABLED_SETTING], "value": enabled},
    )
    if url_override:
        await conn.execute(
            text(
                f"UPDATE workspaces SET settings = jsonb_set(settings, :path,"
                f" to_jsonb(CAST(:value AS text)), true), updated_at = now() WHERE {_WS}"
            ),
            {"path": [URL_SETTING], "value": url_override},
        )
    else:
        await conn.execute(
            text(
                f"UPDATE workspaces SET settings = settings - :key, updated_at = now() WHERE {_WS}"
            ),
            {"key": URL_SETTING},
        )


# =============================================================================
# Index fetch, verification and cache (catalog spec)
# =============================================================================
#
# The order below is the whole security posture and is not rearrangeable:
#
#     fetch bytes -> verify detached signature -> *then* parse entries
#
# Verifying before parsing means a tampered index never reaches the parser, so
# a malformed-but-signed file and a well-formed-but-forged one fail in the same
# place for the same reason.: "If verification fails, the catalog shows
# nothing from that index and says why — it must never fall back to unverified
# content."
#
# **The detached signature lives at `<index_url>.sig`** (raw Ed25519 bytes, or
# their base64). That convention is ours: puts key distribution and the
# publisher-verification process inside the registry service, and that service
# does not exist yet. Decided 2026-09-16 with the owner — see
# Both requests are bare GETs, which is
# also what keeps the assertion below trivially true.

#: How long a cached index is served without re-fetching. The index is a static
#: signed file that regenerates on the registry's own schedule; hourly is far
#: more often than its contents change and still picks up a new publish the
#: same working day.
REFRESH_INTERVAL_S = 3600

#: Hard cap on the index body. The registry design sizes v1 at hundreds of entries / 1-2 MB;
#: this is the "something is very wrong" bound, enforced by the client itself.
MAX_INDEX_BYTES = 16 * 1024 * 1024

#: The degraded states, as a closed set the frontend switches on.
IndexState = Literal["ok", "stale", "unreachable", "unverified", "disabled"]


class HttpClient(Protocol):
    """The slice of `SafeHttpClient` this module uses. Narrow on purpose — it is
    what lets a test assert the properties of the outgoing request without
    standing up a server, and what makes "was a client constructed at all"
    observable."""

    async def get(self, url: str, **kwargs: Any) -> Any: ...
    async def aclose(self) -> None: ...


# -- The entry shape ------------------------------------------------------


class RegistryStats(BaseModel):
    """Every field optional — an entry with no measurements is normal,
    and suppresses small counts rather than rendering a lonely '3'."""

    model_config = ConfigDict(extra="ignore")

    downloads: int | None = None
    downloads_90d: int | None = None
    votes: int | None = None
    vote_score: float | None = None
    measured_at: str | None = None


class RegistryPublisher(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    name: str
    verified_domain: str | None = None
    url: str | None = None


class RegistryRequires(BaseModel):
    """**Five families, not three and not six** — corrected 2026-09-16, see.

    `TemplateRequires` has six; `tools` is deliberately absent here because it
    is informational and never blocks readiness. The other five must all
    travel: readiness for a vendor or community entry is computed *from this
    index*, so a family the index cannot express is a family readiness cannot
    check — and an index carrying only credentials/models/plugins reports
    "Ready to install" for a template needing an MCP server the workspace has
    never connected. Wave A closed that inversion for local entries only.
    """

    model_config = ConfigDict(extra="ignore")

    credentials: list[dict[str, Any]] = Field(default_factory=list)
    models: list[dict[str, Any]] = Field(default_factory=list)
    plugins: list[dict[str, Any]] = Field(default_factory=list)
    mcp: list[dict[str, Any]] = Field(default_factory=list)
    knowledge: list[dict[str, Any]] = Field(default_factory=list)


class RegistryEntry(BaseModel):
    """The entry. `extra="ignore"` because the rule is that adding a field
    is additive — an older instance must keep rendering a newer index."""

    model_config = ConfigDict(extra="ignore")

    id: str
    name: str
    version: str
    title: str
    description: str = ""
    summary: str = ""
    category: str = "uncategorised"
    integrations: list[str] = Field(default_factory=list)
    primitives: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    publisher: RegistryPublisher | None = None
    #: Attested by the *signed index*, never by the package. That is what keeps
    #: intact: a manifest's `metadata.publisher` is a self-declared string
    #: and must never reach this field.
    trust: str = "community"
    requires: RegistryRequires = Field(default_factory=RegistryRequires)
    shape: dict[str, Any] | None = None
    setup_minutes: int = 3
    license: str | None = None
    homepage: str | None = None
    stats: RegistryStats | None = None
    published_at: str | None = None
    updated_at: str | None = None
    package_url: str = ""
    package_sha256: str = ""
    readme_url: str | None = None
    #: Where "Vote on tamtree.dev" points. Carried by the index rather than
    #: derived from the registry origin — the registry service does not exist
    #: yet, and deriving a route we cannot verify would ship links
    #: that 404. Absent means the affordance simply does not render.
    vote_url: str | None = None


class RegistryIndex(BaseModel):
    model_config = ConfigDict(extra="ignore")

    apiVersion: str = ""
    generated_at: str = ""
    next_url: str | None = None
    entries: list[RegistryEntry] = Field(default_factory=list)


# -- the cache -----------------------------------------------------------------


class _Cached:
    __slots__ = ("etag", "fetched_at", "index")

    def __init__(self, index: RegistryIndex, etag: str | None, fetched_at: datetime) -> None:
        self.index = index
        self.etag = etag
        self.fetched_at = fetched_at


#: Keyed by URL, not by workspace: the index is instance-level content and two
#: workspaces pointed at the same registry should not fetch it twice. Nothing
#: workspace-derived is stored here, which is also what keeps true across
#: tenants — the cache cannot become a side channel between them.
_CACHE: dict[str, _Cached] = {}


def clear_index_cache() -> None:
    """Drop every cached index. For tests, and for a future admin 'refresh now'."""
    _CACHE.clear()


class IndexResult:
    """What the catalog endpoint renders from: an index (or none) plus the
    reason, so the states are a value rather than an inference."""

    __slots__ = ("age_seconds", "generated_at", "index", "state")

    def __init__(
        self,
        *,
        index: RegistryIndex | None,
        state: IndexState,
        age_seconds: int | None = None,
        generated_at: str | None = None,
    ) -> None:
        self.index = index
        self.state = state
        self.age_seconds = age_seconds
        self.generated_at = generated_at

    @property
    def entries(self) -> list[RegistryEntry]:
        return list(self.index.entries) if self.index is not None else []


# -- verification --------------------------------------------------------------


def verify_detached(payload: bytes, signature: bytes, public_key_b64: str) -> bool:
    """Ed25519 detached signature over the index's raw bytes.

    Returns False rather than raising for every failure mode — an absent key, a
    malformed key, a malformed signature and a genuinely bad signature all mean
    the same thing to the caller ("do not show this index"), and collapsing
    them here keeps that decision in one place.
    """
    if not public_key_b64:
        # Fail closed. An instance with no pinned key cannot verify, and
        # forbids falling back to unverified content — so no key means no
        # catalog, never an unchecked one.
        logger.warning("catalog index rejected: no pinned registry public key is configured")
        return False
    try:
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key_b64, validate=True))
    except (ValueError, binascii.Error) as exc:  # pragma: no cover - config error
        logger.warning("catalog index rejected: pinned registry key is unusable (%s)", exc)
        return False
    try:
        key.verify(signature, payload)
    except InvalidSignature:
        return False
    return True


def _decode_signature(raw: bytes) -> bytes:
    """A `.sig` file may hold raw signature bytes or their base64 — accept both.

    An Ed25519 signature is exactly 64 bytes; anything else is tried as base64
    before being handed on to fail verification honestly.
    """
    if len(raw) == 64:
        return raw
    try:
        return base64.b64decode(raw.strip(), validate=True)
    except (ValueError, binascii.Error):
        return raw


# -- fetch ---------------------------------------------------------------------


async def load_index(
    *,
    url: str,
    public_key: str,
    client: HttpClient,
    now: datetime | None = None,
) -> IndexResult:
    """Fetch, verify and parse the catalog index, serving cache where the plan
    says to.

    The caller is responsible for **not calling this at all** when the workspace
    setting is off — that is what makes "the setting off ⇒ no fetch is
    attempted" assertable by proving no client was ever constructed.
    """
    now = now or datetime.now(UTC)
    cached = _CACHE.get(url)
    if cached is not None and (now - cached.fetched_at).total_seconds() < REFRESH_INTERVAL_S:
        return IndexResult(index=cached.index, state="ok", generated_at=cached.index.generated_at)

    try:
        # A bare GET. No query string, no custom headers, no body, and
        # nothing derived from workspace state — the URL is the entire request.
        # Filtering, search and ranking all happen client-side over the
        # cached index, which is the only design that is provably not telemetry.
        response = await client.get(url)
        signature_response = await client.get(f"{url}.sig")
    except Exception as exc:
        logger.info("catalog index unreachable at %s (%s)", url, exc)
        return _stale_or_nothing(cached, now)

    if response.status_code != 200 or signature_response.status_code != 200:
        logger.info(
            "catalog index unreachable at %s (index %s, signature %s)",
            url,
            response.status_code,
            signature_response.status_code,
        )
        return _stale_or_nothing(cached, now)

    payload = response.content
    if not verify_detached(payload, _decode_signature(signature_response.content), public_key):
        # Cache nothing, serve nothing — not even the previously-good cache.
        # A failed signature is a statement about the source, and continuing to
        # render yesterday's entries from it would be exactly the fallback
        # the registry rules forbid.
        logger.warning("catalog index at %s failed its signature check", url)
        return IndexResult(index=None, state="unverified")

    try:
        index = RegistryIndex.model_validate(json.loads(payload))
    except (ValueError, TypeError) as exc:
        # Signed but unparseable: the registry published something broken. It is
        # not a trust failure, so it reads as unreachable — the tiers show the
        # "can't reach it right now" notice rather than the alarming one.
        logger.warning("catalog index at %s is signed but unparseable (%s)", url, exc)
        return _stale_or_nothing(cached, now)

    _CACHE[url] = _Cached(index=index, etag=response.headers.get("etag"), fetched_at=now)
    return IndexResult(index=index, state="ok", generated_at=index.generated_at)


def _stale_or_nothing(cached: _Cached | None, now: datetime) -> IndexResult:
    """The two unreachable rows: render from cache with an age stamp, or
    render nothing with the inline notice."""
    if cached is None:
        return IndexResult(index=None, state="unreachable")
    return IndexResult(
        index=cached.index,
        state="stale",
        age_seconds=int((now - cached.fetched_at).total_seconds()),
        generated_at=cached.index.generated_at,
    )


# -- The third link: the package bytes ------------------------------------
#
# The chain the spec names is **index signature → entry digest → downloaded
# bytes**. `load_index` above is the first link and it is the only one Wave C's
# task list mentions; without this function the third link does not exist, and
# installing a federated template would be a plain unchecked fetch — precisely
# the fallback the registry rules forbid. So the catalog can be browsed only as far as it
# can be trusted.


class PackageVerificationError(Exception):
    """The package behind a signed entry could not be obtained *and* proven to
    be the bytes that entry attests to. Carries a sentence fit to show a user,
    because every one of these is something they need to be told rather than a
    condition the app can retry its way out of."""


def find_entry(result: IndexResult, entry_id: str) -> RegistryEntry | None:
    """One entry out of a loaded index, by its immutable `id`."""
    for entry in result.entries:
        if entry.id == entry_id:
            return entry
    return None


async def fetch_package(*, entry: RegistryEntry, client: HttpClient) -> bytes:
    """Download one entry's package and prove it is the one the signed index
    attested to.

    The digest is **required**, not best-effort: an entry that carries no
    `package_sha256` is refused rather than fetched, because a missing digest
    is indistinguishable from an unverifiable one and "we could not check" must
    not read as "it was fine". Same reasoning as the empty pinned key above.
    """
    if not entry.package_url.startswith("https://"):
        raise PackageVerificationError(
            "this template's package address is not an https URL, so it was not downloaded"
        )
    if not entry.package_sha256:
        raise PackageVerificationError(
            "the catalog index does not publish a checksum for this template, "
            "so its download cannot be verified"
        )
    try:
        # A bare GET, exactly as the index fetch requires: the URL came
        # off the signed index and nothing about this workspace is added to it.
        response = await client.get(entry.package_url)
    except Exception as exc:
        raise PackageVerificationError(
            f"could not download this template's package: {exc}"
        ) from exc
    if response.status_code != 200:
        raise PackageVerificationError(
            f"the registry answered {response.status_code} for this template's package"
        )
    data = bytes(response.content)
    digest = hashlib.sha256(data).hexdigest()
    if not hmac.compare_digest(digest.lower(), entry.package_sha256.strip().lower()):
        # The index is signed, so a mismatch means the bytes are not what the
        # signature covers. Nothing is parsed, nothing is cached, nothing is
        # installed.
        logger.warning(
            "package digest mismatch for %s: index says %s, download is %s",
            entry.id,
            entry.package_sha256,
            digest,
        )
        raise PackageVerificationError(
            "this template's download did not match the checksum in the signed catalog, "
            "so nothing was installed"
        )
    return data
