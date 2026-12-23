from enum import Enum


class TargetOutKind(str, Enum):
    DOMAIN = "domain"
    URL = "url"

    def __str__(self) -> str:
        return str(self.value)
