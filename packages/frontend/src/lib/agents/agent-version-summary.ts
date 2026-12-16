/**
 * The history panel's "v6 · 2 h ago · model changed" row label.
 * The versions list only ever gives us adjacent summaries, not a full diff of
 * every `_VERSION_FIELDS` member (`policy_ids`/`allow_general_subagents`
 * have no summary-level counterpart) — so this is a best-effort label over
 * what the summary *can* see, not a claim of exhaustive change detection.
 * Pure and React-free so it is unit-testable without mounting.
 */

import type { AgentVersionSummary } from '../api/agents';

const DIMENSIONS: ReadonlyArray<{ key: keyof AgentVersionSummary; label: string }> = [
  { key: 'instructions_preview', label: 'instructions' },
  { key: 'model_profile_name', label: 'model' },
  { key: 'persona_name', label: 'persona' },
  { key: 'memory_mode', label: 'memory' },
  { key: 'model_tier', label: 'model collection' },
  { key: 'tool_count', label: 'tools' },
  { key: 'skill_count', label: 'skills' },
  { key: 'knowledge_count', label: 'knowledge' },
];

export function deriveChangeSummary(
  current: AgentVersionSummary,
  previous: AgentVersionSummary | undefined,
): string {
  if (!previous) return 'Initial version';
  const changed = DIMENSIONS.filter((d) => current[d.key] !== previous[d.key]).map(
    (d) => d.label,
  );
  if (changed.length === 0) return 'Other settings changed';
  if (changed.length === 1) return `${changed[0]} changed`;
  return 'Multiple changes';
}
