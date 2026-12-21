"""A model profile's bearer key, whichever way its `api_key` row was written."""

import pytest
from tamtree_server.models.resolver import _profile_credential


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        ("sk-or-v1-bare", "sk-or-v1-bare"),  # written by a model profile
        ('{"api_key":"sk-or-v1-json"}', "sk-or-v1-json"),  # written by the Credentials page
        ("{not json", "{not json"),  # a key that merely starts with a brace
        ('{"token":"x"}', '{"token":"x"}'),  # JSON without the field is left alone
    ],
)
def test_the_bearer_key_is_read_from_either_shape(stored: str, expected: str) -> None:
    api_key, params, role = _profile_credential("api_key", "cred-1", stored, {})
    assert (api_key, params, role) == (expected, {}, None)
