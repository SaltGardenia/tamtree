import { describe, expect, it } from 'vitest';

import type { StudioRun } from '../../lib/api/flows';
import { turnFacts } from './turn-facts';

const run = (overrides: Partial<StudioRun> = {}): StudioRun => ({
  id: 'run-1',
  flow_id: 'crew-1',
  flow_version: 1,
  status: 'succeeded',
  error: null,
  created_at: '2026-11-15T10:00:00',
  started_at: '2026-11-15T10:00:00',
  completed_at: '2026-11-15T10:00:04.100',
  flow_name: 'Support Crew',
  trigger_type: 'chat',
  step_count: 5,
  tokens_in: 1200,
  tokens_out: 34,
  total_cost_usd: 0,
  trust_status: 'clean',
  trace_id: '0'.repeat(32),
  output_ref: null,
  ...overrides,
});

const strip = { members: ['Researcher', 'Writer'], tools: [], checksActed: 2, checksErrored: 0 };

describe('turnFacts', () => {
  it('says who was asked, the work, the tokens, the time and the checks, in that order', () => {
    expect(turnFacts(run(), strip).map((fact) => fact.text)).toEqual([
      'Asked Researcher, Writer',
      '5 steps',
      '1,234 tokens',
      '4.1 s',
      '2 checks',
    ]);
  });

  it('leaves out what the turn has nothing to say about, rather than showing zero', () => {
    const facts = turnFacts(run({ step_count: 0, tokens_in: 0, tokens_out: 0 }), {
      ...strip,
      members: [],
      checksActed: 0,
    });
    expect(facts.map((fact) => fact.key)).toEqual(['time']);
  });

  it('waits for the trace before naming members or checks', () => {
    expect(turnFacts(run(), null).map((fact) => fact.key)).toEqual(['steps', 'tokens', 'time']);
  });

  it('says how many checks could not run', () => {
    const facts = turnFacts(run(), { ...strip, checksActed: 1, checksErrored: 1 });
    expect(facts.at(-1)?.text).toBe('2 checks · 1 couldn’t run');
  });

  it('gives a moving turn no tokens or time yet: they are rolled up when it ends', () => {
    const facts = turnFacts(run({ status: 'running', completed_at: null }), null);
    expect(facts.map((fact) => fact.text)).toEqual(['5 steps']);
  });

  it('counts one step and one token in the singular', () => {
    const facts = turnFacts(run({ step_count: 1, tokens_in: 1, tokens_out: 0 }), null);
    expect(facts.slice(0, 2).map((fact) => fact.text)).toEqual(['1 step', '1 token']);
  });
});
