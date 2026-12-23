from enum import Enum


class TargetOutPacing(str, Enum):
    GENTLE = "gentle"
    STANDARD = "standard"

    def __str__(self) -> str:
        return str(self.value)
