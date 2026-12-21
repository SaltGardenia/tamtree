"""`<ENV_VAR>_FILE` indirection, the half of Compose `secrets:` that reads.

The behaviour these lock down is the reason the production overlay can keep a
root key out of `docker inspect`.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _pytest.monkeypatch import MonkeyPatch
from tamtree_server.platform.settings import Settings


def test_reads_a_secret_from_the_file_named_by_the_file_variable(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    secret = tmp_path / "root_key"
    secret.write_text("s3cret-root-key")
    monkeypatch.delenv("TAMTREE_ROOT_KEY", raising=False)
    monkeypatch.setenv("TAMTREE_ROOT_KEY_FILE", str(secret))

    assert Settings().root_key == "s3cret-root-key"


def test_strips_only_the_trailing_newline_an_editor_added(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    secret = tmp_path / "jwt"
    secret.write_text("has spaces inside\n")
    monkeypatch.setenv("TAMTREE_JWT_SECRET_FILE", str(secret))

    # Interior whitespace survives; the newline does not.
    assert Settings().jwt_secret == "has spaces inside"


def test_file_wins_over_a_directly_set_variable(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    secret = tmp_path / "root_key"
    secret.write_text("from-the-file")
    monkeypatch.setenv("TAMTREE_ROOT_KEY", "from-the-environment")
    monkeypatch.setenv("TAMTREE_ROOT_KEY_FILE", str(secret))

    assert Settings().root_key == "from-the-file"


def test_an_unreadable_file_fails_the_boot_rather_than_yielding_an_empty_secret(
    monkeypatch: MonkeyPatch,
) -> None:
    monkeypatch.setenv("TAMTREE_ROOT_KEY_FILE", "/nonexistent/root_key")

    with pytest.raises(RuntimeError, match="could not be read"):
        Settings()


def test_works_for_every_alias_of_a_multi_alias_field(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    # database_url accepts TAMTREE_DATABASE_URL or DATABASE_URL; the indirection
    # has to follow whichever name the operator uses.
    secret = tmp_path / "db"
    secret.write_text("postgresql+asyncpg://u:p@h:5432/d")
    monkeypatch.setenv("DATABASE_URL_FILE", str(secret))

    assert Settings().database_url == "postgresql+asyncpg://u:p@h:5432/d"


def test_the_runtime_db_urls_that_carry_passwords_are_covered(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    # These three each embed a role password, which is why the overlay
    # moves them to secrets: files.
    for var, attr in (
        ("TAMTREE_DATABASE_URL_RUNTIME", "database_url_runtime"),
        ("TAMTREE_ENGINE_DATABASE_URL", "engine_database_url"),
        ("TAMTREE_THREADS_DATABASE_URL", "threads_database_url"),
    ):
        secret = tmp_path / attr
        secret.write_text(f"postgresql+asyncpg://{attr}:pw@pg:5432/tamtree")
        monkeypatch.setenv(f"{var}_FILE", str(secret))

    settings = Settings()
    assert settings.database_url_runtime.startswith("postgresql+asyncpg://database_url_runtime:")
    assert settings.engine_database_url.startswith("postgresql+asyncpg://engine_database_url:")
    assert settings.threads_database_url.startswith("postgresql+asyncpg://threads_database_url:")


def test_absent_file_variable_leaves_normal_env_loading_alone(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.delenv("TAMTREE_ROOT_KEY_FILE", raising=False)
    monkeypatch.setenv("TAMTREE_ROOT_KEY", "plain-env-value")

    assert Settings().root_key == "plain-env-value"
