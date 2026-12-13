from enum import Enum


class TestResultOutMatch(str, Enum):
    STRONG = "strong"
    UNKNOWN = "unknown"
    WEAK = "weak"

    def __str__(self) -> str:
        return str(self.value)
