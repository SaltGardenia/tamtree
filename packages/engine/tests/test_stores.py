"""P2.6: `FileObjectStore` (the §18.1 `file://` dev backend) and the draft
test-run definition path — `load_execution_plan` on a `flow_version = 0` run
reads the snapshot from the object store, never the flow provider."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar

import pytest
from tamtree_engine import (
    BinaryGcInput,
    EngineSettings,
    FileObjectStore,
    InMemoryObjectStore,
    ObjectStoreTenantError,
    PartitionMaintenanceInput,
    RuntimeContext,
    SearchReconcileInput,
    WorkspaceObjectStore,
    draft_definition_key,
    gc_orphan_binaries,
    gc_orphan_objects,
    nested_trigger_input_key,
    step_output_key,
)
from tamtree_engine.activities.pipeline import IDEMPOTENCY_SWEEP_BATCH, PipelineActivities
from tamtree_engine.models import RunInput
from tamtree_engine.stores import FinishedRunIds, LiveAssetKeys, run_scratch_key
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk import Item, NodeManifest
from tamtree_plugin_sdk.groups import GROUP_NODES
from tamtree_plugin_sdk.manifest import PortSpec
from temporalio.exceptions import ApplicationError

# -- FileObjectStore -----------------------------------------------------------


@pytest.fixture
def store(tmp_path: Path) -> FileObjectStore:
    return FileObjectStore(tmp_path / "objects")


async def test_iter_keys_takes_a_string_prefix_not_only_a_directory(
    store: FileObjectStore,
) -> None:
    # An exact key is a prefix of itself, as on S3. The file store keeps it as
    # `<key>.bin`, so listing only a directory named by the prefix found
    # nothing, and a kept upload original read as gone (journey review).
    await store.put_bytes("kb/w1/k1/doc-1", b"a")
    await store.put_bytes("kb/w1/k1/doc-10", b"b")
    await store.put_bytes("kb/w1/k1/other", b"c")
    exact = sorted([key async for key, _ in store.iter_keys("kb/w1/k1/doc-1")])
    assert exact == ["kb/w1/k1/doc-1", "kb/w1/k1/doc-10"]
    assert [key async for key, _ in store.iter_keys("kb/w1/k1/nothing")] == []
    # A directory prefix lists what is under it, as before.
    whole = sorted([key async for key, _ in store.iter_keys("kb/w1/")])
    assert whole == ["kb/w1/k1/doc-1", "kb/w1/k1/doc-10", "kb/w1/k1/other"]


async def test_json_roundtrip(store: FileObjectStore) -> None:
    key = "ws/w1/runs/r1/steps/n1/output.json"
    assert await store.get_json(key) is None
    await store.put_json(key, {"main": [{"json": {"a": 1}}]})
    assert await store.get_json(key) == {"main": [{"json": {"a": 1}}]}
    await store.put_json(key, {"main": []})  # overwrite (idempotent retries)
    assert await store.get_json(key) == {"main": []}


async def test_bytes_roundtrip(store: FileObjectStore) -> None:
    key = "ws/w1/binary/b1"
    assert await store.get_bytes(key) is None
    await store.put_bytes(key, b"\x00\x01payload")
    assert await store.get_bytes(key) == b"\x00\x01payload"


async def _collect(stream: Any) -> bytes:
    return b"".join([chunk async for chunk in stream])


async def test_file_stream_bytes_reassembles_and_chunks(store: FileObjectStore) -> None:
    # R4: a multi-megabyte object streams back in >1 chunk, byte-for-byte.
    key = "ws/w1/binary/big"
    payload = b"z" * (3 * 1024 * 1024 + 7)
    await store.put_bytes(key, payload)
    chunks = [chunk async for chunk in store.stream_bytes(key)]
    assert b"".join(chunks) == payload
    assert len(chunks) > 1  # actually chunked, not one whole-object read
    # A missing object yields an empty stream (the streaming analogue of None).
    assert await _collect(store.stream_bytes("ws/w1/binary/gone")) == b""


async def test_json_and_bytes_channels_do_not_collide(store: FileObjectStore) -> None:
    await store.put_json("ws/w1/doc", {"kind": "json"})
    await store.put_bytes("ws/w1/doc", b"raw")
    assert await store.get_json("ws/w1/doc") == {"kind": "json"}
    assert await store.get_bytes("ws/w1/doc") == b"raw"


@pytest.mark.parametrize("key", ["../escape", "ws//gap", "", "/abs", "ws/./x", "a/../b"])
async def test_traversal_keys_rejected(store: FileObjectStore, key: str) -> None:
    with pytest.raises(ValueError):
        await store.put_json(key, {})


async def test_namespaced_step_ids_are_legal_keys(tmp_path: Path) -> None:
    """A `:` in a key segment must survive the real backend + the tenant fence.

    Step ids are namespaced with a colon — `{node}:{k}` for a loop pass (D-L5)
    and `delegate:{turn}:{member}` for a crew hand-off — and those ids are what
    `step_output_key`/`nested_trigger_input_key` interpolate. The charset used
    to omit `:`, which made every Loop node unrunnable on a real backend while
    `InMemoryObjectStore` (validates nothing) kept the loop suite green."""
    store = WorkspaceObjectStore(FileObjectStore(tmp_path / "objects"), "w1")
    keys = [
        step_output_key("w1", "r1", "loop_1:0"),  # the loop node's pass output
        step_output_key("w1", "r1", "loop_1:0.agent_1"),  # a step inside the pass
        step_output_key("w1", "r1", "delegate:3:researcher"),  # a crew hand-off
        nested_trigger_input_key("w1", "r1", "loop_1:0."),  # the pass's trigger doc
    ]
    for key in keys:
        await store.put_json(key, {"main": [{"json": {"k": key}}]})
        assert await store.get_json(key) == {"main": [{"json": {"k": key}}]}
    # Widening the charset must not open the traversal fence.
    for bad in ("ws/w1/../w2/x", "ws/w1/./x", "ws/w2/x"):
        with pytest.raises(ValueError):
            await store.put_json(bad, {})


async def test_files_stay_under_root(tmp_path: Path) -> None:
    root = tmp_path / "objects"
    store = FileObjectStore(root)
    await store.put_json("ws/w1/runs/r1/definition.json", {"nodes": []})
    files = list(root.rglob("*.json"))
    assert len(files) == 1
    assert files[0].is_relative_to(root)


# -- WorkspaceObjectStore (Phase 0 tenant wrapper) -----------------------------


def _ws_store(workspace_id: str = "w1") -> tuple[WorkspaceObjectStore, InMemoryObjectStore]:
    inner = InMemoryObjectStore()
    return WorkspaceObjectStore(inner, workspace_id), inner


async def test_ws_store_roundtrips_own_keys() -> None:
    ws, inner = _ws_store()
    await ws.put_bytes("ws/w1/binary/b1", b"payload")
    assert await ws.get_bytes("ws/w1/binary/b1") == b"payload"
    # It is a pass-through wrapper: the backend holds the same (unrewritten) key.
    assert inner._bytes["ws/w1/binary/b1"] == b"payload"
    await ws.put_json("ws/w1/assets/a1/content", {"k": 1})
    assert await ws.get_json("ws/w1/assets/a1/content") == {"k": 1}


@pytest.mark.parametrize(
    "key",
    [
        "ws/w2/binary/b1",  # forged foreign tenant (the 01-current-state §6 read)
        "ws/../w1/binary/b1",  # traversal to escape the ws segment
        "../ws/w1/binary/b1",  # relative escape above the root
        "/ws/w1/binary/b1",  # absolute escape (empty first segment)
        "binary/b1",  # missing ws/{ws} prefix entirely
        "ws/w1",  # workspace root, no object under it
        "ws/w11/binary/b1",  # prefix look-alike, not this workspace
        "wsx/w1/binary/b1",  # not the ws namespace
        "ws/w1/../w2/binary/b1",  # traversal back out of the workspace
    ],
)
async def test_ws_store_rejects_escape_and_forgery(key: str) -> None:
    ws, inner = _ws_store()
    for op in (
        lambda: ws.put_bytes(key, b"x"),
        lambda: ws.get_bytes(key),
        lambda: ws.put_json(key, {}),
        lambda: ws.get_json(key),
        lambda: ws.delete_prefix(key),
    ):
        with pytest.raises(ObjectStoreTenantError):
            await op()
    # Nothing reached the backend on a rejected write.
    assert inner._bytes == {} and inner._json == {}


async def test_ws_store_stream_passes_through_and_guards() -> None:
    # R4: streaming goes through the tenant fence exactly like get_bytes.
    ws, inner = _ws_store()
    await inner.put_bytes("ws/w1/assets/a1/content", b"streamed")
    assert await _collect(ws.stream_bytes("ws/w1/assets/a1/content")) == b"streamed"


async def test_ws_store_stream_rejects_foreign_key_before_backend() -> None:
    # A forged foreign-tenant key raises before the backend is touched — the
    # streaming path must not be a hole around the guard.
    inner = InMemoryObjectStore()
    await inner.put_bytes("ws/w2/assets/secret/content", b"tenant-2 bytes")
    w1 = WorkspaceObjectStore(inner, "w1")
    with pytest.raises(ObjectStoreTenantError):
        await _collect(w1.stream_bytes("ws/w2/assets/secret/content"))


async def test_ws_store_stream_falls_back_for_legacy_backend() -> None:
    # A composed backend without `stream_bytes` still works (additive contract):
    # WorkspaceObjectStore falls back to one whole-object chunk.
    class _LegacyStore:
        """An ObjectStore-shaped backend that predates `stream_bytes`."""

        def __init__(self) -> None:
            self._data: dict[str, bytes] = {}

        async def put_json(self, key: str, value: Any) -> None: ...
        async def get_json(self, key: str) -> Any | None: ...
        async def put_bytes(self, key: str, data: bytes) -> None:
            self._data[key] = data

        async def get_bytes(self, key: str) -> bytes | None:
            return self._data.get(key)

        async def delete_prefix(self, prefix: str) -> None: ...

    inner = _LegacyStore()
    await inner.put_bytes("ws/w1/assets/a1/content", b"legacy")
    ws = WorkspaceObjectStore(inner, "w1")  # type: ignore[arg-type]  # no stream_bytes on purpose
    assert await _collect(ws.stream_bytes("ws/w1/assets/a1/content")) == b"legacy"


async def test_ws_store_forged_key_cannot_read_another_tenant() -> None:
    # A binary genuinely written for w2 is unreadable through a w1-bound handle,
    # even though both share one backend (the cross-tenant read is closed).
    inner = InMemoryObjectStore()
    await inner.put_bytes("ws/w2/binary/secret", b"tenant-2 bytes")
    w1 = WorkspaceObjectStore(inner, "w1")
    with pytest.raises(ObjectStoreTenantError):
        await w1.get_bytes("ws/w2/binary/secret")


@pytest.mark.parametrize("workspace_id", ["../evil", "w1:w2", "", "a/b", "."])
def test_ws_store_rejects_bad_workspace_id(workspace_id: str) -> None:
    # The tenant root keeps the pre-`:` charset even though key segments below
    # it now accept a colon: nothing namespaces a workspace id that way.
    with pytest.raises(ObjectStoreTenantError):
        WorkspaceObjectStore(InMemoryObjectStore(), workspace_id)


# -- T9.2 orphan-binary GC -----------------------------------------------------


async def test_gc_targets_aged_binary_leaves_only() -> None:
    store = InMemoryObjectStore()
    now = datetime.now(UTC)
    # Two workspaces' scratch: one aged, one fresh.
    await store.put_bytes("ws/w1/binary/old", b"o")
    await store.put_bytes("ws/w2/binary/old", b"o2")
    await store.put_bytes("ws/w1/binary/fresh", b"f")
    # Non-binary keys must never be touched even when aged.
    await store.put_bytes("ws/w1/assets/a1/content", b"asset")
    await store.put_json("ws/w1/runs/r1/out", {"a": 1})
    for key in (
        "ws/w1/binary/old",
        "ws/w2/binary/old",
        "ws/w1/assets/a1/content",
        "ws/w1/runs/r1/out",
    ):
        store.set_mtime(key, now - timedelta(days=40))

    deleted = await gc_orphan_binaries(store, now=now, ttl=timedelta(days=30))

    assert deleted == 2
    assert await store.get_bytes("ws/w1/binary/old") is None
    assert await store.get_bytes("ws/w2/binary/old") is None
    assert await store.get_bytes("ws/w1/binary/fresh") == b"f"  # within TTL
    assert await store.get_bytes("ws/w1/assets/a1/content") == b"asset"
    assert await store.get_json("ws/w1/runs/r1/out") == {"a": 1}


async def test_gc_max_deletes_bounds_one_sweep() -> None:
    store = InMemoryObjectStore()
    now = datetime.now(UTC)
    for i in range(5):
        await store.put_bytes(f"ws/w1/binary/b{i}", b"x")
        store.set_mtime(f"ws/w1/binary/b{i}", now - timedelta(days=40))
    deleted = await gc_orphan_binaries(store, now=now, ttl=timedelta(days=30), max_deletes=2)
    assert deleted == 2
    remaining = [k async for k, _ in store.iter_keys("ws/w1/binary/")]
    assert len(remaining) == 3


def _live(rows: dict[str, set[str]], calls: list[str] | None = None) -> LiveAssetKeys:
    """A `live_asset_keys` stand-in: `rows` maps a workspace to the asset
    prefixes that still have a row there."""

    async def lookup(workspace_id: str, storage_keys: Sequence[str]) -> set[str]:
        if calls is not None:
            calls.append(workspace_id)
        return set(storage_keys) & rows.get(workspace_id, set())

    return lookup


async def test_gc_drops_asset_prefixes_with_no_row_past_the_grace() -> None:
    store = InMemoryObjectStore()
    now = datetime.now(UTC)
    old = now - timedelta(days=2)
    # a-orphan: no row, two days old → dropped (both objects under it).
    await store.put_bytes("ws/w1/assets/a-orphan/content", b"x")
    await store.put_json("ws/w1/assets/a-orphan/meta", {"k": 1})
    # a-kept: has a row → kept however old.
    await store.put_bytes("ws/w1/assets/a-kept/content", b"k")
    # a-young: no row, but written an hour ago (a commit may be in flight).
    await store.put_bytes("ws/w1/assets/a-young/content", b"y")
    # The same id in another workspace has a row only there: still an orphan in w2.
    await store.put_bytes("ws/w2/assets/a-kept/content", b"w2")
    for key in (
        "ws/w1/assets/a-orphan/content",
        "ws/w1/assets/a-orphan/meta",
        "ws/w1/assets/a-kept/content",
        "ws/w2/assets/a-kept/content",
    ):
        store.set_mtime(key, old)
    store.set_mtime("ws/w1/assets/a-young/content", now - timedelta(hours=1))

    counts = await gc_orphan_objects(
        store,
        now=now,
        ttl=timedelta(days=30),
        live_asset_keys=_live({"w1": {"ws/w1/assets/a-kept"}}),
    )

    assert counts.assets == 2
    assert counts.binaries == 0
    assert await store.get_bytes("ws/w1/assets/a-orphan/content") is None
    assert await store.get_json("ws/w1/assets/a-orphan/meta") is None
    assert await store.get_bytes("ws/w2/assets/a-kept/content") is None
    assert await store.get_bytes("ws/w1/assets/a-kept/content") == b"k"
    assert await store.get_bytes("ws/w1/assets/a-young/content") == b"y"


async def test_gc_asset_prefix_is_judged_by_its_newest_object() -> None:
    store = InMemoryObjectStore()
    now = datetime.now(UTC)
    await store.put_bytes("ws/w1/assets/a1/content", b"x")
    await store.put_bytes("ws/w1/assets/a1/thumb", b"t")
    store.set_mtime("ws/w1/assets/a1/content", now - timedelta(days=2))
    store.set_mtime("ws/w1/assets/a1/thumb", now - timedelta(minutes=5))

    counts = await gc_orphan_objects(
        store, now=now, ttl=timedelta(days=30), live_asset_keys=_live({})
    )

    assert counts.assets == 0
    assert await store.get_bytes("ws/w1/assets/a1/content") == b"x"


async def test_gc_one_listing_does_both_and_caps_each_kind() -> None:
    store = InMemoryObjectStore()
    now = datetime.now(UTC)
    old = now - timedelta(days=40)
    for i in range(3):
        await store.put_bytes(f"ws/w1/binary/b{i}", b"x")
        await store.put_bytes(f"ws/w1/assets/a{i}/content", b"x")
        store.set_mtime(f"ws/w1/binary/b{i}", old)
        store.set_mtime(f"ws/w1/assets/a{i}/content", old)
    calls: list[str] = []

    counts = await gc_orphan_objects(
        store,
        now=now,
        ttl=timedelta(days=30),
        max_deletes=2,
        live_asset_keys=_live({}, calls),
    )

    # Hitting the scratch cap does not end the listing early: assets are still
    # collected and swept, under their own cap.
    assert counts.binaries == 2
    assert counts.assets == 2
    assert calls == ["w1"]  # one lookup per workspace batch


async def test_gc_never_touches_assets_without_a_lookup() -> None:
    store = InMemoryObjectStore()
    now = datetime.now(UTC)
    await store.put_bytes("ws/w1/assets/a1/content", b"x")
    store.set_mtime("ws/w1/assets/a1/content", now - timedelta(days=400))

    counts = await gc_orphan_objects(store, now=now, ttl=timedelta(days=30))

    assert counts.assets == 0
    assert await store.get_bytes("ws/w1/assets/a1/content") == b"x"


def _finished(runs: dict[str, set[str]], calls: list[str] | None = None) -> FinishedRunIds:
    """A `finished_run_ids` stand-in: `runs` maps a workspace to the run ids
    that finished long enough ago (or have no row)."""

    async def lookup(workspace_id: str, run_ids: Sequence[str], before: datetime) -> set[str]:
        if calls is not None:
            calls.append(workspace_id)
        return set(run_ids) & runs.get(workspace_id, set())

    return lookup


async def test_gc_sweeps_run_scratch_only_once_its_run_has_finished() -> None:
    """AD2.3: run-scoped scratch goes once its run is long finished. A run
    still parked keeps its scratch however old it is — the bug D5 (a) fixes."""
    store = InMemoryObjectStore()
    now = datetime.now(UTC)
    old = now - timedelta(days=90)
    done = run_scratch_key("w1", "run-done", "b1")
    parked = run_scratch_key("w1", "run-parked", "b2")
    young = run_scratch_key("w1", "run-done", "b3")
    output = "ws/w1/runs/run-done/steps/n1/output.json"
    for key in (done, parked, young):
        await store.put_bytes(key, b"x")
    await store.put_json(output, {"main": []})
    for key in (done, parked, output):
        store.set_mtime(key, old)
    calls: list[str] = []

    counts = await gc_orphan_objects(
        store,
        now=now,
        ttl=timedelta(days=30),
        finished_run_ids=_finished({"w1": {"run-done"}}, calls),
    )

    assert counts.run_binaries == 1
    assert await store.get_bytes(done) is None
    assert await store.get_bytes(parked) == b"x"  # parked 90 days: kept
    assert await store.get_bytes(young) == b"x"  # finished run, object inside the TTL
    assert await store.get_json(output) == {"main": []}  # only `binary/` leaves
    assert calls == ["w1"]


async def test_gc_never_touches_run_scratch_without_a_lookup() -> None:
    store = InMemoryObjectStore()
    now = datetime.now(UTC)
    key = run_scratch_key("w1", "r1", "b1")
    await store.put_bytes(key, b"x")
    store.set_mtime(key, now - timedelta(days=400))

    counts = await gc_orphan_objects(store, now=now, ttl=timedelta(days=30))

    assert counts.run_binaries == 0
    assert await store.get_bytes(key) == b"x"


async def test_run_scratch_key_passes_the_tenant_fence() -> None:
    """AD2.2: the run-scoped layout is readable through `WorkspaceObjectStore`
    like the global one, and still fenced to its own workspace."""
    ws, inner = _ws_store("w1")
    key = run_scratch_key("w1", "r1", "b1")
    await ws.put_bytes(key, b"x")
    assert await ws.get_bytes(key) == b"x"
    await inner.put_bytes(run_scratch_key("w2", "r1", "b1"), b"y")
    with pytest.raises(ObjectStoreTenantError):
        await ws.get_bytes(run_scratch_key("w2", "r1", "b1"))


async def test_ws_store_iter_keys_and_delete_are_tenant_guarded() -> None:
    ws, inner = _ws_store("w1")
    await inner.put_bytes("ws/w1/binary/mine", b"x")
    await inner.put_bytes("ws/w2/binary/theirs", b"y")
    # iter_keys only ever lists this workspace's own prefix.
    keys = {k async for k, _ in ws.iter_keys("ws/w1/binary/")}
    assert keys == {"ws/w1/binary/mine"}
    with pytest.raises(ObjectStoreTenantError):
        [k async for k, _ in ws.iter_keys("ws/w2/binary/")]
    with pytest.raises(ObjectStoreTenantError):
        await ws.delete("ws/w2/binary/theirs")
    await ws.delete("ws/w1/binary/mine")
    assert await inner.get_bytes("ws/w1/binary/mine") is None
    assert await inner.get_bytes("ws/w2/binary/theirs") == b"y"


async def test_ws_store_iter_keys_falls_back_empty_for_legacy_backend() -> None:
    class _Legacy:  # no iter_keys / delete
        async def get_bytes(self, key: str) -> bytes | None:
            return None

    ws = WorkspaceObjectStore(_Legacy(), "w1")  # type: ignore[arg-type]
    assert [k async for k, _ in ws.iter_keys("ws/w1/binary/")] == []
    await ws.delete("ws/w1/binary/x")  # no-op, does not raise


# -- T9.4 presign_get ---------------------------------------------------------


async def test_local_stores_do_not_presign() -> None:
    # file:// and in-memory have no shareable URL: presign returns None so the
    # caller keeps proxy-streaming.
    inmem = InMemoryObjectStore()
    assert (
        await inmem.presign_get("ws/w1/assets/a1/content", expires_s=300, download_name="x") is None
    )
    fstore = FileObjectStore("/tmp/does-not-matter")
    assert (
        await fstore.presign_get("ws/w1/assets/a1/content", expires_s=300, download_name="x")
        is None
    )


async def test_ws_store_presign_passes_through_and_guards() -> None:
    # WorkspaceObjectStore fences the key to its own tenant, then delegates to a
    # presign-capable backend.
    class _Presigning:
        async def presign_get(self, key: str, *, expires_s: int, download_name: str) -> str | None:
            return f"https://signed/{key}?exp={expires_s}&n={download_name}"

    ws = WorkspaceObjectStore(_Presigning(), "w1")  # type: ignore[arg-type]
    url = await ws.presign_get("ws/w1/assets/a1/content", expires_s=120, download_name="logo")
    assert url == "https://signed/ws/w1/assets/a1/content?exp=120&n=logo"
    with pytest.raises(ObjectStoreTenantError):
        await ws.presign_get("ws/w2/assets/a1/content", expires_s=120, download_name="logo")


async def test_ws_store_presign_none_for_legacy_backend() -> None:
    class _Legacy:  # no presign_get
        async def get_bytes(self, key: str) -> bytes | None:
            return None

    ws = WorkspaceObjectStore(_Legacy(), "w1")  # type: ignore[arg-type]
    assert await ws.presign_get("ws/w1/assets/a1/content", expires_s=300, download_name="x") is None


async def test_sweep_orphan_binaries_activity() -> None:
    store = InMemoryObjectStore()
    now = datetime.now(UTC)
    await store.put_bytes("ws/w1/binary/old", b"o")
    store.set_mtime("ws/w1/binary/old", now - timedelta(days=40))
    await store.put_bytes("ws/w1/binary/fresh", b"f")
    result = await _activities(store).sweep_orphan_binaries(BinaryGcInput(ttl_days=30.0))
    assert result.deleted == 1
    assert result.assets_deleted == 0  # no DB handle on this worker: assets untouched
    assert await store.get_bytes("ws/w1/binary/old") is None
    assert await store.get_bytes("ws/w1/binary/fresh") == b"f"


# -- OB2-T6 §10.4 partition maintenance ----------------------------------------


class _Maintainer:
    """Stand-in for the server's `PgPartitionMaintainer`."""

    def __init__(self) -> None:
        self.calls: list[int] = []

    async def ensure_partitions(self, *, now: datetime, months_ahead: int) -> int:
        self.calls.append(months_ahead)
        return 5

    async def reconcile_usage_month_totals(self) -> int:
        return 2

    async def reconcile_flow_run_days(self, *, days: int) -> int:
        self.calls.append(-days)
        return 4

    async def sweep_idempotency_keys(self, *, max_rows: int) -> int:
        self.calls.append(max_rows)
        return 7


