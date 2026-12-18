"""Folder and file size check: big folders and big files only shrink.

Two limits, both from `scripts/folder_size_allow.txt`:

- **Folders.** The folders listed as `folder <path> <n>` may hold at most `n`
  files directly in them. These are the flat folders that grew past where
  anything can be found; new code goes in a subfolder.
- **Files.** A Python source file may have at most 1,500 lines, and a
  TypeScript one 1,000. A file over that today is listed as `file <path> <n>`
  with its size now as its cap: it may shrink, never grow.

Tests, generated code and landed migrations are not counted.

An entry for a file that no longer exists or is now under the limit fails the
check, so the list cannot go stale. After a split, run with `--update` to lower
the caps to today's sizes and drop finished entries; it never raises a cap.

Run from the repository root: `python3 scripts/check_folder_size.py`.
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

ALLOW_FILE = Path("scripts/folder_size_allow.txt")

LIMITS = {".py": 1500, ".ts": 1000, ".tsx": 1000}

# Generated files: their size is the generator's business.
GENERATED = frozenset({"packages/frontend/src/lib/api/studio-api.gen.ts"})


@dataclass
class Entry:
    kind: str
    path: str
    cap: int


def tracked_files() -> list[PurePosixPath]:
    out = subprocess.run(
        ["git", "ls-files", "packages", "plugins"], capture_output=True, text=True, check=True
    ).stdout
    return [PurePosixPath(line) for line in out.splitlines() if line]


def is_counted_source(path: PurePosixPath) -> bool:
    parts = path.parts
    name = path.name
    if path.suffix not in LIMITS or path.as_posix() in GENERATED:
        return False
    if "tests" in parts or "test" in parts or "e2e" in parts:
        return False
    if name.startswith("test_") or name == "conftest.py" or ".test." in name:
        return False
    if name.endswith(".d.ts"):
        return False
    return not any(
        parts[i] == "migrations" and parts[i + 1] == "versions" for i in range(len(parts) - 1)
    )


def line_count(path: PurePosixPath) -> int:
    return len(Path(path).read_text(encoding="utf-8").splitlines())


def read_allow_list() -> list[Entry]:
    entries: list[Entry] = []
    for raw in ALLOW_FILE.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        kind, path, cap = line.split()
        if kind not in {"folder", "file"}:
            raise SystemExit(f"{ALLOW_FILE}: unknown kind {kind!r} in {raw!r}")
        entries.append(Entry(kind, path, int(cap)))
    return entries


def measure(
    files: list[PurePosixPath], entries: list[Entry]
) -> tuple[dict[str, int], dict[str, int]]:
    """Today's file count per listed folder, and line count per oversized or listed file."""
    folders = {e.path: 0 for e in entries if e.kind == "folder"}
    listed_files = {e.path for e in entries if e.kind == "file"}
    sizes: dict[str, int] = {}
    for path in files:
        parent = path.parent.as_posix()
        if parent in folders:
            folders[parent] += 1
        if not is_counted_source(path) or not Path(path).exists():
            continue
        size = line_count(path)
        if size > LIMITS[path.suffix] or path.as_posix() in listed_files:
            sizes[path.as_posix()] = size
    return folders, sizes


def main(argv: list[str]) -> int:
    entries = read_allow_list()
    folders, sizes = measure(tracked_files(), entries)
    listed = {e.path: e for e in entries if e.kind == "file"}

    if "--update" in argv:
        return update(entries, folders, sizes)

    errors: list[str] = []
    for entry in entries:
        if entry.kind == "folder":
            count = folders.get(entry.path, 0)
            if not Path(entry.path).is_dir():
                errors.append(f"{ALLOW_FILE}: folder {entry.path} does not exist, remove it")
            elif count > entry.cap:
                errors.append(
                    f"{entry.path}/ has {count} files, over its cap of {entry.cap}: "
                    "put the new file in a subfolder"
                )
            continue
        size = sizes.get(entry.path)
        limit = LIMITS.get(PurePosixPath(entry.path).suffix, 0)
        if size is None:
            errors.append(f"{ALLOW_FILE}: {entry.path} is gone, remove it")
        elif size <= limit:
            errors.append(f"{ALLOW_FILE}: {entry.path} is now {size} lines, remove its entry")
        elif size > entry.cap:
            errors.append(
                f"{entry.path} is {size} lines, over its cap of {entry.cap}: "
                "move the new code to another module"
            )
    for path, size in sorted(sizes.items()):
        if path not in listed:
            limit = LIMITS[PurePosixPath(path).suffix]
            errors.append(f"{path} is {size} lines, over the {limit}-line limit: split it")

    if errors:
        print("folder and file size check failed:")
        for error in errors:
            print(f"  {error}")
        return 1
    print(
        f"folder and file size check passed ({len(folders)} folders, "
        f"{len(listed)} files at their cap or under)."
    )
    return 0


def update(entries: list[Entry], folders: dict[str, int], sizes: dict[str, int]) -> int:
    """Lower each cap to today's size and drop finished entries. Never raises one."""
    lines = ALLOW_FILE.read_text(encoding="utf-8").splitlines()
    out: list[str] = []
    by_path = {e.path: e for e in entries}
    for raw in lines:
        body = raw.split("#", 1)[0].strip()
        if not body:
            out.append(raw)
            continue
        kind, path, _ = body.split()
        entry = by_path[path]
        if kind == "folder":
            out.append(f"folder {path} {min(entry.cap, folders.get(path, 0))}")
            continue
        size = sizes.get(path)
        if size is None or size <= LIMITS[PurePosixPath(path).suffix]:
            continue
        out.append(f"file {path} {min(entry.cap, size)}")
    ALLOW_FILE.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"{ALLOW_FILE} updated.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
