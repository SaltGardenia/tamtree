import { describe, expect, it } from 'vitest';

import {
  clampPage,
  pageCountOf,
  pageRange,
  pageSlice,
  pageWindow,
} from './pagination';

describe('pageWindow', () => {
  it('lists every page when the set is short enough to fit', () => {
    expect(pageWindow(1, 7)).toEqual([1, 2, 3, 4, 5, 6, 7]);
    expect(pageWindow(4, 7)).toEqual([1, 2, 3, 4, 5, 6, 7]);
  });

  it('elides the tail near the start', () => {
    expect(pageWindow(1, 12)).toEqual([1, 2, 3, 4, 5, null, 12]);
  });

  it('elides the head near the end', () => {
    expect(pageWindow(12, 12)).toEqual([1, null, 8, 9, 10, 11, 12]);
  });

  it('elides both sides in the middle', () => {
    expect(pageWindow(6, 12)).toEqual([1, null, 5, 6, 7, null, 12]);
  });

  it('keeps one width across every page, so Next never moves', () => {
    const widths = new Set(
      Array.from({ length: 12 }, (_, i) => pageWindow(i + 1, 12).length),
    );
    expect(widths, 'window width changes as you page').toEqual(new Set([7]));
  });

  it('always includes the first and last page', () => {
    for (let page = 1; page <= 40; page += 1) {
      const window = pageWindow(page, 40);
      expect(window[0]).toBe(1);
      expect(window[window.length - 1]).toBe(40);
    }
  });

  it('always includes the current page', () => {
    for (let page = 1; page <= 40; page += 1) {
      expect(pageWindow(page, 40), `page ${page} missing from its own window`).toContain(
        page,
      );
    }
  });

  it('widens with span', () => {
    expect(pageWindow(10, 40, 2)).toEqual([1, null, 8, 9, 10, 11, 12, null, 40]);
  });

  it('returns nothing for an empty set', () => {
    expect(pageWindow(1, 0)).toEqual([]);
  });
});

describe('pageRange', () => {
  it('reports the 1-based inclusive range', () => {
    expect(pageRange(3, 20, 237)).toEqual({ from: 41, to: 60 });
  });

  it('clamps a short last page to the total', () => {
    expect(pageRange(12, 20, 237)).toEqual({ from: 221, to: 237 });
  });

  it('is zero-width on an empty set rather than claiming 1-0', () => {
    expect(pageRange(1, 20, 0)).toEqual({ from: 0, to: 0 });
  });
});

describe('pageCountOf', () => {
  it('rounds a partial page up', () => {
    expect(pageCountOf(237, 20)).toBe(12);
    expect(pageCountOf(240, 20)).toBe(12);
    expect(pageCountOf(241, 20)).toBe(13);
  });

  it('gives an empty set one page, not zero', () => {
    expect(pageCountOf(0, 20)).toBe(1);
  });
});

describe('pageSlice', () => {
  const items = Array.from({ length: 237 }, (_, i) => i + 1);

  it('slices the current page', () => {
    expect(pageSlice(items, 3, 20)[0]).toBe(41);
    expect(pageSlice(items, 3, 20)).toHaveLength(20);
  });

  it('returns the short remainder on the last page', () => {
    expect(pageSlice(items, 12, 20)).toHaveLength(17);
  });

  it('clamps past the end rather than returning nothing', () => {
    // A filter can shrink the set under the page you are already on; blanking
    // the panel over a non-empty list is the bug this prevents.
    expect(pageSlice(items, 99, 20)).toEqual(pageSlice(items, 12, 20));
  });
});

describe('clampPage', () => {
  it('holds the page inside the set', () => {
    expect(clampPage(0, 12)).toBe(1);
    expect(clampPage(-4, 12)).toBe(1);
    expect(clampPage(99, 12)).toBe(12);
    expect(clampPage(6, 12)).toBe(6);
  });

  it('survives a non-finite page', () => {
    expect(clampPage(Number.NaN, 12)).toBe(1);
  });
});
