# Milvus

Keeps a knowledge base's passages in **your own Milvus** (2.5 or later) or
Zilliz Cloud. Each knowledge base, and each rebuild of one, is its own
collection; Tamtree never touches the others.

## Connecting

- **URI**: `http://host:19530`, or your Zilliz Cloud endpoint.
- **Database**: `default` unless you use another.
- **Credential** (optional): an API key credential holding the token, which is
  `user:password` for a self-managed Milvus with authentication on.

## What it supports

Dense search with the knowledge base's metric (cosine, dot or Euclidean),
keyword search scored by Milvus's own BM25 (a function over the passage text),
hybrid search fused in Tamtree, surrounding text, reading every passage back,
rebuilds into a new collection, and attaching an existing collection
read-only.
