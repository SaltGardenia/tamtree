import { describe, expect, it } from 'vitest';

import { HIDDEN_FROM_PALETTE, searchParamsFeedingModel } from './knowledge-shape';

const agent = { name: 'tamtree.agent_step', kind: 'action' as const };
const slack = { name: 'tamtree-nodes.slack', kind: 'action' as const };

describe('knowledge-chat shape (5.7)', () => {
  it('a search feeding a model hands it one item', () => {
    expect(
      searchParamsFeedingModel({ type: 'tamtree.knowledge_search', params: { output: 'items', k: 5 } }, agent),
    ).toEqual({ output: 'single', k: 5 });
    expect(searchParamsFeedingModel({ type: 'tamtree.retrieve', params: {} }, agent)).toEqual({
      output: 'chunks_on_item',
    });
  });

  it('leaves a shape the author chose, and a step that is not a model', () => {
    expect(
      searchParamsFeedingModel({ type: 'tamtree.retrieve', params: { output: 'chunks_on_item' } }, agent),
    ).toBeNull();
    expect(searchParamsFeedingModel({ type: 'tamtree.knowledge_search', params: {} }, slack)).toBeNull();
    expect(searchParamsFeedingModel({ type: 'tamtree.llm_chat', params: {} }, agent)).toBeNull();
  });

  it('hides the low-level steps from the add-step dialog', () => {
    expect([...HIDDEN_FROM_PALETTE].sort()).toEqual(['tamtree.embed', 'tamtree.retrieve']);
  });
});
