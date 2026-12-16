import { describe, expect, it } from 'vitest';

import { agentAttentionTone, agentCapabilityChips } from './agent-card';
import type { Agent, AgentSkillSummary, AgentToolSummary } from '../api/agents';

function makeAgent(overrides: Partial<Agent> = {}): Agent {
  return {
    id: 'a1',
    name: 'Support agent',
    description: null,
    version: 1,
    instructions: '',
    model_profile_id: null,
    model_profile_name: null,
    persona_id: null,
    persona_name: null,
    policy_ids: [],
    allow_general_subagents: false,
    memory_mode: 'long_term',
    model_tier: null,
    skill_version_ids: [],
    tool_ids: [],
    knowledge_base_ids: [],
    tools: [],
    skills: [],
    knowledge: [],
    created_at: '2026-07-01T00:00:00Z',
    updated_at: '2026-07-01T00:00:00Z',
    ...overrides,
  };
}

function makeTool(overrides: Partial<AgentToolSummary> = {}): AgentToolSummary {
  return {
    id: 't1',
    name: 'Refund tool',
    description: '',
    side_effecting: false,
    review_status: 'approved',
    mcp_server_id: null,
    mcp_server_name: null,
    kind: 'native',
    allow_autonomous: false,
    ...overrides,
  };
}

function makeSkill(overrides: Partial<AgentSkillSummary> = {}): AgentSkillSummary {
  return {
    skill_version_id: 's1',
    skill_id: 's1',
    name: 'Refund policy',
    version: 1,
    scan_status: 'clean',
    ...overrides,
  };
}

describe('agentCapabilityChips', () => {
  it('is empty for an agent with nothing attached', () => {
    expect(agentCapabilityChips(makeAgent())).toEqual([]);
  });

  it('omits zero-count attachment kinds', () => {
    const chips = agentCapabilityChips(makeAgent({ tool_ids: ['t1'] }));
    expect(chips).toEqual([{ count: 1, label: 'tool' }]);
  });

  it('renders every chip kind in order when present', () => {
    const chips = agentCapabilityChips(
      makeAgent({
        tool_ids: ['t1', 't2'],
        skill_version_ids: ['s1'],
        knowledge_base_ids: ['k1', 'k2', 'k3'],
        policy_ids: ['p1'],
        persona_name: 'Friendly',
      }),
      4,
    );
    expect(chips).toEqual([
      { count: 2, label: 'tools' },
      { count: 1, label: 'skill' },
      { count: 3, label: 'knowledge' },
      { count: 1, label: 'rule' },
      { count: 1, label: 'persona' },
      { count: 4, label: 'workflows' },
    ]);
  });

  it('decides singular vs plural at the boundary of 1', () => {
    expect(agentCapabilityChips(makeAgent({ tool_ids: ['t1'] }))).toEqual([
      { count: 1, label: 'tool' },
    ]);
    expect(agentCapabilityChips(makeAgent({ tool_ids: ['t1', 't2'] }))).toEqual([
      { count: 2, label: 'tools' },
    ]);
    expect(
      agentCapabilityChips(makeAgent(), 1).find((c) => c.label.startsWith('workflow')),
    ).toEqual({ count: 1, label: 'workflow' });
    expect(
      agentCapabilityChips(makeAgent(), 9).find((c) => c.label.startsWith('workflow')),
    ).toEqual({ count: 9, label: 'workflows' });
  });

  it('shows the persona chip only when persona_name is set', () => {
    expect(agentCapabilityChips(makeAgent({ persona_id: 'p1', persona_name: null }))).toEqual([]);
    expect(agentCapabilityChips(makeAgent({ persona_id: 'p1', persona_name: 'Blunt' }))).toEqual([
      { count: 1, label: 'persona' },
    ]);
  });

  it('omits the workflows chip when no rollup count is passed', () => {
    expect(agentCapabilityChips(makeAgent())).toEqual([]);
    expect(agentCapabilityChips(makeAgent(), 0)).toEqual([]);
  });
});

describe('agentAttentionTone', () => {
  it('is neutral with nothing attached', () => {
    expect(agentAttentionTone(makeAgent())).toBe('neutral');
  });

  it('warns on a suspended tool', () => {
    const agent = makeAgent({ tools: [makeTool({ review_status: 'suspended' })] });
    expect(agentAttentionTone(agent)).toBe('warn');
  });

  it('warns on a tool pending review', () => {
    const agent = makeAgent({ tools: [makeTool({ review_status: 'pending_review' })] });
    expect(agentAttentionTone(agent)).toBe('warn');
  });

  it('warns on a quarantined skill', () => {
    const agent = makeAgent({ skills: [makeSkill({ scan_status: 'quarantined' })] });
    expect(agentAttentionTone(agent)).toBe('warn');
  });

  it('does not warn on an approved tool or a clean skill', () => {
    const agent = makeAgent({
      tools: [makeTool({ review_status: 'approved' })],
      skills: [makeSkill({ scan_status: 'clean' })],
    });
    expect(agentAttentionTone(agent)).toBe('neutral');
  });

  it('does not warn on a merely side-effecting, non-suspended tool', () => {
    const agent = makeAgent({
      tools: [makeTool({ side_effecting: true, review_status: 'approved' })],
    });
    expect(agentAttentionTone(agent)).toBe('neutral');
  });
});
