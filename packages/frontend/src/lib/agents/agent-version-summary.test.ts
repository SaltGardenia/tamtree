import { describe, expect, it } from 'vitest';

import { deriveChangeSummary } from './agent-version-summary';
import type { AgentVersionSummary } from '../api/agents';

function makeSummary(overrides: Partial<AgentVersionSummary> = {}): AgentVersionSummary {
  return {
    version: 1,
    created_at: '2026-07-01T00:00:00Z',
    instructions_preview: 'Be helpful.',
    model_profile_name: 'GPT-5',
    persona_name: null,
    memory_mode: 'long_term',
    model_tier: null,
    tool_count: 0,
    skill_count: 0,
    knowledge_count: 0,
    ...overrides,
  };
}

describe('deriveChangeSummary', () => {
  it('labels the oldest row as the initial version, not a diff', () => {
    expect(deriveChangeSummary(makeSummary({ version: 1 }), undefined)).toBe('Initial version');
  });

  it('names the one dimension that changed', () => {
    const previous = makeSummary({ version: 1 });
    const current = makeSummary({ version: 2, model_profile_name: 'Claude' });
    expect(deriveChangeSummary(current, previous)).toBe('model changed');
  });

  it('names each trackable dimension correctly', () => {
    const previous = makeSummary({ version: 1 });
    expect(
      deriveChangeSummary(makeSummary({ version: 2, persona_name: 'Support' }), previous),
    ).toBe('persona changed');
    expect(
      deriveChangeSummary(makeSummary({ version: 2, memory_mode: 'summary' }), previous),
    ).toBe('memory changed');
    expect(deriveChangeSummary(makeSummary({ version: 2, model_tier: 'fast' }), previous)).toBe(
      'model collection changed',
    );
    expect(deriveChangeSummary(makeSummary({ version: 2, tool_count: 1 }), previous)).toBe(
      'tools changed',
    );
    expect(deriveChangeSummary(makeSummary({ version: 2, skill_count: 1 }), previous)).toBe(
      'skills changed',
    );
    expect(deriveChangeSummary(makeSummary({ version: 2, knowledge_count: 1 }), previous)).toBe(
      'knowledge changed',
    );
    expect(
      deriveChangeSummary(
        makeSummary({ version: 2, instructions_preview: 'Something else.' }),
        previous,
      ),
    ).toBe('instructions changed');
  });

  it('collapses more than one changed dimension to "Multiple changes"', () => {
    const previous = makeSummary({ version: 1 });
    const current = makeSummary({
      version: 2,
      model_profile_name: 'Claude',
      tool_count: 3,
    });
    expect(deriveChangeSummary(current, previous)).toBe('Multiple changes');
  });

  it('falls back honestly when nothing summary-visible changed', () => {
    // e.g. only policy_ids/allow_general_subagents changed — not represented
    // in the summary shape at all, so the diff sees nothing.
    const previous = makeSummary({ version: 1 });
    const current = makeSummary({ version: 2 });
    expect(deriveChangeSummary(current, previous)).toBe('Other settings changed');
  });
});
