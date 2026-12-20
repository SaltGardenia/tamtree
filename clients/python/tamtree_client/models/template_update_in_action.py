from enum import Enum


class TemplateUpdateInAction(str, Enum):
    COPY = "copy"
    KEEP = "keep"
    TAKE = "take"

    def __str__(self) -> str:
        return str(self.value)
