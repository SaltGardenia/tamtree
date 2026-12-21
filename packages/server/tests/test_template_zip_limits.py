"""A template package's decompressed total is capped,
not just each member."""

import io
import zipfile

import pytest
from tamtree_server.templates.package_io import (
    MAX_PACKAGE_BYTES,
    MAX_PACKAGE_UNPACKED_BYTES,
    TemplateError,
    parse_package_zip,
)


def _zip(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def test_many_members_under_the_per_member_cap_still_hit_the_total() -> None:
    member = b"\0" * (MAX_PACKAGE_BYTES - 1)  # compresses to almost nothing
    count = MAX_PACKAGE_UNPACKED_BYTES // len(member) + 1
    data = _zip({f"files/{i}.bin": member for i in range(count)})
    assert len(data) < MAX_PACKAGE_BYTES  # the upload itself is small
    with pytest.raises(TemplateError, match="unpacks to more than"):
        parse_package_zip(data)


def test_one_oversized_member_is_still_refused_by_name() -> None:
    data = _zip({"files/big.bin": b"\0" * (MAX_PACKAGE_BYTES + 1)})
    with pytest.raises(TemplateError, match="too large"):
        parse_package_zip(data)
