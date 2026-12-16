"""The stored shape of a switched-on built-in tool.

Only the ids and the `{id, allow_autonomous}` entry live here: the API reads
and writes them at boot, and the kernel boots with no plugin packages.
What each tool *is* — its description, schema and policy flags — is
`tamtree_ai.tools.builtin.BUILTIN_TOOLS`, which must name exactly these ids.
"""

from typing import Final, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic_core import PydanticCustomError

__all__ = [
    "BUILTIN_TOOL_IDS",
    "DEFAULT_BUILTIN_TOOLS",
    "BuiltinToolEntry",
    "BuiltinToolId",
    "CodeRunApproval",
]

#: The ids as a type, so an unknown one is a plain validation error (a 422 at
#: the API) and the OpenAPI schema lists them.
BuiltinToolId = Literal["web_fetch", "http_request", "web_search", "current_datetime", "code_run"]
BUILTIN_TOOL_IDS: Final[frozenset[str]] = frozenset(get_args(BuiltinToolId))

#: What a newly created agent starts with. Existing agents are not
#: backfilled. The read-only pair never needs approval; `code_run` (crew economy
#: 2026-11-11: compute a reshaping rather than write it out token by token)
#: keeps its default mode, `after_untrusted_content`, so once the agent has read
#: a web page its next `code_run` asks a person first.
DEFAULT_BUILTIN_TOOLS: Final[tuple[BuiltinToolId, ...]] = (
    "web_fetch",
    "current_datetime",
    "code_run",
)

#: When `code_run` asks a person first. `after_untrusted_content`
#: parks it once the agent has read web content in the run (the flag).
CodeRunApproval = Literal["always", "after_untrusted_content", "never"]


class BuiltinToolEntry(BaseModel):
    """One switched-on built-in, as stored. `allow_autonomous` is the same
    per-attachment opt-out of the approval gate a catalog tool carries."""

    model_config = ConfigDict(extra="forbid")

    id: BuiltinToolId
    allow_autonomous: bool = False
    #: `code_run` only: its approval mode, which replaces
    #: `allow_autonomous` for that tool. None reads as the default.
    # Left out of the dump when unset, so every other tool's entry, stored and
    # served, keeps its shape.
    approval: CodeRunApproval | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def _approval_is_code_run_only(self) -> "BuiltinToolEntry":
        if self.approval is not None and self.id != "code_run":
            # Not a ValueError: the exception object would ride the 422 body's
            # `ctx`, which the API's error envelope cannot serialize.
            raise PydanticCustomError(
                "approval_code_run_only",
                "approval applies to code_run only, not {tool}",
                {"tool": self.id},
            )
        return self

    @property
    def code_run_approval(self) -> CodeRunApproval:
        return self.approval or "after_untrusted_content"
