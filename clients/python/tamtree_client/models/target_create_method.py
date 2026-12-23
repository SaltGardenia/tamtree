from enum import Enum


class TargetCreateMethod(str, Enum):
    DNS = "dns"
    HTTP = "http"

    def __str__(self) -> str:
        return str(self.value)
