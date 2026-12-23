from enum import Enum


class TargetOutMethod(str, Enum):
    DNS = "dns"
    HTTP = "http"

    def __str__(self) -> str:
        return str(self.value)
