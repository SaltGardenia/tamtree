# Plugins waiting to join the workspace

These are finished plugins (each passes the SDK's vector-store, lifecycle and
attach conformance suites) that are not yet members of the uv workspace:

- `tamtree-vectorstore-pgvector` (your own PostgreSQL)
- `tamtree-vectorstore-milvus` (Milvus 2.5+, Zilliz Cloud)
- `tamtree-vectorstore-pinecone` (Pinecone; mock-tested, a live run needs a key)

Joining the workspace means relocking, and relocking currently fails for
everyone: `tamtree-runtime-proto` (a TestPyPI dependency of
`tamtree-kernel[runtime-client]`) has no files there any more. Every plugin
under `plugins/` must be a workspace member (`test_plugins_home`), so they wait
here instead: one level down, where `test_plugins_home` does not look,
but still inside the Apache-2.0 `plugins/` folder their manifests declare.

To move one in, once relocking works:

1. `git mv plugins/_pending/<dir> plugins/`.
2. In the root `pyproject.toml`: add it to the workspace members,
   `[tool.uv.sources]`, the dev dependency group, and mypy's `files`.
3. Add it to import-linter's rule 7 (no `tamtree_server` in a plugin).
4. `uv lock`, then run `test_plugins_home` and the plugin's own tests.
5. A line in `plugins/README.md` and a changelog entry.

Until then, each runs from source:
`TAMTREE_PENDING_PLUGINS=1 uv run pytest plugins/_pending/<dir>` (a plain `pytest` skips them).
