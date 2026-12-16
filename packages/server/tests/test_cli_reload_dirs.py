"""`tamtree api --reload` watches the folders named in `TAMTREE_RELOAD_DIRS`
as well as the working directory, so an extension checked out beside the core
reloads too."""

import os

from tamtree_server.cli.serve import RELOAD_DIRS_ENV, _reload_dirs


def test_reload_off_watches_nothing_extra() -> None:
    assert _reload_dirs(False, {RELOAD_DIRS_ENV: "/ext/server"}) is None


def test_reload_without_extra_dirs_keeps_uvicorns_default() -> None:
    assert _reload_dirs(True, {}) is None
    assert _reload_dirs(True, {RELOAD_DIRS_ENV: "  "}) is None


def test_extra_dirs_are_added_to_the_working_directory() -> None:
    value = os.pathsep.join(["/ext/server", "", "/other"])
    assert _reload_dirs(True, {RELOAD_DIRS_ENV: value}) == [os.getcwd(), "/ext/server", "/other"]
