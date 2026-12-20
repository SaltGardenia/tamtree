from enum import Enum


class ModerationReadinessStatus(str, Enum):
    MISSING_CREDENTIAL = "missing_credential"
    MISSING_PROFILE = "missing_profile"
    OFF = "off"
    OK = "ok"

    def __str__(self) -> str:
        return str(self.value)
