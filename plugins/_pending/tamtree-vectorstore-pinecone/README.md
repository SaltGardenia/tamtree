# Pinecone

Keeps knowledge bases in **your own Pinecone index**. One connection is one
index; each knowledge base, and each rebuild of one, is a namespace in it.

## Connecting

- **Index**: the name of an existing index. Its dimension must match the
  embedding model your knowledge bases use, and its metric decides how they
  are scored. Create it in the Pinecone console first.
- **Credential**: an API key credential holding the Pinecone API key.

## What it supports

Dense search with the index's metric, metadata filters, surrounding text,
reading every passage back, rebuilds into a new namespace, and attaching an
existing namespace read-only.

Keyword search runs in Tamtree over the namespace's passages (filter-grade),
so hybrid search on Pinecone is reported as meaning-only. An index has one
width: an embedding model of another width needs another index, and so
another connection.
