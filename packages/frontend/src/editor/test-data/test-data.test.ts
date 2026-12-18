import { describe, expect, it } from 'vitest';

import {
  FIXTURE_MAX_BYTES,
  fixtureBytes,
  oversize,
  parseTestData,
  testDataFieldCount,
  testDataItemsDropped,
  testDataToText,
  testRunInput,
  triggerFixture,
} from './test-data';
import type { FlowDefinition, NodeManifest } from '../types';

const manifest = (name: string, kind: NodeManifest['kind']): NodeManifest => ({
  name,
  display_name: name,
  description: '',
  category: 'Core',
  kind,
  inputs: [],
  outputs: [],
  params: [],
});

const manifests = new Map<string, NodeManifest>([
  ['tamtree.manual_trigger', manifest('tamtree.manual_trigger', 'trigger')],
  ['tamtree.set', manifest('tamtree.set', 'action')],
]);

const definition = (pinned?: FlowDefinition['pinned_data']): FlowDefinition =>
  ({
    flow_type: 'pipeline',
    nodes: [
      { id: 'start', type: 'tamtree.manual_trigger', params: {}, position: [0, 0] },
      { id: 'greet', type: 'tamtree.set', params: {}, position: [1, 0] },
    ],
    connections: [],
    ...(pinned ? { pinned_data: pinned } : {}),
  }) as unknown as FlowDefinition;

describe('parseTestData', () => {
  it('reads one JSON object as one item', () => {
    expect(parseTestData('{"topic": "the water cycle"}')).toEqual({
      ok: true,
      items: [{ json: { topic: 'the water cycle' } }],
    });
  });

  it('treats empty text as "run with no data" rather than an error', () => {
    expect(parseTestData('   ')).toEqual({ ok: true, items: [] });
  });

  it('names broken JSON without losing what was typed', () => {
    const parsed = parseTestData('{"topic":');
    expect(parsed.ok).toBe(false);
    if (!parsed.ok) expect(parsed.problem).toMatch(/valid JSON/i);
  });

  it('refuses a top-level list, and says where several items come from instead', () => {
    // Hand entry stays one object. Item boundaries arrive as *data* — from
    // a previous run or a caught request — where nothing has to be guessed.
    const parsed = parseTestData('[{"topic": "x"}]');
    expect(parsed.ok).toBe(false);
    if (!parsed.ok) expect(parsed.problem).toMatch(/previous run/i);
  });

  it.each([
    ['a string', '"topic"'],
    ['null', 'null'],
    ['a number', '3'],
  ])('refuses %s — a payload is an object', (_label, text) => {
    expect(parseTestData(text).ok).toBe(false);
  });
});

describe('testDataToText', () => {
  it('round-trips one item as the object the author typed', () => {
    const text = testDataToText([{ json: { topic: 'erosion' } }]);
    expect(text).toBe('{\n  "topic": "erosion"\n}');
    expect(parseTestData(text)).toEqual({ ok: true, items: [{ json: { topic: 'erosion' } }] });
  });

  it('shows several items as a list, which hand entry then refuses to re-save', () => {
    const text = testDataToText([{ json: { n: 1 } }, { json: { n: 2 } }]);
    expect(JSON.parse(text)).toEqual([{ n: 1 }, { n: 2 }]);
    expect(parseTestData(text).ok).toBe(false);
  });

  it('is empty for no fixture', () => {
    expect(testDataToText(undefined)).toBe('');
    expect(testDataToText([])).toBe('');
  });
});

describe('triggerFixture', () => {
  it('finds the trigger and the fixture pinned to it', () => {
    const fixture = triggerFixture(definition({ start: [{ json: { topic: 'erosion' } }] }), manifests);
    expect(fixture).toEqual({ nodeId: 'start', items: [{ json: { topic: 'erosion' } }] });
  });

  it('reports the trigger with no items when nothing is pinned to it', () => {
    expect(triggerFixture(definition(), manifests)).toEqual({ nodeId: 'start', items: [] });
  });

  it('ignores a pin on a step that is not the trigger', () => {
    const fixture = triggerFixture(definition({ greet: [{ json: { n: 1 } }] }), manifests);
    expect(fixture?.items).toEqual([]);
  });

  it('is undefined for a flow with no trigger at all', () => {
    expect(triggerFixture(null, manifests)).toBeUndefined();
  });
});

describe('testRunInput', () => {
  it('sends the first item’s object', () => {
    expect(testRunInput([{ json: { topic: 'erosion' } }])).toEqual({ topic: 'erosion' });
  });

  it('sends nothing for no fixture, or one with no fields', () => {
    expect(testRunInput(undefined)).toBeUndefined();
    expect(testRunInput([])).toBeUndefined();
    expect(testRunInput([{ json: {} }])).toBeUndefined();
  });
});

describe('testDataItemsDropped / testDataFieldCount', () => {
  it('flags a fixture a run cannot carry whole', () => {
    expect(testDataItemsDropped([{ json: { n: 1 } }])).toBe(false);
    expect(testDataItemsDropped([{ json: { n: 1 } }, { json: { n: 2 } }])).toBe(true);
  });

  it('counts the first item’s fields', () => {
    expect(testDataFieldCount([{ json: { a: 1, b: 2 } }])).toBe(2);
    expect(testDataFieldCount(undefined)).toBe(0);
  });
});

describe('the fixture size cap', () => {
  /** Comfortably over 256KB once encoded. */
  const huge = { blob: 'x'.repeat(FIXTURE_MAX_BYTES + 1) };

  it('refuses an oversized payload whole rather than storing half of it', () => {
    // `runstore.py`'s rule, not its number: slicing encoded JSON at a byte
    // boundary stores a broken object.
    const parsed = parseTestData(JSON.stringify(huge));
    expect(parsed.ok).toBe(false);
    if (!parsed.ok) expect(parsed.problem).toMatch(/capped at 256KB/);
  });

  it('applies to payloads that never went through the parser', () => {
    expect(oversize([{ json: huge }])?.problem).toMatch(/capped at 256KB/);
    expect(oversize([{ json: { topic: 'erosion' } }])).toBeUndefined();
  });

  it('measures the payload, not the wrapper', () => {
    expect(fixtureBytes([{ json: { a: 1 } }])).toBe(JSON.stringify([{ a: 1 }]).length);
  });
});
