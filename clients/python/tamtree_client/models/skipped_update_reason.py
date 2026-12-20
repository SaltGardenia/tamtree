from enum import Enum


class SkippedUpdateReason(str, Enum):
    EDITED = "edited"
    FAILED = "failed"
    NEEDS_CONSENT = "needs_consent"

    def __str__(self) -> str:
        return str(self.value)
