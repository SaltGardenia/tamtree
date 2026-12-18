import { describe, expect, it } from 'vitest';

import type { ChatItem } from '../editor/run/run';
import { adviceFor, pullErrorCard } from './errors';

const failed = (id: string, errorCode?: string): ChatItem => ({
  id,
  seq: 1,
  type: 'banner',
  status: 'failed',
  message: 'OpenRouter refused model profile “x”: API key expired.',
  ...(errorCode ? { errorCode } : {}),
});
const user = (id: string): ChatItem => ({ id, seq: 1, type: 'user', content: 'hi' });

describe('adviceFor', () => {
  it('sends a refused key to Models and a budget to Budgets', () => {
    expect(adviceFor('resource.model_access_denied')?.action?.to).toBe('/models');
    expect(adviceFor('workflow.cost_limit')?.action?.to).toBe('/budgets');
    expect(adviceFor('platform.worker_misconfigured')?.action).toBeUndefined();
  });

  it('has nothing to say about an unknown code', () => {
    expect(adviceFor('workflow.step_failed')).toBeNull();
    expect(adviceFor(undefined)).toBeNull();
  });
});

describe('pullErrorCard', () => {
  it('shows one card for repeated failures, not a red bubble each', () => {
    const items = [
      user('u1'),
      failed('b1', 'resource.model_access_denied'),
      user('u2'),
      failed('b2', 'resource.model_access_denied'),
    ];
    const { items: rest, card } = pullErrorCard(items);
    expect(rest.map((i) => i.id)).toEqual(['u1', 'u2']);
    expect(card?.advice.action?.label).toBe('Open Models');
  });

  it('drops the card once a later turn works', () => {
    const items = [failed('b1', 'resource.model_access_denied'), user('u2')];
    expect(pullErrorCard(items).card).toBeNull();
  });

  it('leaves an unclassified failure as the plain banner', () => {
    const items = [user('u1'), failed('b1', 'workflow.step_failed')];
    const { items: rest, card } = pullErrorCard(items);
    expect(rest).toHaveLength(2);
    expect(card).toBeNull();
  });
});
