/**
 * Pure, tested derived values for the agents listing card — no
 * JSX, so the branching (zero-suppression, singular/plural, attention) is
 * unit-testable without mounting anything.
 */

import type { Agent } from '../api/agents';

export interface AgentCapabilityChip {
  count: number;
  label: string;
  tone?: 'warn';
}

function plural(count: number, singular: string, pluralForm = `${singular}s`): string {
  return count === 1 ? singular : pluralForm;
}

/**
 * Chips in display order, omitting any that would read as zero. The last
 * chip ("in N workflows") only appears when a rollup entry is passed —
 * `referenced_by_flows` lives on `AgentRollupEntry`, not `Agent`,
 * so callers without rollup data (yet) simply get the first five chips.
 */
export function agentCapabilityChips(agent: Agent, referencedByFlows?: number): AgentCapabilityChip[] {
  const chips: AgentCapabilityChip[] = [];

  if (agent.tool_ids.length > 0) {
    chips.push({ count: agent.tool_ids.length, label: plural(agent.tool_ids.length, 'tool') });
  }
  if (agent.skill_version_ids.length > 0) {
    chips.push({
      count: agent.skill_version_ids.length,
      label: plural(agent.skill_version_ids.length, 'skill'),
    });
  }
  if (agent.knowledge_base_ids.length > 0) {
    chips.push({ count: agent.knowledge_base_ids.length, label: 'knowledge' });
  }
  if (agent.policy_ids.length > 0) {
    chips.push({ count: agent.policy_ids.length, label: plural(agent.policy_ids.length, 'rule') });
  }
  if (agent.persona_name) {
    chips.push({ count: 1, label: 'persona' });
  }
  if (referencedByFlows) {
    chips.push({
      count: referencedByFlows,
      label: plural(referencedByFlows, 'workflow'),
    });
  }

  return chips;
}

/**
 * `warning` iff something *true* needs attention (colour earns its
 * meaning by being rare) — a tool whose `review_status` needs review or is
 * suspended, or a quarantined skill. Enum values read from
 * `attachment-items.ts`'s `toolBadge`/`skillBadge` (lines 60-72) — not
 * invented here.
 */
export function agentAttentionTone(agent: Agent): 'neutral' | 'warn' {
  const toolNeedsAttention = agent.tools.some(
    (t) => t.review_status === 'suspended' || t.review_status === 'pending_review',
  );
  const skillQuarantined = agent.skills.some((s) => s.scan_status === 'quarantined');
  return toolNeedsAttention || skillQuarantined ? 'warn' : 'neutral';
}
