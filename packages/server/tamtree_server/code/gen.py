"""AI code generation for the Code node.

The pure half of the feature: request/response shapes, prompt assembly, sample
redaction, and parsing the model's reply. `studio.py` owns the gates and the
provider call; everything here is side-effect-free so the prompt can be
snapshot-tested without a model or a database.

Two guarantees this module exists to keep:

**Generated code is not special.** It is previewed like a paste, applied like a
paste, and executed through the identical sandbox. Nothing here returns
something the caller may run without the user having seen it — the endpoint
returns text, never an execution.

**Sample data is redacted before it leaves the deployment.** Upstream
sample values are the most useful context there is — they are what makes
generated code use the author's real field names — and the only slot that can
carry customer data to a model provider. `redact_sample` routes them through
the registry's PII detector and drops the slot entirely when no detector is
wired, because "no redactor available" must fail closed, not send raw values.
"""

from __future__ import annotations

import json
import re
from typing import Any, Protocol

from pydantic import BaseModel, Field

__all__ = [
    "CodeGenIn",
    "CodeGenOut",
    "Redactor",
    "build_messages",
    "parse_reply",
    "redact_sample",
]

#: Sample data is truncated hard before it is redacted: one item is enough to
#: teach field names, and a cap keeps a fat upstream payload from dominating
#: the prompt (and the bill).
MAX_SAMPLE_CHARS = 2000

_FENCE_RE = re.compile(r"```(?:[A-Za-z0-9_+-]*)\n(.*?)```", re.DOTALL)


class Redactor(Protocol):
    """The guardrail PII seam, narrowed to what this module needs. Satisfied by
    the registry's `pii` detector (`registry.guardrails().get("pii")`)."""

    async def check(self, text: str, ctx: Any, /) -> Any: ...


class CodeGenIn(BaseModel):
    prompt: str
    language: str = "python"
    #: `write` (empty step), `modify` (code exists), `fix` (code just failed).
    mode: str = "write"
    current_code: str | None = None
    #: `fix` mode only — the sanitized error and logs from the last Run Code.
    error: str | None = None
    logs: list[str] = Field(default_factory=list)
    #: A profile the workspace owns; the workspace default when omitted.
    model_profile: str | None = None


class CodeGenOut(BaseModel):
    code: str
    summary: str
    model_profile_id: str | None = None
    usage: dict[str, int] = Field(default_factory=dict)


_CONTRACT = {
    "python": (
        "The code runs as a function body, not a module. Two names are already "
        "bound: `items` (a list of dicts, each shaped `{'json': {...}}`) and "
        "`inputs` (a dict of the step's Inputs, read as `inputs['name']`). Set "
        "`items` to what the next step should receive. Do not write `def main()`, "
        "do not `return`, and "
        "do not `import` a package that is not listed as available below."
    ),
    "javascript": (
        "The code runs as an async function body, not a module. Two names are "
        "already bound: `items` (an array of objects shaped `{json: {...}}`) and "
        "`inputs` (an object of the step's Inputs, read as `inputs['name']`). "
        "Assign to `items` to set what the next step receives. Top-level "
        "`import` is a syntax error "
        "here — load an available package with "
        '`const x = (await import("npm:name")).default;`. Do not `return`.'
    ),
}

_SYSTEM = (
    "You write short, correct code for one step of a Tamtree workflow. "
    "Reply with exactly one fenced code block containing the whole step body, "
    "then one plain-language sentence describing what it does. "
    "No prose before the block, no explanation of the language, no placeholders "
    "like TODO — the user runs what you write."
)


def redact_sample(items: list[dict[str, Any]] | None) -> str | None:
    """Truncate upstream sample data to one item and a size cap. Returns None
    when there is nothing to send. Redaction is applied by `apply_redactor`,
    which is async; this half stays pure so the truncation is testable alone."""
    if not items:
        return None
    text = json.dumps(items[0], default=str, ensure_ascii=False)
    if len(text) > MAX_SAMPLE_CHARS:
        text = text[:MAX_SAMPLE_CHARS] + "…(truncated)"
    return text


async def apply_redactor(sample: str | None, redactor: Redactor | None, workspace_id: str) -> str:
    """Run the sample through the guardrail PII detector.

    Returns `""` when there is no sample **or no detector**. Dropping the slot
    on a missing detector is deliberate and is the safe direction: without a
    redactor there is no way to know whether the values are customer data, and
    the cost of omitting it is worse generated code, not a leak.
    """
    if not sample:
        return ""
    if redactor is None:
        return ""
    # Late import: the guardrail context type lives in the sdk, and this path
    # only runs when a detector is actually wired.
    from tamtree_plugin_sdk.extensions import GuardrailContext

    verdict = await redactor.check(
        sample, GuardrailContext(workspace_id=workspace_id, direction="out")
    )
    redacted = getattr(verdict, "redacted_text", None)
    return str(redacted) if redacted else sample


def build_messages(
    body: CodeGenIn,
    *,
    input_names: list[str],
    packages: list[str],
    sample: str = "",
) -> list[dict[str, str]]:
    """Assemble the chat messages. Every slot is named here so the snapshot test
    fails loudly if a future change starts sending something new — in particular
    anything carrying values rather than names."""
    language = body.language if body.language in _CONTRACT else "python"
    parts = [_CONTRACT[language]]

    if input_names:
        # Names only. Values can hold live customer data pulled through `{{ }}`,
        # and the author does not expect the editor to forward them.
        parts.append(
            "Inputs available as `inputs['name']`: " + ", ".join(sorted(input_names)) + "."
        )
    else:
        parts.append("The step has no Inputs.")

    if packages:
        parts.append(
            "Packages available to import (nothing else is installed): " + ", ".join(packages) + "."
        )
    else:
        parts.append("No third-party packages are installed — use the standard library only.")

    if sample:
        parts.append(
            "One sample item from the previous step, redacted. Use it for field "
            f"names, not for values:\n{sample}"
        )

    if body.mode in ("modify", "fix") and body.current_code:
        parts.append(f"The step's current code:\n```\n{body.current_code}\n```")

    if body.mode == "fix":
        if body.error:
            parts.append(f"Running that code failed with:\n{body.error}")
        if body.logs:
            parts.append("Its logs were:\n" + "\n".join(body.logs[-20:]))
        parts.append("Fix the cause. Change as little as possible.")

    parts.append(f"What the user asked for:\n{body.prompt}")
    return [
        {"role": "system", "content": _SYSTEM},
        {"role": "user", "content": "\n\n".join(parts)},
    ]


def parse_reply(reply: str) -> tuple[str, str]:
    """Split the model's reply into (code, one-line summary).

    A reply with no fence is treated as all code rather than rejected: the user
    previews everything before it is applied, so a mangled reply costs them a
    Discard, whereas a hard failure costs them the whole generation."""
    text = reply.strip()
    match = _FENCE_RE.search(text)
    if match is None:
        return text, ""
    code = match.group(1).strip()
    tail = text[match.end() :].strip()
    summary = tail.splitlines()[0].strip() if tail else ""
    return code, summary
