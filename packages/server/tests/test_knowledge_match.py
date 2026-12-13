"""Whether a search found something that answers the question (journey review #1).

The numbers are the ones measured on the review's staff handbook
(`ollama/nomic-embed-text`): answered questions came back at 0.62 to 0.71 in
meaning, and unanswered ones at 0.46 to 0.50, with no shared words.
"""

import pytest
from tamtree_server.knowledge_match import content_words, judge, meaning_floor, shared_words

LEAVE = "Annual leave. Full-time staff get 25 days of annual leave a year, plus public holidays."
TAXI = "Travel for client work, and one taxi home when you work past 10pm."
NOT_CLAIMABLE = "What you cannot claim. Alcohol, fines, and first-class travel."
NOMIC = meaning_floor("ollama/nomic-embed-text")


def test_the_floor_is_looked_up_by_model_name_whatever_the_provider_or_tag() -> None:
    assert meaning_floor("ollama/nomic-embed-text") == 0.55
    assert meaning_floor("nomic-embed-text:latest") == 0.55
    # A model nobody has measured gives no reading, not a guessed one.
    assert meaning_floor("openai/text-embedding-3-small") is None


def test_content_words_drop_the_words_a_question_is_made_of() -> None:
    assert content_words("How many holiday days do I get?") == ["holiday", "days"]
    assert content_words("Where can I park my car?") == ["park", "car"]


def test_shared_words_match_from_the_start_of_a_word() -> None:
    assert shared_words("holiday days", LEAVE) == 1.0  # "holidays", "days"
    assert shared_words("car", "a scary story") == 0.0  # not mid-word
    assert shared_words("how do I", LEAVE) is None  # nothing to match on


@pytest.mark.parametrize(
    ("question", "passage", "meaning", "strength", "reason"),
    [
        ("how many holiday days do I get?", LEAVE, 0.67, "strong", "close_in_meaning"),
        ("can I get a cab home if I stay late?", TAXI, 0.616, "strong", "close_in_meaning"),
        ("where can I park my car?", NOT_CLAIMABLE, 0.464, "weak", "not_close"),
        ("what is the dress code?", NOT_CLAIMABLE, 0.50, "weak", "not_close"),
    ],
)
def test_the_review_questions_are_judged_as_measured(
    question: str, passage: str, meaning: float, strength: str, reason: str
) -> None:
    verdict = judge(question=question, top_passage=passage, meaning=meaning, floor=NOMIC)
    assert (verdict.strength, verdict.reason) == (strength, reason)


def test_shared_words_carry_a_verdict_where_meaning_is_not_measured() -> None:
    # An unmeasured model: words decide, and only when they are decisive.
    assert judge(question="annual leave", top_passage=LEAVE, meaning=None, floor=None).strength == (
        "strong"
    )
    weak = judge(question="park my car", top_passage=LEAVE, meaning=None, floor=None)
    assert (weak.strength, weak.reason) == ("weak", "no_shared_words")
    half = judge(question="annual parking", top_passage=LEAVE, meaning=None, floor=None)
    assert half.strength == "strong"  # half of two words is enough
    mixed = judge(question="annual parking car", top_passage=LEAVE, meaning=None, floor=None)
    assert (mixed.strength, mixed.reason) == ("unknown", "unclear")


def test_a_question_that_shares_its_words_is_strong_even_below_the_floor() -> None:
    verdict = judge(question="annual leave", top_passage=LEAVE, meaning=0.40, floor=NOMIC)
    assert (verdict.strength, verdict.reason) == ("strong", "shares_words")


def test_nothing_back_is_unknown_not_weak() -> None:
    verdict = judge(question="anything", top_passage=None, meaning=None, floor=NOMIC)
    assert (verdict.strength, verdict.reason) == ("unknown", "no_results")