async def test_ensure_partitions_activity_passes_the_lookahead_through() -> None:
    maintainer = _Maintainer()
    activities = PipelineActivities(
        RuntimeContext(registry=PluginRegistry(), settings=EngineSettings(), partitions=maintainer)
    )
    result = await activities.ensure_partitions(PartitionMaintenanceInput(months_ahead=3))
    assert result.created == 5
    assert result.month_totals_corrected == 2
    assert result.flow_run_days_corrected == 4
    assert result.idempotency_keys_deleted == 7
    # lookahead, the rollup's 2 days, then the idempotency sweep's batch
    assert maintainer.calls == [3, -2, IDEMPOTENCY_SWEEP_BATCH]


async def test_ensure_partitions_activity_is_a_no_op_without_the_seam() -> None:
    # The CLI local runner and the kernel smoke boot without a database; the
    # scheduled tick reports zero rather than failing the schedule.
    activities = PipelineActivities(
        RuntimeContext(registry=PluginRegistry(), settings=EngineSettings())
    )
    assert (await activities.ensure_partitions(PartitionMaintenanceInput())).created == 0


# -- search-box S1 search index reconcile ---------------------------------------


class _SearchIndex:
    """Stand-in for the server's `PgSearchIndexMaintainer`."""

    def __init__(self, counts: tuple[int, int, int]) -> None:
        self.counts = counts
        self.calls = 0

    async def reconcile_all(self) -> tuple[int, int, int]:
        self.calls += 1
        return self.counts


