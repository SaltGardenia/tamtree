# pgvector

Keeps a knowledge base's passages in **your own PostgreSQL**, with the
`pgvector` extension. Each knowledge base (and each rebuild of one) gets its own
table in the schema you choose; Tamtree never touches anything else there.

## Connecting

- **Host, port, database**: where the server is.
- **Schema**: where Tamtree's tables go (created if missing, default `tamtree`).
- **TLS**: `require` by default.
- **Credential**: a Basic auth credential with the database user and password.
  The user needs `CREATE` on the schema, and the `vector` extension installed
  (`CREATE EXTENSION vector;`, once, by a user allowed to).

## What it supports

Dense search with the knowledge base's metric (cosine, dot or Euclidean),
keyword search with PostgreSQL full-text ranking, hybrid search fused in
Tamtree, surrounding text, reading every passage back, rebuilds into a new
table, and attaching an existing table read-only.

Tables wider than 2,000 dimensions are searched without an HNSW index (exact
scan), because pgvector's HNSW index stops there.
