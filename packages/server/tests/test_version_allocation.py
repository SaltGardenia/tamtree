"""Version numbers are allocated in one place (`versioning.next_version`),
under a lock on the parent row. A `MAX(version)` elsewhere is a second,
unlocked allocator: two overlapping saves take the same number (a 500 on the
unique key) or build on a stale base and revert each other."""

import re
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1] / "tamtree_server"

# Every other MAX(version) in the server, and why it is not an unlocked allocator.
ALLOWED = {
    "flows/versioning.py": "the one home",
    "apps/core.py": "app versions: allocated inside the caller's lock on the app row",
    "flows/publishing.py": "flow versions: publish locks the flow row first",
    "apps/api.py": "a read (latest version for a list), not an allocation",
    "templates/seed.py": "dev/demo seeding, one process, before anyone can edit",
    "flows/version_cleanup.py": "reads the newest versions to decide what to keep",
    "flows/versions_api.py": "reads a flow's latest version to compare against its draft",
}

_MAX_VERSION = re.compile(r"max\(\s*version\s*\)", re.IGNORECASE)


def test_max_version_appears_only_where_allowed() -> None:
    offenders = []
    for path in sorted(SERVER.rglob("*.py")):
        rel = path.relative_to(SERVER)
        if rel.parts[0] == "migrations" or rel.as_posix() in ALLOWED:
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if _MAX_VERSION.search(line):
                offenders.append(f"{rel}:{lineno}: {line.strip()}")
    assert not offenders, (
        "allocate version numbers with versioning.lock_parent + next_version:\n"
        + "\n".join(offenders)
    )


def test_the_allow_list_is_not_stale() -> None:
    for name in ALLOWED:
        files = list(SERVER.rglob(name))
        assert files, f"{name} no longer exists; drop it from ALLOWED"
        assert any(_MAX_VERSION.search(f.read_text(encoding="utf-8")) for f in files), (
            f"{name} no longer uses MAX(version); drop it from ALLOWED"
        )
