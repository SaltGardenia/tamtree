"""A conversation case of several turns.

A conversation case's `input` is usually one `{message}`, staged as the run's
trigger doc. With `turns`, it is a conversation instead: each turn is its own
run, in order, on one thread, so a case can check what the crew remembers or
how it acts on a follow-up. `new_topic` starts that turn on a fresh thread,
as a new topic does in chat; what the crew's members keep across topics
carries over within the case and never beyond it.

Assertions check the last turn unless they name one (`turn`, 1-based).
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

__all__ = ["MAX_TURNS", "CaseTurn", "ConversationInput", "case_turns"]

#: Each turn is a full run; a case is a test, not a transcript.
MAX_TURNS = 10


class CaseTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=20_000)
    #: Start this turn on a fresh thread, as a new topic does.
    new_topic: bool = False


class ConversationInput(BaseModel):
    """The part of a case's `input` this module reads. Other keys stay as
    they are: a one-message case's input is its trigger doc."""

    model_config = ConfigDict(extra="allow")

    turns: list[CaseTurn] = Field(default_factory=list, max_length=MAX_TURNS)

    @model_validator(mode="after")
    def _turns_or_message(self) -> "ConversationInput":
        extra = self.model_extra or {}
        if self.turns and "message" in extra:
            raise ValueError("a case has either `message` or `turns`, not both")
        if "turns" in self.model_fields_set and not self.turns:
            raise ValueError("`turns` needs at least one turn")
        return self


def case_turns(case_input: dict[str, Any]) -> list[CaseTurn]:
    """The case's turns, or an empty list for a one-message case. Raises
    pydantic's `ValidationError` on a malformed `turns`."""
    if "turns" not in case_input:
        return []
    return ConversationInput.model_validate(case_input).turns
