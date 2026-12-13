"""The attached-collection settings a knowledge base stores (ADR D3), with
nothing but pydantic behind them, so the retrieval path the workers load can
read them without the API (`knowledge_attached` holds the checks and the
read-only guard)."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, Field
from tamtree_plugin_sdk.vectorstore import AttachedMapping

__all__ = ["AttachedIn", "attached_mapping"]


class AttachedIn(BaseModel):
    """The collection an attached knowledge base reads, and its mapping."""

    collection: str = Field(min_length=1, max_length=255)
    vector: str = Field(default="", max_length=255)
    text_field: str = Field(min_length=1, max_length=255)
    id_field: str = Field(default="", max_length=255)
    title_field: str = Field(default="", max_length=255)
    uri_field: str = Field(default="", max_length=255)
    metadata_fields: list[str] = Field(default_factory=list, max_length=50)

    def mapping(self) -> AttachedMapping:
        return AttachedMapping(**self.model_dump(exclude={"collection"}))


def attached_mapping(stored: Any) -> tuple[str, AttachedMapping] | None:
    """The stored `attached` column as (collection, mapping), or `None`."""
    data = stored if isinstance(stored, dict) else json.loads(stored) if stored else None
    if not isinstance(data, dict) or not data.get("collection"):
        return None
    parsed = AttachedIn.model_validate(data)
    return parsed.collection, parsed.mapping()
