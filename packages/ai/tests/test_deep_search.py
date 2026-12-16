"""The deep-search sufficiency judge.

What it sends, and above all how it reads the reply: anything it cannot
understand must stop the loop ("enough"), never spin it.
"""

from tamtree_ai.retrieval.deep_search import MAX_FOLLOW_UPS, judge_sufficiency
from tamtree_plugin_sdk.testing import FakePipelineContext


async def _judge(reply: str, **kwargs: object) -> object:
    return await judge_sufficiency(
        "refund window?",
        ["Refunds within 30 days."],
        ctx=FakePipelineContext(completion=reply),
        **kwargs,  # type: ignore[arg-type]
    )


async def test_a_judge_that_wants_more_names_follow_up_searches() -> None:
    verdict = await _judge(
        '```json\n{"sufficient": false, "missing": "annual plans",'
        ' "follow_up": ["annual plan refunds", "annual plan refunds", " "]}\n```'
    )
    assert verdict.sufficient is False  # type: ignore[attr-defined]
    assert verdict.follow_up == ["annual plan refunds"]  # type: ignore[attr-defined]
    assert verdict.missing == "annual plans"  # type: ignore[attr-defined]


async def test_anything_unreadable_means_enough() -> None:
    for reply in ["", "not json", '{"sufficient": "no"}', '{"sufficient": false}', "[1, 2]"]:
        assert (await _judge(reply)).sufficient is True  # type: ignore[attr-defined]


async def test_follow_ups_are_capped() -> None:
    queries = [f"q{i}" for i in range(10)]
    reply = '{"sufficient": false, "follow_up": ' + str(queries).replace("'", '"') + "}"
    verdict = await _judge(reply, max_follow_ups=50)
    assert len(verdict.follow_up) == MAX_FOLLOW_UPS  # type: ignore[attr-defined]


async def test_the_judge_reads_the_passages_and_never_answers() -> None:
    ctx = FakePipelineContext(completion='{"sufficient": true}')
    await judge_sufficiency("q?", ["one", "two"], ctx=ctx, profile="judge")
    (sent,) = ctx.prompts
    assert "1. one" in sent["prompt"] and "2. two" in sent["prompt"]
    assert "Never answer" in sent["system"] and sent["profile"] == "judge"
