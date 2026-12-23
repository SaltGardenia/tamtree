from enum import Enum


class TargetUpdatePacingType0(str, Enum):
    GENTLE = "gentle"
    STANDARD = "standard"

    def __str__(self) -> str:
        return str(self.value)
