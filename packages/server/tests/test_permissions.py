"""The permission catalogue and the fixed-role table."""

import json
from itertools import pairwise
from pathlib import Path

import pytest
from tamtree_server.auth.permissions import (
    ANY_MEMBER,
    CATALOGUE,
    FIXED_ROLES,
    IMPLIED,
    ROLE_PERMISSIONS,
    Catalogue,
    CatalogueFrozenError,
    Permission,
    expand,
    freeze,
    register_permissions,
)
from tamtree_server.v1.api import V1_SCOPES

SNAPSHOT = json.loads((Path(__file__).parent / "fixtures" / "authz_snapshot.json").read_text())


def test_every_role_set_is_inside_the_catalogue() -> None:
    for role, names in ROLE_PERMISSIONS.items():
        assert names <= CATALOGUE.keys(), f"{role}: {sorted(names - CATALOGUE.keys())}"


def test_the_fixed_role_sets_are_nested_and_none_is_empty() -> None:
    sets = [ROLE_PERMISSIONS[role] for role in FIXED_ROLES]
    for lower, higher in pairwise(sets):
        assert lower < higher
    assert ROLE_PERMISSIONS["none"] == frozenset()
    assert ROLE_PERMISSIONS["owner"] == CATALOGUE.keys()


def test_any_member_is_not_a_permission() -> None:
    assert ANY_MEMBER not in CATALOGUE
    assert all(ANY_MEMBER not in names for names in ROLE_PERMISSIONS.values())


def test_catalogue_size_and_kinds() -> None:
    """The review settled 34 names, eight of them project kind; verified
    targets added `write:targets` (workspace kind)."""
    assert len(CATALOGUE) == 35
    project = {name for name, perm in CATALOGUE.items() if perm.kind == "project"}
    assert project == {
        "read:workspace",
        "draft:flows",
        "write:flows",
        "run:flow",
        "read:runs",
        "read:assets",
        "write:assets",
        "override:edit-lock",
    }
    assert all(perm.description.endswith(".") for perm in CATALOGUE.values())


def test_v1_scopes_are_the_catalogues_scope_view_in_the_old_order() -> None:
    assert tuple(name for name, perm in CATALOGUE.items() if perm.v1_scope) == V1_SCOPES
    assert len(V1_SCOPES) == 14


def test_each_scope_is_held_from_its_old_minimum_role() -> None:
    """`SCOPE_MIN_ROLE`, as frozen in the snapshot, is reproduced exactly."""
    for scope, minimum in SNAPSHOT["scope_min_role"].items():
        holders = [role for role in FIXED_ROLES if scope in ROLE_PERMISSIONS[role]]
        assert holders == list(FIXED_ROLES[FIXED_ROLES.index(minimum) :]), scope


def test_implications_moved_unchanged() -> None:
    assert {k: list(v) for k, v in IMPLIED.items()} == SNAPSHOT["implied"]
    assert expand(["write:flows"]) == ["write:flows", "draft:flows", "read:workspace"]
    assert expand(["read:runs", "read:runs"]) == ["read:runs"]


def _perm(name: str = "manage:roles") -> Permission:
    return Permission(name, "workspace", "Administration", "Define custom roles.")


def test_register_adds_names_and_gives_them_upward_from_min_role() -> None:
    catalogue = Catalogue()
    catalogue.register([_perm()], min_role="admin")
    assert "manage:roles" in catalogue.permissions
    assert "manage:roles" in catalogue.roles["admin"]
    assert "manage:roles" in catalogue.roles["owner"]
    assert "manage:roles" not in catalogue.roles["editor"]
    assert "manage:roles" not in catalogue.roles["none"]


def test_register_without_min_role_gives_no_fixed_role_the_name() -> None:
    catalogue = Catalogue()
    catalogue.register([_perm()])
    assert "manage:roles" in catalogue.permissions
    assert all("manage:roles" not in names for names in catalogue.roles.values())


def test_register_after_freeze_raises() -> None:
    catalogue = Catalogue()
    catalogue.freeze()
    catalogue.freeze()  # idempotent
    with pytest.raises(CatalogueFrozenError):
        catalogue.register([_perm()])


def test_a_duplicate_name_raises() -> None:
    catalogue = Catalogue()
    with pytest.raises(ValueError, match="duplicate"):
        catalogue.register([_perm("read:runs")])
    with pytest.raises(ValueError, match="duplicate"):
        catalogue.register([_perm(), _perm()])
    assert "manage:roles" not in catalogue.permissions


def test_an_extension_may_add_an_api_key_scope() -> None:
    catalogue = Catalogue()
    scope = Permission("read:things", "workspace", "X", "Read things.", v1_scope=True)
    catalogue.register([scope], min_role="viewer")
    assert catalogue.permissions["read:things"].v1_scope
    assert "read:things" in catalogue.roles["viewer"]
    with pytest.raises(ValueError, match="duplicate"):  # a core scope cannot be redefined
        catalogue.register([Permission("read:runs", "workspace", "X", "Runs.", v1_scope=True)])


def test_an_extension_cannot_add_a_bad_name() -> None:
    catalogue = Catalogue()
    with pytest.raises(ValueError, match="verb:resource"):
        catalogue.register([_perm("manageroles")])
    with pytest.raises(ValueError, match="verb:resource"):
        catalogue.register([_perm(ANY_MEMBER)])
    with pytest.raises(ValueError, match="unknown fixed role"):
        catalogue.register([_perm()], min_role="none")


def test_the_process_catalogue_is_frozen_once_an_app_exists() -> None:
    from tamtree_server.platform.app import create_app

    create_app()
    freeze()
    with pytest.raises(CatalogueFrozenError):
        register_permissions([_perm()])
