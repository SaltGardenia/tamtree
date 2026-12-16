import { describe, expect, it } from 'vitest';

import { effectiveParams, pinDrift, pinNote, replayedRecord, restoredParams } from './case-pins';
import type { NodeManifest } from '../types';

const MANIFEST = {
  params: [
    { name: 'code', type: 'string' },
    { name: 'language', type: 'string', default: 'python' },
    { name: 'timeout_s', type: 'number', default: null },
  ],
} as unknown as NodeManifest;

/* A pin's record against the draft, compared each render. */
describe('case pins', () => {
  it('reads a record only while the pin replays', () => {
    expect(replayedRecord({ port: 'main', items: [], recorded: { params: { code: 'a' } } })).toEqual({ code: 'a' });
    expect(
      replayedRecord({ port: 'main', items: [], recorded: { params: { code: 'a' } }, replay: false }),
    ).toBeNull();
    expect(replayedRecord({ port: 'main', items: [] })).toBeNull();
    expect(replayedRecord(undefined)).toBeNull();
  });

  it('compares settings as they run: unset reads as its default', () => {
    expect(effectiveParams(MANIFEST, { code: 'a' })).toEqual({ language: 'python', code: 'a' });
    expect(pinDrift({ code: 'a', language: 'python' }, MANIFEST, { code: 'a' })).toEqual([]);
  });

  it('names each setting the draft has changed, whoever changed it', () => {
    const recorded = { code: 'total = 1 + 19', language: 'python', options: { a: 1, b: 2 } };
    expect(pinDrift(recorded, MANIFEST, { code: 'total = 1 + 20', options: { b: 2, a: 1 } })).toEqual(['code']);
    expect(pinDrift(recorded, MANIFEST, { code: 'total = 1 + 19', options: { a: 1, b: 2 }, extra: true })).toEqual([
      'extra',
    ]);
  });

  it('puts back only what differs', () => {
    const recorded = { code: 'old', language: 'python' };
    expect(restoredParams(recorded, MANIFEST, { code: 'new', extra: true })).toEqual({ code: 'old' });
  });

  it('says whether the workflow still has the recorded settings', () => {
    expect(pinNote('hhh', [])).toMatch(/pinned in “hhh”.*still has them/);
    expect(pinNote('hhh', ['code'])).toMatch(/1 setting differs in the workflow now \(code\)/);
    expect(pinNote('hhh', ['code', 'draft_reminder'])).toMatch(/2 settings differ/);
  });
});
