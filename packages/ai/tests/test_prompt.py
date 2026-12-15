"""Prompt assembly determinism."""

from tamtree_ai.crew.prompt import PromptAssemblyInput, assemble_system_prompt, wrap_untrusted

FIXTURE = PromptAssemblyInput(
    policies=["Always cite sources.", "Never share secrets."],
    persona="You speak in a warm, concise tone.",
    instructions="You are the lead agent for Acme support.",
    skills=["## Refunds\nProcess refunds within 30 days."],
    memory_recall="User prefers email over phone.",
    knowledge_chunks=["Return policy: 30-day window."],
    conversation_history="User: Hi\nAssistant: Hello!",
    current_input="Can I get a refund?",
    tool_observations=['{"status": "ok"}'],
)


def test_byte_identical_assembly_is_stable() -> None:
    first = assemble_system_prompt(FIXTURE)
    second = assemble_system_prompt(FIXTURE)
    assert first == second
    assert first.encode("utf-8") == second.encode("utf-8")


def test_ordering_and_delimiters() -> None:
    prompt = assemble_system_prompt(FIXTURE)
    policy_idx = prompt.index("## Policies")
    persona_idx = prompt.index("## Persona")
    instructions_idx = prompt.index("## Instructions")
    harness_idx = prompt.index("## Harness tools")
    skills_idx = prompt.index("## Skills")
    memory_idx = prompt.index("## Memory")
    knowledge_idx = prompt.index("## Knowledge")
    tools_idx = prompt.index("## Tool results")
    history_idx = prompt.index("## Conversation")
    input_idx = prompt.index("## Current input")
    assert (
        policy_idx
        < persona_idx
        < instructions_idx
        < harness_idx
        < skills_idx
        < memory_idx
        < knowledge_idx
        < tools_idx
        < history_idx
        < input_idx
    )
    assert '<untrusted source="knowledge">' in prompt
    assert '<untrusted source="user">' in prompt
    assert '<untrusted source="tool">' in prompt
    assert "Content inside <untrusted>" in prompt


def test_wrap_untrusted_is_fixed() -> None:
    wrapped = wrap_untrusted("hello", source="knowledge")
    assert wrapped == '<untrusted source="knowledge">\nhello\n</untrusted>'
