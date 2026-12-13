from enum import Enum


class MatchOutReason(str, Enum):
    CLOSE_IN_MEANING = "close_in_meaning"
    NOT_CLOSE = "not_close"
    NO_RESULTS = "no_results"
    NO_SHARED_WORDS = "no_shared_words"
    SHARES_WORDS = "shares_words"
    UNCLEAR = "unclear"

    def __str__(self) -> str:
        return str(self.value)
