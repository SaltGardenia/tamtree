# mypy: disable-error-code="import-untyped"
# (asyncpg ships no type information.)
"""pgvector adapter: a knowledge base's passages in the customer's own PostgreSQL.

Bring-your-own Postgres (knowledge indexing Phase 7). Each knowledge base, and
each index generation of one, is a table in the schema the connection names:
`tt_` plus a hash of `(workspace, key)`, because a workspace id and a
generation key together pass Postgres's 63-character identifier limit. A small
registry table, `tamtree_collections`, records each table's owner, width and
metric, which is how a width or metric change is refused rather than silently
recreated, and how `describe` answers without guessing.

Keyword search is Postgres full-text search (`ts_rank_cd` over a generated
`tsvector`), with the query's words OR-ed so a question is ranked by what it
shares with each passage rather than required in full. Hybrid is fused in
Tamtree (`VectorStoreAdapterBase`).

An existing table can be attached read-only (ADR D3): any table in the schema
with a `vector` column, read through an `AttachedMapping` of its columns.

Every statement is parameterized; the only names built into SQL are the
connection's schema and table names, validated and quoted by `_quote`.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import re
from collections.abc import AsyncIterator, Sequence
from typing import Any, ClassVar

from tamtree_plugin_sdk import (
    GROUP_VECTOR_STORES,
    AdapterCapabilities,
    AttachedMapping,
    Chunk,
    ClientCache,
    CollectionInfo,
    CollectionMetricError,
    CollectionWidthError,
    CredentialRequirement,
    ExtensionManifest,
    ParamField,
    ParamOption,
    PluginRegistrar,
    ProviderHealth,
    ScoredChunk,
    StoreProbe,
    VectorStoreAdapterBase,
)
from tamtree_plugin_sdk.vectorstore import DEFAULT_DISTANCE_METRIC, attached_chunk

__all__ = ["PgvectorAdapter", "register"]

#: pgvector's distance operators and the index operator class for each metric.
_OPERATOR = {"cosine": "<=>", "dot": "<#>", "l2": "<->"}
_OPCLASS = {"cosine": "vector_cosine_ops", "dot": "vector_ip_ops", "l2": "vector_l2_ops"}
#: pgvector's HNSW index takes vectors up to this wide; wider ones are scanned.
_HNSW_MAX_DIMS = 2000
#: The widest `vector` column pgvector allows.
_MAX_DIMS = 16000
_REGISTRY = "tamtree_collections"
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
_SSL_MODES = ("disable", "prefer", "require", "verify-ca", "verify-full")


async def _close(pool: Any) -> None:
    await pool.close()


#: Pools opened (and their schema set up) in this process: (pool id, schema).
_READY: set[tuple[int, str]] = set()
_OPENING: dict[int, asyncio.Lock] = {}

#: One pool per connection configuration, shared by every adapter bound to it:
#: `for_connection` runs per ingest and per search, and a pool each time would
#: be a set of server connections each time, never closed.
_POOLS: ClientCache[Any] = ClientCache(close=_close)


def _quote(name: str) -> str:
    """A schema, table or column name as a quoted identifier. Names come from
    a connection's settings or an attached table's own columns, so anything
    that is not a plain identifier is refused rather than escaped."""
    if not _IDENT.match(name):
        raise ValueError(f"{name!r} is not a usable PostgreSQL name")
    return f'"{name}"'


def _vector(values: Sequence[float]) -> str:
    """A vector as pgvector's text input, `[1,2,3]`."""
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


def _score(metric: str, distance: float) -> float:
    """Higher-is-better, whatever the metric: pgvector returns distances."""
    if metric == "dot":
        return -distance  # `<#>` is the negative inner product
    if metric == "l2":
        return 1.0 / (1.0 + distance)
    return 1.0 - distance


def register(registry: PluginRegistrar) -> None:
    """Register the unbound adapter, or nothing when `asyncpg` is absent."""
    try:  # the plugin's own dependency; absent means no adapter, not a crash
        import asyncpg  # noqa: F401
    except ImportError:
        return
    registry.register(GROUP_VECTOR_STORES, "pgvector", PgvectorAdapter())


