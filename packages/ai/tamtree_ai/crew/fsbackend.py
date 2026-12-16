"""Filesystem offloading: the deepagents `FilesystemMiddleware` backend
over the Tamtree object store.

The crew's scratch filesystem lives as one JSON doc per run
(`ws/{workspace_id}/runs/{run_id}/crew-fs.json`). The segment runner loads
it before the graph starts, hands this in-memory backend to the middleware,
and persists it back on every superstep (alongside the heartbeat) and at
segment end — so a crash loses at most the single-superstep window.
Files here are agent notes and offloaded tool output, not user
binaries; those ride `put_binary` refs.
"""

import base64
from typing import Any

from deepagents.backends.protocol import (
    BackendProtocol,
    EditResult,
    FileDownloadResponse,
    FileInfo,
    GlobResult,
    GrepResult,
    LsResult,
    ReadResult,
    WriteResult,
)
from deepagents.backends.utils import (
    _get_file_type,
    _glob_search_files,
    create_file_data,
    file_data_to_string,
    grep_matches_from_files,
    perform_string_replacement,
    slice_read_response,
    update_file_data,
)

__all__ = ["ObjectStoreBackend", "crew_fs_key", "crew_member_fs_key"]


def crew_fs_key(workspace_id: str, run_id: str) -> str:
    """Deterministic per-run scratch-filesystem doc key."""
    return f"ws/{workspace_id}/runs/{run_id}/crew-fs.json"


def crew_member_fs_key(workspace_id: str, run_id: str, lead_turn: int, call_id: str) -> str:
    """Crew economy: one delegation's own scratch filesystem doc, so
    members running at once never overwrite each other's (or the lead's)
    files. Restated as `tamtree_engine.stores.crew_member_fs_key`."""
    return f"ws/{workspace_id}/runs/{run_id}/crew-fs/{lead_turn}-{call_id}.json"


class ObjectStoreBackend(BackendProtocol):
    """In-memory file dict (path -> FileData) with dirty tracking; the
    segment runner owns load/persist against the object store. Sync methods
    only — the protocol's async defaults delegate via `asyncio.to_thread`."""

    def __init__(self, files: dict[str, Any] | None = None) -> None:
        self.files: dict[str, Any] = dict(files or {})
        self.dirty = False

    def ls(self, path: str) -> LsResult:
        prefix = path if path.endswith("/") else path + "/"
        infos: list[FileInfo] = []
        subdirs: set[str] = set()
        for key, data in self.files.items():
            if not key.startswith(prefix):
                continue
            relative = key[len(prefix) :]
            if "/" in relative:
                subdirs.add(prefix + relative.split("/")[0] + "/")
                continue
            infos.append(
                FileInfo(
                    path=key,
                    is_dir=False,
                    size=len(file_data_to_string(data)),
                    modified_at=data.get("modified_at", ""),
                )
            )
        infos.extend(FileInfo(path=sub, is_dir=True, size=0, modified_at="") for sub in subdirs)
        infos.sort(key=lambda info: info.get("path", ""))
        return LsResult(entries=infos)

    def read(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        data = self.files.get(file_path)
        if data is None:
            return ReadResult(error=f"File '{file_path}' not found")
        if _get_file_type(file_path) != "text":
            return ReadResult(file_data=data)
        sliced = slice_read_response(data, offset, limit)
        if isinstance(sliced, ReadResult):
            return sliced
        return ReadResult(file_data=update_file_data(data, sliced))

    def write(self, file_path: str, content: str) -> WriteResult:
        if file_path in self.files:
            return WriteResult(
                error=(
                    f"Cannot write to {file_path} because it already exists. "
                    "Read and then make an edit, or write to a new path."
                )
            )
        self.files[file_path] = create_file_data(content)
        self.dirty = True
        return WriteResult(path=file_path)

    def edit(
        self,
        file_path: str,
        old_string: str,
        new_string: str,
        replace_all: bool = False,
    ) -> EditResult:
        data = self.files.get(file_path)
        if data is None:
            return EditResult(error=f"Error: File '{file_path}' not found")
        result = perform_string_replacement(
            file_data_to_string(data), old_string, new_string, replace_all
        )
        if isinstance(result, str):
            return EditResult(error=result)
        new_content, occurrences = result
        self.files[file_path] = update_file_data(data, new_content)
        self.dirty = True
        return EditResult(path=file_path, occurrences=int(occurrences))

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        """Raw file bytes (crew economy). deepagents' summarisation reads
        the thread's `/conversation_history/` file this way before appending a
        section; without it every summary after the first could not append,
        and the messages it dropped were kept nowhere."""
        responses = []
        for path in paths:
            data = self.files.get(path)
            if data is None:
                responses.append(FileDownloadResponse(path=path, error="file_not_found"))
                continue
            text = file_data_to_string(data)
            content = base64.b64decode(text) if data.get("encoding") == "base64" else text.encode()
            responses.append(FileDownloadResponse(path=path, content=content))
        return responses

    def grep(self, pattern: str, path: str | None = None, glob: str | None = None) -> GrepResult:
        return grep_matches_from_files(self.files, pattern, path, glob)

    def glob(self, pattern: str, path: str | None = None) -> GlobResult:
        result = _glob_search_files(self.files, pattern, path)
        if result == "No files found":
            return GlobResult(matches=[])
        infos = [
            FileInfo(
                path=match,
                is_dir=False,
                size=len(file_data_to_string(self.files[match])) if match in self.files else 0,
                modified_at=self.files.get(match, {}).get("modified_at", ""),
            )
            for match in result.split("\n")
        ]
        return GlobResult(matches=infos)
