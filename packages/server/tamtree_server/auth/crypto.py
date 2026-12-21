"""Interim credential crypto: a minimal envelope —
`TAMTREE_ROOT_KEY` wraps per-workspace data-encryption keys (DEKs) in the
0001 `workspace_keys` table; credential payloads are AES-256-GCM under the
workspace's active DEK (newest active row seals; decrypt tries every row).

Deliberately the same shape formalizes into
`EnvelopeEncryptionProvider` — a KMS provider should absorb this module, not replace
it: same table (`root_key_version`/`active` are its rotation seams, pinned
to version 1 / always-active here), same blob layout, so nothing needs
re-encrypting.

Blob layout (both the wrapped DEK and `credentials.data_enc`):
``version byte || 12-byte GCM nonce || ciphertext+tag``.

Version byte:
- ``0x01`` — AES-GCM with no associated data. The wrapped-DEK seal always
  uses this (it is keyed by the root key and has no row identity to bind).
  Legacy `credentials.data_enc` rows written before also carry it and
  still open.
- ``0x02`` — AAD-bound: the GCM associated data is
  ``{workspace_id}:{credential_id}``, so a `credentials.data_enc` blob is
  non-transferable to another row/tenant even under a shared DEK. Any write or
  `rotate-dek` re-encryption of a credential emits ``0x02``; decrypt opens
  ``0x01`` and ``0x02`` transparently, so no separate data migration is needed.
"""

import logging
import secrets
from hashlib import sha256
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from tamtree_server.db.tenant import set_tenant
from tamtree_server.platform.settings import Settings

__all__ = [
    "CredentialDecryptionError",
    "EnvelopeCrypto",
    "account_secret_aad",
    "credential_aad",
    "resolve_previous_root_key",
    "resolve_root_key",
]


logger = logging.getLogger("tamtree.crypto")

_VERSION_LEGACY = b"\x01"  # AAD-less (wrapped DEKs; earlier credential rows)
_VERSION_AAD = b"\x02"  # GCM associated data binds the blob to its row
_NONCE_BYTES = 12
MIN_ROOT_KEY_CHARS = 32


class CredentialDecryptionError(Exception):
    """A stored blob will not open under any key this process holds.

    Raised instead of letting `cryptography`'s `InvalidTag` escape, because the
    two causes are operational and both have an answer a human can act on: the
    root key changed (rotate with `TAMTREE_ROOT_KEY_PREVIOUS` set),
    or the workspace DEK that sealed the payload is gone and the credential must
    be re-entered. `app.py` maps this to a 409 rather than the bare
    `500 Internal Server Error` that told a user nothing.

    A blob that simply does not match (the AAD binding rejecting a row it
    does not belong to) is *not* this — that stays `InvalidTag`, because it is a
    tamper signal and not an invitation to re-enter a secret.
    """


def resolve_root_key(settings: Settings) -> bytes:
    """Boot rule: prod refuses to start without a strong root
    key; dev auto-generates an ephemeral one with a loud warning (stored
    credentials will not decrypt after a restart)."""
    key = settings.root_key
    if key and len(key) >= MIN_ROOT_KEY_CHARS:
        return sha256(key.encode()).digest()
    if settings.env == "prod":
        raise RuntimeError(
            f"TAMTREE_ROOT_KEY must be set to at least {MIN_ROOT_KEY_CHARS}"
            " characters in TAMTREE_ENV=prod"
        )
    if key:
        logger.warning(
            "TAMTREE_ROOT_KEY is shorter than %s characters — generating an ephemeral one",
            MIN_ROOT_KEY_CHARS,
        )
    else:
        logger.warning("TAMTREE_ROOT_KEY is unset — stored credentials will not survive a restart")
    return sha256(secrets.token_bytes(48)).digest()


def resolve_previous_root_key(settings: Settings) -> bytes | None:
    """The prior root key (from `TAMTREE_ROOT_KEY_PREVIOUS`) used to
    unwrap DEKs not yet re-wrapped by `tamtree keys rotate-root`. Returns
    `None` outside a rotation window (the var is unset)."""
    key = settings.root_key_previous
    if not key:
        return None
    return sha256(key.encode()).digest()