async def test_reconcile_search_index_activity_reports_the_repairs() -> None:
    index = _SearchIndex((3, 2, 1))
    activities = PipelineActivities(
        RuntimeContext(registry=PluginRegistry(), settings=EngineSettings(), search_index=index)
    )
    result = await activities.reconcile_search_index(SearchReconcileInput())
    assert (result.workspaces, result.inserted, result.deleted) == (3, 2, 1)
    assert index.calls == 1


async def test_reconcile_search_index_activity_is_a_no_op_without_the_seam() -> None:
    activities = PipelineActivities(
        RuntimeContext(registry=PluginRegistry(), settings=EngineSettings())
    )
    result = await activities.reconcile_search_index(SearchReconcileInput())
    assert (result.workspaces, result.inserted, result.deleted) == (0, 0, 0)


# -- draft-run definition loading (§6.2 flow_version = 0) -----------------------


class _Trigger:
    name: ClassVar[str] = "test.trigger"
    manifest: ClassVar[NodeManifest] = NodeManifest(
        name="test.trigger",
        display_name="Trigger",
        description="",
        category="test",
        kind="trigger",
        inputs=[],
        outputs=[PortSpec(name="main")],
        params=[],
    )

    async def execute(self, ctx: Any) -> dict[str, list[Item]]:
        return {"main": [Item()]}


