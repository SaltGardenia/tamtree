from enum import Enum


class TargetCreateKind(str, Enum):
    DOMAIN = "domain"
    URL = "url"

    def __str__(self) -> str:
        return str(self.value)