def _wrong_root_key_message(workspace_id: str) -> str:
    """The workspace has DEKs on record that will not unwrap. Recoverable, and
    the message says how: `rotate-root` re-wraps them given the old key."""
    return (
        f"the encryption key for workspace {workspace_id} cannot be unwrapped with the current"
        " TAMTREE_ROOT_KEY -- run `tamtree keys rotate-root` with TAMTREE_ROOT_KEY_PREVIOUS set"
        " to the previous key, or re-enter this workspace's credentials"
    )


def credential_aad(workspace_id: str, credential_id: str) -> bytes:
    """Associated data for a `credentials.data_enc` blob: binds the
    ciphertext to its `{workspace_id}:{credential_id}` row, so a blob lifted into
    another credential/tenant fails to decrypt even under a shared DEK. Every
    reader of the `credentials` table (the credential provider and model
    credentials alike) must pass this, since `rotate_dek` upgrades the whole
    table to the `0x02` AAD-bound layout."""
    return f"{workspace_id}:{credential_id}".encode()


def account_secret_aad(table: str, user_id: str) -> bytes:
    """Associated data for an account-wide secret: `{table}:{user_id}`, so a
    blob copied onto another account's row does not open."""
    return f"{table}:{user_id}".encode()


def _seal(key: bytes, plaintext: bytes, aad: bytes | None = None) -> bytes:
    """Seal `plaintext`. When `aad` is given, bind it as GCM associated data and
    tag the blob `0x02`; otherwise emit the AAD-less `0x01` layout."""
    nonce = secrets.token_bytes(_NONCE_BYTES)
    version = _VERSION_AAD if aad is not None else _VERSION_LEGACY
    return version + nonce + AESGCM(key).encrypt(nonce, plaintext, aad)


def _open(key: bytes, blob: bytes, aad: bytes | None = None) -> bytes:
    """Open a blob. The version byte selects the associated data: `0x01` opens
    AAD-less (legacy/DEK-wrap); `0x02` requires the caller-supplied `aad`."""
    version = blob[:1]
    if version == _VERSION_LEGACY:
        associated = None
    elif version == _VERSION_AAD:
        associated = aad
    else:
        raise ValueError("unknown credential blob version")
    nonce = blob[1 : 1 + _NONCE_BYTES]
    return AESGCM(key).decrypt(nonce, blob[1 + _NONCE_BYTES :], associated)


