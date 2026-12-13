"""A conversation case of several turns.

A conversation case's `input` is usually one `{message}`, staged as the run's
trigger doc. With `turns`, it is a conversation instead: each turn is its own
run, in order, on one thread, so a case can check what the crew remembers or
how it acts on a follow-up. `new_topic` starts that turn on a fresh thread,
as a new topic does in chat; what the crew's members keep across topics
carries over within the case and never beyond it.

Assertions check the last turn unless they name one (`turn`, 1-based).

A case run against an Ask assistant may also hold `ask`: where the person
is (`page`) and which agents the assistant may hand work to (`agents`, by
handle), so it does not depend on what happens to be published. Other
targets ignore it.
"""

from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

__all__ = [
    "MAX_TURNS",
    "CaseAsk",
    "CasePage",
    "CaseTurn",
    "ConversationInput",
    "case_input",
    "case_turns",
]

#: Each turn is a full run; a case is a test, not a transcript.
MAX_TURNS = 10


class CaseTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=20_000)
    #: Start this turn on a fresh thread, as a new topic does.
    new_topic: bool = False


class CasePage(BaseModel):
    """The Studio page the person is on, as Ask's drawer sends it."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=500)
    title: str | None = Field(default=None, max_length=200)


#: An Ask member handle, as `@handle` in a message.
HANDLE = r"^[a-z0-9][a-z0-9-]{0,39}$"


class CaseAsk(BaseModel):
    """What an Ask case fixes about the person's side."""

    model_config = ConfigDict(extra="forbid")

    #: The page every message is sent from.
    page: CasePage | None = None
    #: The assistant's members for this case, by handle. Absent: whoever the
    #: assistant can use when the eval run starts.
    agents: list[Annotated[str, StringConstraints(pattern=HANDLE)]] | None = Field(
        default=None, max_length=50
    )


class ConversationInput(BaseModel):
    """The part of a case's `input` this module reads. Other keys stay as
    they are: a one-message case's input is its trigger doc."""

    model_config = ConfigDict(extra="allow")

    turns: list[CaseTurn] = Field(default_factory=list, max_length=MAX_TURNS)
    #: Read only when the case runs against an Ask assistant.
    ask: CaseAsk | None = None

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


def case_input(raw: dict[str, Any]) -> ConversationInput:
    """The case's `turns` and `ask`, checked. Raises pydantic's
    `ValidationError` when one is malformed."""
    return ConversationInput.model_validate(raw)
