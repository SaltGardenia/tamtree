import { describe, expect, it } from 'vitest';

import { parseTestInput, sampleFromSchema } from './test-input';

describe('parseTestInput', () => {
  it('reads a JSON object as the payload', () => {
    expect(parseTestInput('{"topic": "the water cycle"}')).toEqual({
      ok: true,
      value: { topic: 'the water cycle' },
    });
  });

  it('treats empty text as no payload rather than an error', () => {
    expect(parseTestInput('   ')).toEqual({ ok: true, value: undefined });
  });

  it('names broken JSON instead of sending it', () => {
    const parsed = parseTestInput('{"topic":');
    expect(parsed.ok).toBe(false);
  });

  it.each([
    ['a list', '[{"topic": "x"}]'],
    ['a string', '"topic"'],
    ['null', 'null'],
  ])('refuses %s — the payload is one object', (_label, text) => {
    const parsed = parseTestInput(text);
    expect(parsed.ok).toBe(false);
    if (!parsed.ok) expect(parsed.problem).toMatch(/JSON object/i);
  });
});

describe('sampleFromSchema', () => {
  it('builds a skeleton from the declared fields, typed', () => {
    const sample = sampleFromSchema({
      type: 'object',
      properties: { topic: { type: 'string' }, scenes: { type: 'integer' }, loud: { type: 'boolean' } },
    });
    expect(JSON.parse(sample)).toEqual({ topic: '', scenes: 0, loud: false });
  });

  it('falls back to a generic example with no schema', () => {
    expect(JSON.parse(sampleFromSchema(undefined))).toEqual({ example: 'value' });
  });
});
