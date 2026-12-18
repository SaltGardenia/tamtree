from enum import Enum


class AssistantMessageInDecisionType0(str, Enum):
    APPROVE = "approve"
    EDIT = "edit"
    REJECT = "reject"
    RESPOND = "respond"

    def __str__(self) -> str:
        return str(self.value)