DRAFT_DEFINITION = {
    "api_version": "tamtree.dev/v1",
    "flow_type": "pipeline",
    "nodes": [{"id": "start", "type": "test.trigger", "position": [0.0, 0.0]}],
    "connections": [],
    "nodes_in_order": ["start"],
}


def _activities(object_store: InMemoryObjectStore) -> PipelineActivities:
    registry = PluginRegistry()
    registry.register(GROUP_NODES, _Trigger.name, _Trigger(), plugin="test-plugin")
    return PipelineActivities(
        RuntimeContext(registry=registry, settings=EngineSettings(), object_store=object_store)
    )


def _draft_run() -> RunInput:
    return RunInput(run_id="r-draft", flow_id="f1", flow_version=0, workspace_id="w1")


async def test_draft_run_loads_snapshot_from_object_store() -> None:
    store = InMemoryObjectStore()
    await store.put_json(draft_definition_key("w1", "r-draft"), DRAFT_DEFINITION)
    plan = await _activities(store).load_execution_plan(_draft_run())
    assert [node.id for node in plan.nodes] == ["start"]


async def test_draft_run_without_snapshot_is_non_retryable() -> None:
    with pytest.raises(ApplicationError) as excinfo:
        await _activities(InMemoryObjectStore()).load_execution_plan(_draft_run())
    assert excinfo.value.non_retryable


def test_draft_definition_key_is_deterministic() -> None:
    assert draft_definition_key("w1", "r1") == "ws/w1/runs/r1/definition.json"
