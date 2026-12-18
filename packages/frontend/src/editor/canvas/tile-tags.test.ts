import { describe, expect, it } from 'vitest';

import { MAX_TAGS, TAGGED_TYPES, splitTags, tileTags } from './tile-tags';

const node = (type: string, params: Record<string, unknown> = {}) => ({ type, params });

describe('tileTags', () => {
  it('reads plain params into tags', () => {
    expect(tileTags(node('tamtree.loop', { mode: 'batch', batch_size: 50 }))).toEqual([
      'batch',
      'batch 50',
    ]);
    expect(tileTags(node('tamtree.http_request', { method: 'delete' }))).toEqual(['DELETE']);
    expect(tileTags(node('tamtree.slack_post_message', { channel: 'alerts' }))).toEqual(['#alerts']);
  });

  it('does not double a channel that already has its hash', () => {
    expect(tileTags(node('tamtree.slack_post_message', { channel: '#alerts' }))).toEqual(['#alerts']);
  });

  /* Rule 2: a param holding a `{{ … }}` reference has no value until the run.
     Printing the template turns a legible chip into noise, and printing
     nothing is honest. */
  it('renders no tag for an expression', () => {
    expect(tileTags(node('tamtree.slack_post_message', { channel: '{{ $json.channel }}' }))).toEqual(
      [],
    );
    expect(
      tileTags(node('tamtree.loop', { mode: '{{ $json.mode }}', batch_size: 10 })),
    ).toEqual([]);
  });

  it('ignores blanks, non-scalars and non-finite numbers', () => {
    expect(tileTags(node('tamtree.split_out', { field: '   ' }))).toEqual([]);
    expect(tileTags(node('tamtree.aggregate', { mode: { nested: true } }))).toEqual([]);
    expect(tileTags(node('tamtree.retrieve', { top_k: Number.NaN }))).toEqual([]);
  });

  /* Rule 1: no reader means no tags. Most steps have nothing worth saying on
     the tile, and that is the correct answer rather than a gap to fill. */
  it('gives an untagged type nothing', () => {
    expect(tileTags(node('tamtree.set', { fields: '{}' }))).toEqual([]);
    expect(tileTags(node('some.plugin.node', { anything: 'here' }))).toEqual([]);
  });

  it('drops a tag whose gating param says it does not apply', () => {
    // `batch_size` is only meaningful in batch mode; a while-loop carrying a
    // leftover batch size must not advertise it.
    expect(tileTags(node('tamtree.loop', { mode: 'while', batch_size: 50 }))).toEqual(['while']);
  });

  it('de-duplicates', () => {
    expect(tileTags(node('tamtree.check', { detector: 'pii', on_fail: 'pii' }))).toEqual(['pii']);
  });

  it('truncates a long free-text value', () => {
    const tag = tileTags(node('tamtree.split_out', { field: 'a'.repeat(60) }))[0];
    expect(tag.length).toBeLessThanOrEqual(18);
    expect(tag.endsWith('…')).toBe(true);
  });

  it('reads booleans only where they mean something', () => {
    expect(tileTags(node('tamtree.agent_step', { dry_run: true }))).toEqual(['dry run']);
    expect(tileTags(node('tamtree.agent_step', { dry_run: false }))).toEqual([]);
  });

  it('covers a documented set of types', () => {
    // Reported, not pinned to a count: this list is meant to grow.
    expect(TAGGED_TYPES.length).toBeGreaterThan(10);
    for (const type of TAGGED_TYPES) expect(type.startsWith('tamtree.')).toBe(true);
  });
});

describe('splitTags', () => {
  /* Rule 3: uncapped tags let one busy node outgrow its neighbours and the
     layered layout stops reading as columns. */
  it('shows at most MAX_TAGS and collapses the rest', () => {
    const { shown, overflow } = splitTags(['a', 'b', 'c', 'd', 'e']);
    expect(shown).toEqual(['a', 'b']);
    expect(shown).toHaveLength(MAX_TAGS);
    expect(overflow).toEqual(['c', 'd', 'e']);
  });

  it('collapses nothing when it fits', () => {
    expect(splitTags(['a']).overflow).toEqual([]);
    expect(splitTags([]).shown).toEqual([]);
  });
});
