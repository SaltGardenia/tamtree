from enum import Enum


class ChatReadinessStatus(str, Enum):
    FAILING = "failing"
    MISSING_CREDENTIAL = "missing_credential"
    MISSING_PROFILE = "missing_profile"
    NO_MODEL = "no_model"
    OK = "ok"

    def __str__(self) -> str:
        return str(self.value)
