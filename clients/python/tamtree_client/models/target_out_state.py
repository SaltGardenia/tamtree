from enum import Enum


class TargetOutState(str, Enum):
    LAPSED = "lapsed"
    PENDING = "pending"
    VERIFIED = "verified"

    def __str__(self) -> str:
        return str(self.value)
