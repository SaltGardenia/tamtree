import { describe, expect, it } from 'vitest';

import { listPipeline } from './list-pipeline';

interface Row {
  id: string;
  name: string;
  live: boolean;
}

const ROWS: Row[] = [
  { id: 'a', name: 'Alpha', live: true },
  { id: 'b', name: 'Bravo', live: false },
  { id: 'c', name: 'Charlie', live: true },
  { id: 'd', name: 'Delta', live: false },
  { id: 'e', name: 'Echo', live: true },
];

const byName = (a: Row, b: Row) => a.name.localeCompare(b.name);
const all = () => true;
const run = (options: Partial<Parameters<typeof listPipeline<Row>>[1]> = {}) =>
  listPipeline(ROWS, {
    id: (r) => r.id,
    match: all,
    compare: byName,
    pinned: new Set<string>(),
    page: 1,
    pageSize: 10,
    ...options,
  });

describe('listPipeline', () => {
  it('filters, sorts and reports the total', () => {
    const result = run({ match: (r) => r.live });
    expect(result.visible.map((r) => r.id)).toEqual(['a', 'c', 'e']);
    expect(result.total).toBe(3);
    expect(result.pageCount).toBe(1);
  });

  /* Pinning reorders within the current sort, never instead of it: partition,
     sort each half, concatenate. Each half stays in the caller's order. */
  it('floats pins above the rest without disturbing either half’s order', () => {
    const result = run({ pinned: new Set(['d', 'b']) });
    expect(result.visible.map((r) => r.id)).toEqual(['b', 'd', 'a', 'c', 'e']);
  });

  it('pinning changes order, never membership', () => {
    const result = run({ match: (r) => r.live, pinned: new Set(['b']) });
    expect(result.visible.map((r) => r.id)).toEqual(['a', 'c', 'e']);
  });

  it('slices to the requested page', () => {
    const result = run({ page: 2, pageSize: 2 });
    expect(result.pageRows.map((r) => r.id)).toEqual(['c', 'd']);
    expect(result.pageCount).toBe(3);
    expect(result.page).toBe(2);
  });

  /* The defect this exists to prevent: a filter shrinks the set under the page
     you are standing on, and an unclamped page renders an empty panel over a
     non-empty list. */
  it('clamps a page that a filter has shrunk out of range, and returns it', () => {
    const result = run({ match: (r) => r.live, page: 4, pageSize: 2 });
    expect(result.page).toBe(2);
    expect(result.pageRows.map((r) => r.id)).toEqual(['e']);
  });

  it('reports an empty result without a zeroth page', () => {
    const result = run({ match: () => false, page: 3 });
    expect(result.visible).toEqual([]);
    expect(result.total).toBe(0);
    expect(result.page).toBe(1);
    expect(result.pageRows).toEqual([]);
  });

  it('does not mutate the input array', () => {
    const before = ROWS.map((r) => r.id);
    run({ pinned: new Set(['e']) });
    expect(ROWS.map((r) => r.id)).toEqual(before);
  });
});
