"""The `code_run` built-in's crew side.

`code_run` runs Python the agent wrote. It never runs in the ai-worker, which
holds the provider keys: the tool parks the segment with an interrupt, the
crew workflow runs `CrewActivities.run_code_tool` on engine-workers (where
Code steps run), and the segment resumes with the result. The same hand-off
as `run_pipeline`.

The static pre-check runs here first too, so a refused import costs the
model one turn rather than a segment hand-off. The engine checks again.
"""

from __future__ import annotations

import json
from typing import Any

from langchain.agents.middleware import HumanInTheLoopMiddleware, InterruptOnConfig
from langchain_core.tools import BaseTool, StructuredTool
from langgraph.types import interrupt
from pydantic import BaseModel, Field
from tamtree_exec.code_run_policy import check_code
from tamtree_kernel.builtin_tools import BuiltinToolEntry
from tamtree_plugin_sdk.tools import ToolSpec

from tamtree_ai.tools.builtin import BUILTIN_TOOLS

__all__ = [
    "CODE_RUN",
    "CODE_RUN_ENTRYPOINT",
    "CODE_RUN_MAX_DATA_BYTES",
    "always_gate",
    "code_run_tool",
    "code_run_view",
]

CODE_RUN = "code_run"
CODE_RUN_ENTRYPOINT = BUILTIN_TOOLS[CODE_RUN].entrypoint
#: `data` rides the interrupt into workflow history, so it stays small; larger
#: inputs go in a scratch file named in `files`.
CODE_RUN_MAX_DATA_BYTES = 256 * 1024


class _CodeRunArgs(BaseModel):
    code: str = Field(description="The Python program.")
    data: Any = Field(default=None, description="JSON your code reads as `data`.")
    files: list[str] = Field(
        default_factory=list,
        description=(
            "Scratch file paths to copy into the working folder, at the same path"
            " (/notes/a.csv is ./notes/a.csv)."
        ),
    )


def code_run(code: str, data: Any = None, files: list[str] | None = None) -> str:
    refusal = check_code(code)
    if refusal is None and len(json.dumps(data, default=str)) > CODE_RUN_MAX_DATA_BYTES:
        refusal = "`data` is over 256 KB. Write it to a scratch file and name it in `files`."
    if refusal is not None:
        return json.dumps({"ok": False, "error": refusal})
    result = interrupt({"kind": CODE_RUN, "code": code, "data": data, "files": files or []})
    return json.dumps(result)


def code_run_tool() -> BaseTool:
    return StructuredTool.from_function(
        func=code_run,
        name=CODE_RUN,
        description=BUILTIN_TOOLS[CODE_RUN].description,
        args_schema=_CodeRunArgs,
    )


def code_run_view(pending: Any) -> dict[str, Any] | None:
    """The `code_run` interrupt payload ({"code", "data", "files"}) when the
    pending interrupt is a `code_run` call, else None."""
    value = getattr(pending, "value", None)
    if isinstance(value, dict) and value.get("kind") == CODE_RUN:
        return {key: value.get(key) for key in ("code", "data", "files")}
    return None


def always_gate(
    entries: list[BuiltinToolEntry], specs: list[ToolSpec]
) -> HumanInTheLoopMiddleware | None:
    """The approval gate for `code_run` set to `always` (the alternative).
    The other modes are the existing gates: `after_untrusted_content` is the
    taint gate, `never` is `allow_autonomous`. None unless `code_run` is
    bound and set to `always`."""
    if not any(spec.id == CODE_RUN for spec in specs):
        return None
    if not any(e.id == CODE_RUN and e.code_run_approval == "always" for e in entries):
        return None
    return HumanInTheLoopMiddleware(
        interrupt_on={
            CODE_RUN: InterruptOnConfig(
                allowed_decisions=["approve", "edit", "reject", "respond"],
                description="Approve running this code?",
            )
        }
    )
