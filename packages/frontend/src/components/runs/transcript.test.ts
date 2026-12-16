import { describe, expect, it } from 'vitest';

import type { RunEventOut } from '../../lib/api/flows';
import { turnTree } from './step-tree';
import { conversationMarkdown, type TranscriptTurn } from './transcript';

const event = (overrides: Partial<RunEventOut> & { event: string }): RunEventOut => ({
  seq: 1,
  member: null,
  iteration: 1,
  step_id: 'crew',
  created_at: '2026-11-14T10:00:00Z',
  payload: {},
  ...overrides,
});

const turn = (overrides: Partial<TranscriptTurn>): TranscriptTurn => ({
  id: 'run-1',
  number: 1,
  status: 'succeeded',
  createdAt: '2026-11-14T10:00:00Z',
  tree: turnTree([]),
  answer: null,
  failure: null,
  tookMs: null,
  tokens: 0,
  ...overrides,
});

describe('conversationMarkdown', () => {
  it('writes each turn’s message, reply and strip facts', () => {
    const md = conversationMarkdown(
      'conv-1',
      [
        turn({
          tree: turnTree([
            event({ event: 'human_message', seq: 1, step_id: null, payload: { content: 'Which novel?' } }),
            event({ event: 'act', seq: 2, payload: { act_type: 'delegate', target: 'Fact Checker', call_id: 'k' } }),
            event({ event: 'act', seq: 3, member: 'Fact Checker', payload: { act_type: 'tool', target: 'web_fetch', call_id: 'c', delegation_id: 'k' } }),
            event({ event: 'observe', seq: 4, member: 'Fact Checker', payload: { call_id: 'c', delegation_id: 'k' } }),
            event({ event: 'observe', seq: 5, member: 'Fact Checker', payload: { summary: 'Moby-Dick.', call_id: 'k' } }),
            event({ event: 'think', seq: 6, payload: { said: true, summary: 'It is Moby-Dick.\n\n# Chapter 1' } }),
          ]),
          tookMs: 6000,
          tokens: 16700,
        }),
        turn({
          id: 'run-2',
          number: 2,
          status: 'failed',
          tree: turnTree([event({ event: 'human_message', seq: 1, step_id: null, payload: { content: 'And the author?' } })]),
          failure: 'The model provider timed out.',
        }),
      ],
      new Date('2026-11-14T12:00:00Z'),
    );
    expect(md).toContain('# Conversation conv-1\n\n2 turns · downloaded 2026-11-14T12:00:00.000Z');
    expect(md).toContain('## Turn 1\n\nrun `run-1` · succeeded · 2026-11-14T10:00:00Z');
    expect(md).toContain('**Person**\n\n> Which novel?');
    // A reply's own heading stays quoted inside the turn.
    expect(md).toContain('**Crew**\n\n> It is Moby-Dick.\n>\n> # Chapter 1');
    expect(md).toContain('_asked Fact Checker · tools web_fetch · 6.0 s · 17k tokens_');
    expect(md).toContain('## Turn 2');
    expect(md).toContain('**Failed**\n\n> The model provider timed out.');
  });

  it('falls back to the run’s answer and says when nothing was recorded', () => {
    const md = conversationMarkdown('conv-1', [turn({ answer: 'From the output.' })]);
    expect(md).toContain('1 turn ·');
    expect(md).toContain('_What was asked wasn’t recorded._');
    expect(md).toContain('> From the output.');
  });
});
