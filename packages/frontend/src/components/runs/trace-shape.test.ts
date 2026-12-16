import { describe, expect, it } from 'vitest';

import type { RunEventOut } from '../../lib/api/flows';
import {
  groupChecks,
  pairToolCalls,
  readToolResult,
  shortUrl,
  toolCallsOf,
  unescapeJson,
} from './trace-shape';

const event = (seq: number, kind: string, payload: Record<string, unknown>, member: string | null = null) =>
  ({ seq, event: kind, member, iteration: 1, step_id: 'crew', created_at: '', payload }) as RunEventOut;

describe('readToolResult', () => {
  it('reads the address, status and title a reader scans for', () => {
    const view = readToolResult(
      '{"output": {"url": "https://www.gov.uk/news/x", "status": 404, "title": "Page not found"}}',
    );
    expect(view).toMatchObject({
      url: 'https://www.gov.uk/news/x',
      status: 404,
      title: 'Page not found',
      outcome: 'failed',
      cut: false,
    });
  });

  it('undoes escapes in a summary the worker cut, where JSON.parse cannot', () => {
    const cut = `{"output": {"text": "We\\u2019d like\\nto set ${'y'.repeat(480)}`.slice(0, 499) + '…';
    const view = readToolResult(cut);
    expect(view.cut).toBe(true);
    expect(view.body).toContain('We’d like\nto set');
  });

  it('leaves plain text alone, and counts an error key as a failure', () => {
    expect(readToolResult('Order #4021, $120.').body).toBe('Order #4021, $120.');
    expect(readToolResult('{"error": "timed out"}').outcome).toBe('failed');
  });

  it('trims an address to what identifies it', () => {
    expect(shortUrl('https://www.example.com/a/b/')).toBe('example.com/a/b');
    expect(unescapeJson('a\\"b\\\\c')).toBe('a"b\\c');
  });
});

describe('pairToolCalls', () => {
  const pair = (events: RunEventOut[]) =>
    pairToolCalls(
      events,
      (item) => item,
      (call) => ({ ...call.act, event: 'tool', payload: { result: call.result?.seq ?? null } }) as RunEventOut,
    );

  it('folds each result into its call, whatever lies between', () => {
    const out = pair([
      event(1, 'act', { act_type: 'tool', target: 'f', call_id: 'a' }),
      event(2, 'act', { act_type: 'tool', target: 'f', call_id: 'b' }),
      event(3, 'think', { summary: 'waiting' }),
      event(4, 'observe', { summary: 'B', call_id: 'b' }),
      event(5, 'observe', { summary: 'A', call_id: 'a' }),
    ]);
    expect(out.map((item) => [item.event, item.payload.result ?? null])).toEqual([
      ['tool', 5],
      ['tool', 4],
      ['think', null],
    ]);
  });

  it('leaves a delegation and a result without its call where they are', () => {
    const out = pair([
      event(1, 'act', { act_type: 'delegate', target: 'm', call_id: 'd' }),
      event(2, 'observe', { summary: 'returned', call_id: 'd' }),
      event(3, 'observe', { summary: 'orphan', call_id: 'x' }),
    ]);
    expect(out.map((item) => item.event)).toEqual(['act', 'observe', 'observe']);
  });
});

describe('groupChecks', () => {
  it('groups by check, outcome and member, in first-fired order', () => {
    const check = (seq: number, rule: string, member: string | null) =>
      event(seq, 'guardrail', { rule, action: 'redact' }, member);
    const groups = groupChecks([check(1, 'pii', 'a'), check(2, 'pii', 'b'), check(3, 'pii', 'a')]);
    expect(groups.map((group) => group.map((item) => item.seq))).toEqual([[1, 3], [2]]);
  });
});

describe('toolCallsOf', () => {
  it('reads each call’s name and lays its arguments out', () => {
    const calls = toolCallsOf({
      role: 'assistant',
      content: '',
      tool_calls: [{ id: 'c1', type: 'function', function: { name: 'geocode', arguments: '{"city":"Colombo"}' } }],
    });
    expect(calls).toEqual([{ id: 'c1', name: 'geocode', args: '{\n  "city": "Colombo"\n}' }]);
  });

  it('reads arguments that arrive parsed, and leaves empty ones out', () => {
    const calls = toolCallsOf({
      tool_calls: [
        { id: 'a', function: { name: 'one', arguments: { n: 1 } } },
        { id: 'b', function: { name: 'two', arguments: '{}' } },
      ],
    });
    expect(calls.map((call) => call.args)).toEqual(['{\n  "n": 1\n}', '']);
  });

  it('is nothing for a message without calls, or a call without a name', () => {
    expect(toolCallsOf({ role: 'user', content: 'hi' })).toEqual([]);
    expect(toolCallsOf({ tool_calls: [{ id: 'x', function: {} }, null] })).toEqual([]);
  });
});
