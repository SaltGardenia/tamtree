from enum import Enum


class KbOutMode(str, Enum):
    ATTACHED = "attached"
    MANAGED = "managed"

    def __str__(self) -> str:
        return str(self.value)
