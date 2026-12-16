import { describe, expect, it } from 'vitest';

import {
  collapseContext,
  diffStats,
  diffSummary,
  lineDiff,
  MAX_LCS_LINES,
  type DiffLine,
} from './line-diff';

const shape = (lines: DiffLine[]) => lines.map((line) => `${line.op[0]}:${line.text}`);

describe('lineDiff', () => {
  it('reports nothing for identical documents', () => {
    const lines = lineDiff('a\nb\nc\n', 'a\nb\nc\n');
    expect(lines.every((line) => line.op === 'context')).toBe(true);
    expect(diffStats(lines)).toEqual({ added: 0, removed: 0 });
    expect(diffSummary(lines)).toBe('No changes');
  });

  it('treats a trailing newline as a terminator, not an empty last line', () => {
    expect(lineDiff('a\nb', 'a\nb\n').every((line) => line.op === 'context')).toBe(true);
  });

  it('normalises CRLF, so a Windows-authored copy is not a whole-file rewrite', () => {
    expect(lineDiff('a\r\nb\r\n', 'a\nb\n').every((line) => line.op === 'context')).toBe(true);
  });

  it('marks a pure insertion', () => {
    expect(shape(lineDiff('a\nc', 'a\nb\nc'))).toEqual(['c:a', 'a:b', 'c:c']);
  });

  it('marks a pure deletion', () => {
    expect(shape(lineDiff('a\nb\nc', 'a\nc'))).toEqual(['c:a', 'r:b', 'c:c']);
  });

  it('shows a replaced line as the old one then the new one', () => {
    expect(shape(lineDiff('a\nold\nc', 'a\nnew\nc'))).toEqual(['c:a', 'r:old', 'a:new', 'c:c']);
  });

  it('numbers lines against the side they exist on', () => {
    const lines = lineDiff('a\nold', 'a\nnew');
    expect(lines).toEqual([
      { op: 'context', text: 'a', left: 1, right: 1 },
      { op: 'removed', text: 'old', left: 2, right: null },
      { op: 'added', text: 'new', left: null, right: 2 },
    ]);
  });

  it('handles an empty side', () => {
    expect(shape(lineDiff('', 'a\nb'))).toEqual(['a:a', 'a:b']);
    expect(shape(lineDiff('a\nb', ''))).toEqual(['r:a', 'r:b']);
  });

  it('degrades to a wholesale replacement past the LCS guard', () => {
    const huge = Array.from({ length: MAX_LCS_LINES + 1 }, (_, index) => `line ${index}`).join('\n');
    const lines = lineDiff(huge, huge);
    // Identical input, but too big to prove that cheaply — so it says "replaced"
    // rather than spending seconds on a table nobody is waiting for.
    expect(lines.some((line) => line.op === 'context')).toBe(false);
    expect(diffStats(lines).added).toBe(MAX_LCS_LINES + 1);
  });
});

describe('diffSummary', () => {
  it('counts each side and pluralises', () => {
    expect(diffSummary(lineDiff('a', 'a\nb'))).toBe('1 line added');
    expect(diffSummary(lineDiff('a\nb\nc', 'a'))).toBe('2 lines removed');
    expect(diffSummary(lineDiff('a\nb', 'x\ny'))).toBe('2 lines added, 2 lines removed');
  });
});

describe('collapseContext', () => {
  it('keeps the changed lines and their neighbours, dropping the rest', () => {
    const before = ['1', '2', '3', '4', '5', '6', '7', '8', '9'].join('\n');
    const after = ['1', '2', '3', '4', 'five', '6', '7', '8', '9'].join('\n');
    const collapsed = collapseContext(lineDiff(before, after), 1);
    expect(shape(collapsed)).toEqual(['c:4', 'r:5', 'a:five', 'c:6']);
  });

  it('leaves an all-changed diff alone', () => {
    const lines = lineDiff('a', 'b');
    expect(collapseContext(lines)).toEqual(lines);
  });
});
