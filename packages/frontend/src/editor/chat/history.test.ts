import { describe, expect, it } from 'vitest';

import type { StudioConversation, StudioRun } from '../../lib/api/flows';
import { applyRunEvent } from '../run/run';
import { reopenConversation } from './history';

const turn = (id: string, status: string, tokensIn: number, tokensOut: number, cost: number) =>
  ({
    id,
    flow_id: 'flow-1',
    flow_version: 0,
    status,
    trigger_type: 'chat',
    tokens_in: tokensIn,
    tokens_out: tokensOut,
    total_cost_usd: cost,
  }) as unknown as StudioRun;

const conversation = (turns: StudioRun[], totals: [number, number, number]) =>
  ({
    conversation_id: 'conv-1',
    flow_id: 'flow-1',
    tokens_in: totals[0],
    tokens_out: totals[1],
    total_cost_usd: totals[2],
    turns,
    transcript: [],
  }) as unknown as StudioConversation;

describe('reopenConversation usage', () => {
  it('starts the footer at the whole chat’s spend', () => {
    const { progress } = reopenConversation(
      conversation([turn('run-1', 'succeeded', 900, 100, 0.2)], [900, 100, 0.2]),
    );
    expect(progress.usage).toEqual({ tokensIn: 900, tokensOut: 100, costUsd: 0.2 });
  });

  it('leaves the live turn’s spend to its stream, so it is not counted twice', () => {
    const { progress, liveRunId } = reopenConversation(
      conversation(
        [turn('run-1', 'succeeded', 900, 100, 0.2), turn('run-2', 'running', 50, 10, 0.05)],
        [950, 110, 0.25],
      ),
    );
    expect(liveRunId).toBe('run-2');
    expect(progress.usage).toEqual({ tokensIn: 900, tokensOut: 100, costUsd: 0.2 });
    // The replayed stream reports the live turn's running total on top.
    const after = applyRunEvent(progress, {
      event: 'usage',
      tokens_in: 60,
      tokens_out: 12,
      cost_usd: 0.06,
    });
    expect(after.usage?.tokensIn).toBe(960);
    expect(after.usage?.tokensOut).toBe(112);
    expect(after.usage?.costUsd).toBeCloseTo(0.26);
  });

  it('shows no footer for a chat that spent nothing', () => {
    const { progress } = reopenConversation(
      conversation([turn('run-1', 'succeeded', 0, 0, 0)], [0, 0, 0]),
    );
    expect(progress.usage).toBeNull();
  });
});