class EnvelopeCrypto:
    """Envelope encryption against one root key. Callers pass a connection
    that already carries the workspace's RLS context (`app.workspace_id`) —
    the `workspace_keys` policy scopes reads to it."""

    def __init__(self, root_key: bytes, *, previous_root_key: bytes | None = None) -> None:
        if len(root_key) != 32:
            raise ValueError("root key must be 32 bytes (use resolve_root_key)")
        if previous_root_key is not None and len(previous_root_key) != 32:
            raise ValueError("previous root key must be 32 bytes (use resolve_previous_root_key)")
        self._root_key = root_key
        self._previous_root_key = previous_root_key

    @staticmethod
    def _opens(key: bytes, wrapped: bytes) -> bool:
        try:
            _open(key, wrapped)
        except (InvalidTag, ValueError):
            return False
        return True

    def _unwrap_dek(self, wrapped: bytes) -> bytes:
        """Unwrap a stored DEK under the current root key, falling back
        to `TAMTREE_ROOT_KEY_PREVIOUS` for rows a `rotate-root` has not yet
        re-wrapped."""
        wrapped = bytes(wrapped)
        try:
            return _open(self._root_key, wrapped)
        except (InvalidTag, ValueError):
            if self._previous_root_key is not None:
                return _open(self._previous_root_key, wrapped)
            raise

    async def _dek(self, conn: AsyncConnection, workspace_id: str) -> bytes:
        """Return the newest active DEK for sealing new payloads, minting the
        workspace's first one if it has none.

        Deliberately uncached, and the reason is a data-loss bug this had:
        an in-process ``{workspace_id: dek}`` cache was populated here, at the
        point of *minting*, before the surrounding transaction committed. Any
        rollback afterwards -- and the pre-fix `decrypt` reached this branch and
        then raised, so a single failed read did it -- left the process holding a
        DEK that exists nowhere else. Every credential it sealed from then on
        went to disk under a key that vanished at restart, leaving exactly the
        state this was found in: `credentials` rows with a valid AEAD blob and an
        empty `workspace_keys` table, permanently unreadable.

        Caching committed state would be safe, but only worth it for a single
        indexed lookup on a user-driven write path -- and it also went stale
        across processes, since `rotate-dek` in the CLI could not invalidate the
        running api's and worker's copies."""
        select = text(
            "SELECT dek_wrapped FROM workspace_keys"
            " WHERE workspace_id = :ws AND active"
            " ORDER BY created_at, id LIMIT 1"
        )
        row = (await conn.execute(select, {"ws": workspace_id})).first()
        if row is None:
            await conn.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended('workspace_keys:' || :ws, 0))"),
                {"ws": workspace_id},
            )
            row = (await conn.execute(select, {"ws": workspace_id})).first()
        if row is None:
            await conn.execute(
                text(
                    "INSERT INTO workspace_keys (workspace_id, dek_wrapped, root_key_version)"
                    " VALUES (:ws, :dek, 1)"
                ),
                {"ws": workspace_id, "dek": _seal(self._root_key, secrets.token_bytes(32))},
            )
            row = (await conn.execute(select, {"ws": workspace_id})).one()
        try:
            dek = self._unwrap_dek(bytes(row.dek_wrapped))
        except (InvalidTag, ValueError) as error:
            # The stored DEK predates the current root key. Note this blocks
            # *sealing* too, so a workspace in this state cannot even save a new
            # credential -- `_dek` only mints a row when none exists, and one
            # does.
            raise CredentialDecryptionError(_wrong_root_key_message(workspace_id)) from error
        return dek

    async def _stored_deks(
        self, conn: AsyncConnection, workspace_id: str
    ) -> tuple[list[bytes], int]:
        """The workspace's stored DEKs that unwrap under the key(s) this process
        holds (newest first — decrypt tries each until one opens), and how many
        rows there were.

        The count is what separates the two ways of having no usable key, which
        have opposite answers: rows that will not unwrap mean the root key
        changed and a `rotate-root` recovers them, while no rows at all mean the
        key itself is gone and only re-entering the secret helps."""
        select = text(
            "SELECT dek_wrapped FROM workspace_keys"
            " WHERE workspace_id = :ws"
            " ORDER BY created_at DESC, id DESC"
        )
        rows = (await conn.execute(select, {"ws": workspace_id})).all()
        deks: list[bytes] = []
        for row in rows:
            try:
                deks.append(self._unwrap_dek(bytes(row.dek_wrapped)))
            except (ValueError, InvalidTag):
                continue
        return deks, len(rows)

    async def encrypt(
        self,
        conn: AsyncConnection,
        workspace_id: str,
        plaintext: str,
        *,
        aad: bytes | None = None,
    ) -> bytes:
        """Seal `plaintext` under the workspace's active DEK. Pass `aad`
        to bind the blob to a specific row (`credentials`); leave it unset for
        row-agnostic payloads (model credentials) to keep the `0x01` layout."""
        return _seal(await self._dek(conn, workspace_id), plaintext.encode(), aad)

    async def decrypt(
        self,
        conn: AsyncConnection,
        workspace_id: str,
        blob: bytes,
        *,
        aad: bytes | None = None,
    ) -> str:
        # A read never mints a key. It used to fall back to `_dek` when no stored
        # DEK opened, which could only ever produce a brand-new key that by
        # definition decrypts nothing -- while leaving an uncommitted row behind
        # when this then raised. Reading is not a reason to create key material.
        stored, row_count = await self._stored_deks(conn, workspace_id)
        last_error: Exception | None = None
        for dek in stored:
            try:
                return _open(dek, bytes(blob), aad).decode()
            except (InvalidTag, ValueError) as error:
                last_error = error
                continue
        if row_count and not stored:
            # Keys on record, not one of them openable: the root key moved, and
            # that is recoverable given the old one.
            raise CredentialDecryptionError(_wrong_root_key_message(workspace_id)) from last_error
        # Either the workspace has no key at all, or it has working keys and this
        # blob opens under none of them — meaning the DEK that sealed *this* row
        # is gone while the workspace has since minted another. Both are the same
        # loss and take the same answer.
        #
        # The non-transferable blob (right workspace, wrong credential id)
        # also lands here and is not a data loss. It is not separable from the
        # outside — both are "a blob that no live key opens" — and only a caller
        # passing an AAD that is not the row's own produces it, which the API
        # never does. Reporting the recoverable reading of an ambiguous failure
        # beats answering a real user a bare 500, which is what the alternative
        # (re-raising InvalidTag) did to two live credentials.
        raise CredentialDecryptionError(
            "this credential cannot be decrypted: it was encrypted under a key this instance no"
            " longer has. Re-enter the secret to store it under the current key."
        ) from last_error

    # -- account-wide secrets ----------------------------------------------------
    #
    # A user spans workspaces, so a secret that belongs to the account (the
    # second factor's TOTP seed) has no workspace DEK to sit under. It is
    # sealed with the root key directly, AAD-bound to its row like a
    # credential, and `rotate-root` re-seals it (`reseal_account_secrets`).

    def seal_account_secret(self, plaintext: bytes, *, aad: bytes) -> bytes:
        return _seal(self._root_key, plaintext, aad)

    def open_account_secret(self, blob: bytes, *, aad: bytes) -> bytes:
        """Open under the current root key, falling back to
        `TAMTREE_ROOT_KEY_PREVIOUS` for a row a `rotate-root` has not reached."""
        blob = bytes(blob)
        for key in (self._root_key, self._previous_root_key):
            if key is None:
                continue
            try:
                return _open(key, blob, aad)
            except (InvalidTag, ValueError):
                continue
        raise CredentialDecryptionError(
            "an account secret cannot be decrypted with the current TAMTREE_ROOT_KEY -- run"
            " `tamtree keys rotate-root` with TAMTREE_ROOT_KEY_PREVIOUS set to the previous key"
        )

    async def reseal_account_secrets(
        self, engine: AsyncEngine, *, user_ids: list[str] | None = None
    ) -> int:
        """Re-seal every `user_mfa` secret under the current root key. Rows
        already under it are skipped, so a re-run is safe. Returns how many
        rows were re-sealed. `user_ids` scopes it to some accounts (default:
        all), as `workspace_ids` does for `rotate_root`."""
        resealed = 0
        async with engine.begin() as conn:
            select = "SELECT user_id, totp_secret_enc FROM user_mfa"
            params: dict[str, Any] = {}
            if user_ids is not None:
                select += " WHERE user_id = ANY(CAST(:ids AS uuid[]))"
                params["ids"] = user_ids
            rows = (await conn.execute(text(select), params)).all()
            for row in rows:
                aad = account_secret_aad("user_mfa", str(row.user_id))
                blob = bytes(row.totp_secret_enc)
                try:
                    _open(self._root_key, blob, aad)
                    continue  # already under the current key
                except (InvalidTag, ValueError):
                    pass
                if self._previous_root_key is None:
                    raise RuntimeError(
                        "a second-factor secret is not sealed under the current root key and"
                        " TAMTREE_ROOT_KEY_PREVIOUS is unset -- cannot rotate"
                    )
                secret = _open(self._previous_root_key, blob, aad)
                await conn.execute(
                    text("UPDATE user_mfa SET totp_secret_enc = :blob WHERE user_id = :id"),
                    {"blob": _seal(self._root_key, secret, aad), "id": row.user_id},
                )
                resealed += 1
        return resealed

    # -- Rotation ------------------------------------------------------

    async def rotate_root(
        self, engine: AsyncEngine, *, workspace_ids: list[str] | None = None
    ) -> int:
        """`tamtree keys rotate-root`: re-wrap every workspace DEK under the
        current root key (bumping `root_key_version`). A DEK already wrapped
        under the current key is skipped, so the operation is idempotent and a
        re-run after a partial/crashed rotation completes cleanly. Returns the
        number of DEKs re-wrapped. Requires `TAMTREE_ROOT_KEY_PREVIOUS`.

        `workspace_ids` scopes the rotation to a subset (default: every
        workspace); the CLI rotates all, but a caller can migrate one tenant."""
        if workspace_ids is None:
            async with engine.begin() as conn:
                workspace_ids = [
                    str(row)
                    for row in (await conn.execute(text("SELECT id FROM workspaces"))).scalars()
                ]
        rewrapped = 0
        for workspace_id in workspace_ids:
            async with engine.begin() as conn:
                await set_tenant(conn, str(workspace_id))
                rows = (
                    await conn.execute(
                        text("SELECT id, dek_wrapped FROM workspace_keys WHERE workspace_id = :ws"),
                        {"ws": str(workspace_id)},
                    )
                ).all()
                for row in rows:
                    wrapped = bytes(row.dek_wrapped)
                    if self._opens(self._root_key, wrapped):
                        continue  # already re-wrapped — idempotent skip
                    if self._previous_root_key is None:
                        raise RuntimeError(
                            "a DEK is not wrapped under the current root key and"
                            " TAMTREE_ROOT_KEY_PREVIOUS is unset — cannot rotate"
                        )
                    dek = _open(self._previous_root_key, wrapped)
                    await conn.execute(
                        text(
                            "UPDATE workspace_keys SET dek_wrapped = :dek,"
                            " root_key_version = root_key_version + 1, updated_at = now()"
                            " WHERE id = :id"
                        ),
                        {"dek": _seal(self._root_key, dek), "id": row.id},
                    )
                    rewrapped += 1
        return rewrapped

    async def rotate_dek(self, engine: AsyncEngine, workspace_id: str) -> int:
        """`tamtree keys rotate-dek --workspace <id>`: mint a fresh active DEK
        (older rows kept `active=false` so their ciphertexts still decrypt) and
        re-encrypt the workspace's credentials under it in batches of 100. The
        re-encryption is a full resumable pass — re-running after a crash
        re-seals every credential under the newest active DEK, losing or
        double-encrypting none. Returns the number of credentials re-encrypted."""
        new_dek = secrets.token_bytes(32)
        async with engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            version = (
                await conn.execute(
                    text(
                        "SELECT COALESCE(MAX(root_key_version), 1) FROM workspace_keys"
                        " WHERE workspace_id = :ws"
                    ),
                    {"ws": workspace_id},
                )
            ).scalar_one()
            await conn.execute(
                text(
                    "UPDATE workspace_keys SET active = false, updated_at = now()"
                    " WHERE workspace_id = :ws AND active"
                ),
                {"ws": workspace_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO workspace_keys"
                    " (workspace_id, dek_wrapped, root_key_version, active)"
                    " VALUES (:ws, :dek, :version, true)"
                ),
                {"ws": workspace_id, "dek": _seal(self._root_key, new_dek), "version": version},
            )
        # No cache to invalidate: every reader re-reads `workspace_keys`, so the
        # new active DEK is live for the api and worker the moment this commits,
        # not just for whichever process ran the rotation.
        return await self._reencrypt_credentials(engine, workspace_id, new_dek)

    async def _reencrypt_credentials(
        self, engine: AsyncEngine, workspace_id: str, target_dek: bytes
    ) -> int:
        migrated = 0
        cursor: Any = None
        while True:
            async with engine.begin() as conn:
                await set_tenant(conn, workspace_id)
                where = " AND id > :cursor" if cursor is not None else ""
                params = {"ws": workspace_id} | ({"cursor": cursor} if cursor is not None else {})
                rows = (
                    await conn.execute(
                        text(
                            "SELECT id, data_enc FROM credentials WHERE workspace_id = :ws"
                            f"{where} ORDER BY id LIMIT 100"
                        ),
                        params,
                    )
                ).all()
                if not rows:
                    return migrated
                for row in rows:
                    # Bind each credential blob to its {workspace}:{id};
                    # decrypt handles legacy 0x01 rows, the re-seal upgrades to 0x02.
                    aad = credential_aad(workspace_id, str(row.id))
                    plaintext = await self.decrypt(conn, workspace_id, bytes(row.data_enc), aad=aad)
                    await conn.execute(
                        text(
                            "UPDATE credentials SET data_enc = :data, updated_at = now()"
                            " WHERE id = :id"
                        ),
                        {"data": _seal(target_dek, plaintext.encode(), aad), "id": row.id},
                    )
                    migrated += 1
                cursor = rows[-1].id