class PgvectorAdapter(VectorStoreAdapterBase):
    """pgvector in the customer's own PostgreSQL: one table per (workspace, key)."""

    name = "pgvector"
    # The metric is fixed per table by its HNSW operator class, so core refuses
    # a metric change on a populated knowledge base (D-K2). Keyword search is
    # scored by Postgres; hybrid is fused in Tamtree.
    capabilities = AdapterCapabilities(native_hybrid=False, native_keyword=True, fixed_metric=True)

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="pgvector",
        display_name="PostgreSQL (pgvector)",
        description="Your own PostgreSQL with the pgvector extension.",
        group_label="Bring your own",
        params=[
            ParamField(name="host", label="Host", type="string", required=True),
            ParamField(name="port", label="Port", type="number", default=5432),
            ParamField(name="database", label="Database", type="string", required=True),
            ParamField(
                name="schema",
                label="Schema",
                type="string",
                default="tamtree",
                description="Where Tamtree keeps its tables. Created if it does not exist.",
            ),
            ParamField(
                name="sslmode",
                label="TLS",
                type="options",
                default="require",
                options=[ParamOption(value=mode, label=mode) for mode in _SSL_MODES],
                description="Leave on require unless the server is on a private network.",
            ),
            ParamField(
                name="text_search_config",
                label="Keyword search language",
                type="string",
                default="english",
                description="A PostgreSQL text search configuration, such as english or simple.",
            ),
        ],
        credentials=[
            CredentialRequirement(
                type="basic_auth",
                label="Database user",
                required=True,
            )
        ],
        supports_probe=True,
    )

    def __init__(
        self,
        *,
        host: str = "",
        port: int = 5432,
        database: str = "",
        schema: str = "tamtree",
        sslmode: str = "require",
        text_search_config: str = "english",
        user: str = "",
        password: str = "",
    ) -> None:
        self._host = host
        self._port = int(port or 5432)
        self._database = database
        self._schema = schema or "tamtree"
        self._sslmode = sslmode if sslmode in _SSL_MODES else "require"
        self._ts_config = text_search_config or "english"
        self._user = user
        self._password = password
        self._pool_obj: Any = None
        #: table -> (dim, metric), once read from the registry in this process.
        self._shapes: dict[str, tuple[int, str]] = {}

    # -- configuration --------------------------------------------------------

    def for_connection(
        self, *, params: dict[str, Any], credential: dict[str, str]
    ) -> PgvectorAdapter:
        """A new adapter bound to one connection, never this one changed."""
        return PgvectorAdapter(
            host=str(params.get("host") or ""),
            port=int(params.get("port") or 5432),
            database=str(params.get("database") or ""),
            schema=str(params.get("schema") or "tamtree"),
            sslmode=str(params.get("sslmode") or "require"),
            text_search_config=str(params.get("text_search_config") or "english"),
            user=credential.get("username", ""),
            password=credential.get("password", ""),
        )

    async def _pool(self) -> Any:
        if self._pool_obj is None:
            parts = (
                # A pool belongs to the event loop that opened it.
                str(id(asyncio.get_running_loop())),
                self._host,
                str(self._port),
                self._database,
                self._user,
                self._password,
                self._sslmode,
            )
            self._pool_obj = _POOLS.lease(parts, self._build_pool, holder=self)
        pool = self._pool_obj
        ready = (id(pool), self._schema)
        if ready not in _READY:
            # An asyncpg pool is opened once, by one task; a second task
            # opening it at the same time is an error, so they take turns.
            async with _OPENING.setdefault(id(pool), asyncio.Lock()):
                if ready not in _READY:
                    await pool
                    await self._bootstrap(pool)
                    _READY.add(ready)
        return pool

    def _build_pool(self) -> Any:
        import asyncpg

        if not self._host or not self._database:
            raise ValueError(
                "this pgvector adapter has no server — it is the registry's template;"
                " call for_connection() to bind one"
            )
        ssl: Any = False if self._sslmode == "disable" else self._sslmode
        return asyncpg.create_pool(
            host=self._host,
            port=self._port,
            database=self._database,
            user=self._user or None,
            password=self._password or None,
            ssl=ssl,
            min_size=0,
            max_size=5,
        )

    async def _bootstrap(self, pool: Any) -> None:
        schema = _quote(self._schema)
        async with pool.acquire() as conn:
            exists = await conn.fetchval("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
            if not exists:
                await conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
            await conn.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
            await conn.execute(
                f"CREATE TABLE IF NOT EXISTS {schema}.{_REGISTRY} ("
                " name text PRIMARY KEY, workspace_id text NOT NULL, key text NOT NULL,"
                " dim integer NOT NULL, metric text NOT NULL,"
                " created_at timestamptz NOT NULL DEFAULT now())"
            )

    # -- naming ---------------------------------------------------------------

    @staticmethod
    def _table(workspace_id: str, key: str) -> str:
        digest = hashlib.sha256(f"{workspace_id}\0{key}".encode()).hexdigest()[:40]
        return f"tt_{digest}"

    def _qualified(self, table: str) -> str:
        return f"{_quote(self._schema)}.{_quote(table)}"

    async def _shape(self, table: str) -> tuple[int, str] | None:
        if table in self._shapes:
            return self._shapes[table]
        pool = await self._pool()
        row = await pool.fetchrow(
            f"SELECT dim, metric FROM {_quote(self._schema)}.{_REGISTRY} WHERE name = $1", table
        )
        if row is None:
            return None
        self._shapes[table] = (int(row["dim"]), str(row["metric"]))
        return self._shapes[table]

    # -- collections (CollectionLifecycle) ------------------------------------

    async def create(self, workspace_id: str, key: str, dim: int, metric: str) -> None:
        table = self._table(workspace_id, key)
        metric = metric if metric in _OPERATOR else DEFAULT_DISTANCE_METRIC
        pool = await self._pool()
        async with pool.acquire() as conn, conn.transaction():
            # One writer per table at a time: two callers racing to create it
            # both succeed, and the loser sees the winner's shape.
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", table)
            row = await conn.fetchrow(
                f"SELECT dim, metric FROM {_quote(self._schema)}.{_REGISTRY} WHERE name = $1",
                table,
            )
            if row is not None:
                if int(row["dim"]) != dim:
                    raise CollectionWidthError(table, stored_dim=int(row["dim"]), requested_dim=dim)
                if str(row["metric"]) != metric:
                    raise CollectionMetricError(
                        table, stored_metric=str(row["metric"]), requested_metric=metric
                    )
                return
            qualified = self._qualified(table)
            await conn.execute(
                f"CREATE TABLE IF NOT EXISTS {qualified} ("
                " id text PRIMARY KEY, document_id text NOT NULL, ord integer NOT NULL,"
                " text text NOT NULL, metadata jsonb NOT NULL DEFAULT '{}',"
                f" embedding vector({int(dim)}),"
                " tsv tsvector GENERATED ALWAYS AS"
                f" (to_tsvector('{self._ts_config_name()}'::regconfig, text)) STORED)"
            )
            await conn.execute(
                f"CREATE INDEX IF NOT EXISTS {_quote(table + '_doc')}"
                f" ON {qualified} (document_id, ord)"
            )
            await conn.execute(
                f"CREATE INDEX IF NOT EXISTS {_quote(table + '_tsv')}"
                f" ON {qualified} USING gin (tsv)"
            )
            if dim <= _HNSW_MAX_DIMS:
                await conn.execute(
                    f"CREATE INDEX IF NOT EXISTS {_quote(table + '_vec')} ON {qualified}"
                    f" USING hnsw (embedding {_OPCLASS[metric]})"
                )
            await conn.execute(
                f"INSERT INTO {_quote(self._schema)}.{_REGISTRY}"
                " (name, workspace_id, key, dim, metric)"
                " VALUES ($1, $2, $3, $4, $5)",
                table,
                workspace_id,
                key,
                dim,
                metric,
            )
        self._shapes[table] = (dim, metric)

    def _ts_config_name(self) -> str:
        if not _IDENT.match(self._ts_config):
            raise ValueError(f"{self._ts_config!r} is not a text search configuration")
        return self._ts_config

    async def drop(self, workspace_id: str, key: str) -> None:
        table = self._table(workspace_id, key)
        pool = await self._pool()
        async with pool.acquire() as conn, conn.transaction():
            await conn.execute(f"DROP TABLE IF EXISTS {self._qualified(table)}")
            await conn.execute(
                f"DELETE FROM {_quote(self._schema)}.{_REGISTRY} WHERE name = $1", table
            )
        self._shapes.pop(table, None)

    async def count(self, workspace_id: str, key: str) -> int:
        table = self._table(workspace_id, key)
        if await self._shape(table) is None:
            return 0
        pool = await self._pool()
        return int(await pool.fetchval(f"SELECT count(*) FROM {self._qualified(table)}"))

    async def describe(self, workspace_id: str, key: str) -> CollectionInfo | None:
        table = self._table(workspace_id, key)
        shape = await self._shape(table)
        if shape is None:
            return None
        return CollectionInfo(
            dim=shape[0],
            metric=shape[1],
            count=await self.count(workspace_id, key),
            fields=["document_id", "ord", "text", "metadata"],
        )

    # -- the data plane -------------------------------------------------------

    async def ensure_collection(self, workspace_id: str, kb_id: str, dim: int) -> None:
        table = self._table(workspace_id, kb_id)
        shape = await self._shape(table)
        if shape is not None:
            if shape[0] != dim:
                raise CollectionWidthError(table, stored_dim=shape[0], requested_dim=dim)
            return
        await self.create(workspace_id, kb_id, dim, DEFAULT_DISTANCE_METRIC)

    async def upsert(self, workspace_id: str, kb_id: str, chunks: list[Chunk]) -> None:
        if not chunks:
            return
        table = self._qualified(self._table(workspace_id, kb_id))
        pool = await self._pool()
        await pool.executemany(
            f"INSERT INTO {table} (id, document_id, ord, text, metadata, embedding)"
            " VALUES ($1, $2, $3, $4, $5::jsonb, $6::vector)"
            " ON CONFLICT (id) DO UPDATE SET document_id = EXCLUDED.document_id,"
            " ord = EXCLUDED.ord, text = EXCLUDED.text, metadata = EXCLUDED.metadata,"
            " embedding = EXCLUDED.embedding",
            [
                (
                    chunk.id,
                    chunk.document_id,
                    chunk.ord,
                    chunk.text,
                    json.dumps(chunk.metadata, default=str),
                    _vector(chunk.embedding) if chunk.embedding is not None else None,
                )
                for chunk in chunks
            ],
        )

    async def delete(
        self,
        workspace_id: str,
        kb_id: str,
        *,
        document_id: str | None = None,
        chunk_ids: list[str] | None = None,
    ) -> None:
        table_name = self._table(workspace_id, kb_id)
        if await self._shape(table_name) is None:
            return
        table = self._qualified(table_name)
        pool = await self._pool()
        if document_id is None and chunk_ids is None:
            await pool.execute(f"DELETE FROM {table}")  # purge; the table keeps its width
            return
        if document_id is not None:
            await pool.execute(f"DELETE FROM {table} WHERE document_id = $1", document_id)
        if chunk_ids is not None:
            await pool.execute(f"DELETE FROM {table} WHERE id = ANY($1::text[])", list(chunk_ids))

    async def delete_document_except(
        self, workspace_id: str, kb_id: str, document_id: str, keep_chunk_ids: Sequence[str]
    ) -> None:
        """`DocumentPrunable` (1.7): the document's other chunks, after a re-index."""
        table_name = self._table(workspace_id, kb_id)
        if await self._shape(table_name) is None:
            return
        pool = await self._pool()
        await pool.execute(
            f"DELETE FROM {self._qualified(table_name)}"
            " WHERE document_id = $1 AND NOT (id = ANY($2::text[]))",
            document_id,
            list(keep_chunk_ids),
        )

    @staticmethod
    def _chunk(row: Any, *, embedding: bool = False) -> Chunk:
        metadata = row["metadata"]
        return Chunk(
            id=str(row["id"]),
            document_id=str(row["document_id"]),
            ord=int(row["ord"]),
            text=str(row["text"]),
            embedding=None,
            metadata=json.loads(metadata) if isinstance(metadata, str) else dict(metadata or {}),
        )

    async def dense_search(
        self,
        workspace_id: str,
        kb_id: str,
        embedding: list[float],
        k: int,
        filters: dict[str, Any] | None = None,
        *,
        metric: str = DEFAULT_DISTANCE_METRIC,
    ) -> list[ScoredChunk]:
        """Nearest first. `metric` is the table's own, from the registry: the
        index's operator class fixed it at creation (`fixed_metric`)."""
        table_name = self._table(workspace_id, kb_id)
        shape = await self._shape(table_name)
        if shape is None:
            return []
        operator = _OPERATOR[shape[1]]
        pool = await self._pool()
        rows = await pool.fetch(
            "SELECT id, document_id, ord, text, metadata,"
            f" embedding {operator} $1::vector AS distance"
            f" FROM {self._qualified(table_name)}"
            " WHERE embedding IS NOT NULL AND metadata @> $2::jsonb"
            f" ORDER BY embedding {operator} $1::vector LIMIT $3",
            _vector(embedding),
            json.dumps(filters or {}, default=str),
            k,
        )
        return [
            ScoredChunk(chunk=self._chunk(row), score=_score(shape[1], float(row["distance"])))
            for row in rows
        ]

    async def keyword_search(
        self,
        workspace_id: str,
        kb_id: str,
        query: str,
        k: int,
        filters: dict[str, Any] | None = None,
    ) -> list[ScoredChunk]:
        """Postgres full-text ranking. The query's words are OR-ed, so a passage
        is ranked by how much of the question it shares, not dropped for
        missing one word; stop words fall away in the configuration."""
        table_name = self._table(workspace_id, kb_id)
        if await self._shape(table_name) is None:
            return []
        config = self._ts_config_name()
        pool = await self._pool()
        rows = await pool.fetch(
            "WITH q AS (SELECT nullif(replace(plainto_tsquery("
            f"'{config}'::regconfig, $1)::text, ' & ', ' | '), '')::tsquery AS query)"
            " SELECT id, document_id, ord, text, metadata, ts_rank_cd(tsv, q.query) AS rank"
            f" FROM {self._qualified(table_name)}, q"
            " WHERE q.query IS NOT NULL AND tsv @@ q.query AND metadata @> $2::jsonb"
            " ORDER BY rank DESC, id LIMIT $3",
            query,
            json.dumps(filters or {}, default=str),
            k,
        )
        return [ScoredChunk(chunk=self._chunk(row), score=float(row["rank"])) for row in rows]

    # -- optional capabilities ------------------------------------------------

    async def get_neighbors(
        self, workspace_id: str, kb_id: str, document_id: str, ord: int, radius: int
    ) -> list[Chunk]:
        """`NeighborSearchable` (D-K4): the window around `ord`, without it."""
        table_name = self._table(workspace_id, kb_id)
        if radius <= 0 or await self._shape(table_name) is None:
            return []
        pool = await self._pool()
        rows = await pool.fetch(
            f"SELECT id, document_id, ord, text, metadata FROM {self._qualified(table_name)}"
            " WHERE document_id = $1 AND ord BETWEEN $2 AND $3 AND ord <> $4 ORDER BY ord",
            document_id,
            ord - radius,
            ord + radius,
            ord,
        )
        return [self._chunk(row) for row in rows]

    async def get_chunks(
        self, workspace_id: str, kb_id: str, chunk_ids: Sequence[str]
    ) -> list[Chunk]:
        """`ChunkFetchable`: these chunks of this KB; ids it does not hold drop."""
        table_name = self._table(workspace_id, kb_id)
        if not chunk_ids or await self._shape(table_name) is None:
            return []
        pool = await self._pool()
        rows = await pool.fetch(
            f"SELECT id, document_id, ord, text, metadata FROM {self._qualified(table_name)}"
            " WHERE id = ANY($1::text[])",
            list(chunk_ids),
        )
        return [self._chunk(row) for row in rows]

    async def iter_chunks(
        self, workspace_id: str, kb_id: str, *, document_id: str | None = None
    ) -> AsyncIterator[Chunk]:
        """`ChunkIterable` (3.5a): every chunk in `(document_id, ord)` order,
        a page at a time (keyset paging, so a large KB is never held whole)."""
        table_name = self._table(workspace_id, kb_id)
        if await self._shape(table_name) is None:
            return
        pool = await self._pool()
        after: tuple[str, int, str] = ("", -1, "")
        while True:
            rows = await pool.fetch(
                f"SELECT id, document_id, ord, text, metadata FROM {self._qualified(table_name)}"
                " WHERE ($1::text IS NULL OR document_id = $1)"
                " AND (document_id, ord, id) > ($2, $3, $4)"
                " ORDER BY document_id, ord, id LIMIT 256",
                document_id,
                *after,
            )
            if not rows:
                return
            for row in rows:
                yield self._chunk(row)
            last = rows[-1]
            after = (str(last["document_id"]), int(last["ord"]), str(last["id"]))

    # -- health and probe -----------------------------------------------------

    async def health(self) -> ProviderHealth:
        try:
            pool = await self._pool()
            await pool.fetchval("SELECT 1")
        except Exception as error:  # the database's own words, not a crash
            return ProviderHealth(ok=False, detail=type(error).__name__)
        return ProviderHealth(ok=True)

    async def probe(
        self, config: dict[str, Any], *, credential: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Test settings before they are saved (`StoreProbe`): reach the server,
        sign in, then create a table, write, search and drop it again."""
        found = StoreProbe(ok=False, max_dims=_MAX_DIMS, metrics=list(_OPERATOR), keyword="scored")
        if not str(config.get("host") or "") or not str(config.get("database") or ""):
            return found.model_copy(
                update={"detail": "Host and database are required."}
            ).model_dump()
        adapter = self.for_connection(params=config, credential=credential or {})
        try:
            pool = await adapter._pool()
            version = await pool.fetchval("SHOW server_version")
        except Exception as error:
            message = str(error).lower()
            denied = "password" in message or "authentication" in message
            return found.model_copy(
                update={
                    "reachable": denied,
                    "authenticated": False if denied else None,
                    "detail": "The server refused the user name or password."
                    if denied
                    else f"Couldn't reach the server ({type(error).__name__}).",
                }
            ).model_dump()
        found = found.model_copy(
            update={"reachable": True, "authenticated": True, "version": str(version)}
        )
        workspace, key = (
            "probe",
            f"probe-{hashlib.sha256(str(id(adapter)).encode()).hexdigest()[:8]}",
        )
        try:
            await adapter.create(workspace, key, 2, "cosine")
            await adapter.upsert(
                workspace,
                key,
                [Chunk(id="probe", document_id="probe", ord=0, text="probe", embedding=[1.0, 0.0])],
            )
            hits = await adapter.dense_search(workspace, key, [1.0, 0.0], 1)
            round_trip = bool(hits) and hits[0].chunk.id == "probe"
        except Exception as error:
            return found.model_copy(
                update={"round_trip": False, "detail": f"Couldn't create a test table: {error}"}
            ).model_dump()
        finally:
            # Best effort: the probe's own table only.
            with contextlib.suppress(Exception):
                await adapter.drop(workspace, key)
        return found.model_copy(
            update={
                "ok": round_trip,
                "round_trip": round_trip,
                "detail": "Connected." if round_trip else "A test search did not find its row.",
            }
        ).model_dump()

    # -- attached tables (ADR D3) ---------------------------------------------

    async def _vector_columns(self, table: str) -> tuple[dict[str, int], list[str]]:
        """A table's `vector` columns (name -> width) and its other columns."""
        pool = await self._pool()
        rows = await pool.fetch(
            "SELECT a.attname AS name, format_type(a.atttypid, a.atttypmod) AS type"
            " FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid"
            " JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = $1 AND c.relname = $2 AND a.attnum > 0 AND NOT a.attisdropped"
            " ORDER BY a.attnum",
            self._schema,
            table,
        )
        vectors: dict[str, int] = {}
        others: list[str] = []
        for row in rows:
            match = re.fullmatch(r"vector\((\d+)\)", str(row["type"]))
            if match:
                vectors[str(row["name"])] = int(match.group(1))
            elif str(row["type"]) != "tsvector":
                others.append(str(row["name"]))
        return vectors, others

    async def list_collections(self, workspace_id: str) -> list[str]:
        """Tables in the schema with a vector column that Tamtree did not make."""
        pool = await self._pool()
        rows = await pool.fetch(
            "SELECT DISTINCT c.relname AS name FROM pg_attribute a"
            " JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = $1 AND c.relkind = 'r' AND format_type(a.atttypid, a.atttypmod)"
            " LIKE 'vector(%' AND c.relname NOT LIKE 'tt\\_%' ORDER BY 1",
            self._schema,
        )
        return [str(row["name"]) for row in rows]

    async def describe_collection(self, workspace_id: str, name: str) -> CollectionInfo | None:
        if not _IDENT.match(name):
            return None
        vectors, others = await self._vector_columns(name)
        if not vectors:
            return None
        pool = await self._pool()
        count = int(await pool.fetchval(f"SELECT count(*) FROM {self._qualified(name)}"))
        # One vector column is "the" vector; several must be chosen by name.
        return CollectionInfo(
            dim=next(iter(vectors.values())),
            metric=None,
            count=count,
            fields=others,
            vectors=sorted(vectors) if len(vectors) > 1 else [],
        )

    async def search_attached(
        self,
        workspace_id: str,
        name: str,
        query_vector: list[float],
        k: int,
        mapping: AttachedMapping,
        *,
        filters: dict[str, Any] | None = None,
    ) -> list[ScoredChunk]:
        """Cosine search of an existing table, read through `mapping`. The
        table's id is its primary key when it has a single-column one."""
        if not _IDENT.match(name):
            return []
        vectors, others = await self._vector_columns(name)
        column = mapping.vector or (next(iter(vectors)) if len(vectors) == 1 else "")
        if column not in vectors:
            return []
        wanted = {key: value for key, value in (filters or {}).items() if key in others}
        clauses = " AND ".join(f"{_quote(key)}::text = ${i + 3}" for i, key in enumerate(wanted))
        pool = await self._pool()
        rows = await pool.fetch(
            f"SELECT to_jsonb(t) - {_literal(column)} AS payload, t.ctid::text AS point,"
            f" t.{_quote(column)} <=> $1::vector AS distance FROM {self._qualified(name)} t"
            f" WHERE t.{_quote(column)} IS NOT NULL"
            + (f" AND {clauses}" if clauses else "")
            + f" ORDER BY t.{_quote(column)} <=> $1::vector LIMIT $2",
            _vector(query_vector),
            k,
            *[str(value) for value in wanted.values()],
        )
        key = await self._primary_key(name)
        hits: list[ScoredChunk] = []
        for row in rows:
            raw = row["payload"]
            payload = json.loads(raw) if isinstance(raw, str) else dict(raw)
            own = payload.get(key) if key else None
            point = str(own) if own is not None else str(row["point"])
            chunk = attached_chunk(point, payload, mapping)
            if chunk is not None:
                score = _score("cosine", float(row["distance"]))
                hits.append(ScoredChunk(chunk=chunk, score=score))
        return hits

    async def _primary_key(self, table: str) -> str:
        pool = await self._pool()
        rows = await pool.fetch(
            "SELECT a.attname AS name FROM pg_index i"
            " JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)"
            " WHERE i.indrelid = ($1 || '.' || $2)::regclass AND i.indisprimary",
            _quote(self._schema),
            _quote(table),
        )
        return str(rows[0]["name"]) if len(rows) == 1 else ""


def _literal(value: str) -> str:
    """A validated column name as a SQL string literal (for `jsonb - 'name'`)."""
    if not _IDENT.match(value):
        raise ValueError(f"{value!r} is not a usable PostgreSQL name")
    return f"'{value}'"
