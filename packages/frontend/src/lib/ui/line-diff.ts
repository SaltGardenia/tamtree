/**
 * A line diff, in about eighty lines and no dependency.
 *
 * Two places need one: "what did the refine actually change?" and "what would
 * importing this update do to my copy?". Both show a *person* a short document
 * beside its revision, so the requirements are modest — line granularity, a
 * stable order, and a count to put in a sentence. A diff library would be a new
 * dependency and a bundle cost for a screen the user reads once.
 *
 * Classic LCS over lines, with one guard: the table is O(n·m), and a skill is
 * capped at 64 KB, so a pathological pair could still be a few million cells.
 * Past `MAX_LCS_LINES` this degrades to "the whole thing was replaced", which is
 * both cheap and true enough to act on at that size.
 */

export type DiffOp = 'context' | 'added' | 'removed';

export interface DiffLine {
  op: DiffOp;
  text: string;
  /** 1-based line number in the left/right document, or null when absent. */
  left: number | null;
  right: number | null;
}

/** Beyond this on either side, the LCS table stops being worth building. */
export const MAX_LCS_LINES = 1500;

function splitLines(value: string): string[] {
  const normalized = value.replace(/\r\n?/g, '\n');
  const lines = normalized.split('\n');
  // A trailing newline is a terminator, not an empty final line.
  if (lines.length > 0 && lines[lines.length - 1] === '') lines.pop();
  return lines;
}

function wholesale(before: string[], after: string[]): DiffLine[] {
  return [
    ...before.map((text, index) => ({ op: 'removed' as const, text, left: index + 1, right: null })),
    ...after.map((text, index) => ({ op: 'added' as const, text, left: null, right: index + 1 })),
  ];
}

export function lineDiff(beforeText: string, afterText: string): DiffLine[] {
  const before = splitLines(beforeText);
  const after = splitLines(afterText);
  if (before.length > MAX_LCS_LINES || after.length > MAX_LCS_LINES) {
    return wholesale(before, after);
  }

  // lcs[i][j] = length of the longest common subsequence of before[i:] / after[j:].
  const width = after.length + 1;
  const lcs = new Uint32Array((before.length + 1) * width);
  for (let i = before.length - 1; i >= 0; i -= 1) {
    for (let j = after.length - 1; j >= 0; j -= 1) {
      lcs[i * width + j] =
        before[i] === after[j]
          ? lcs[(i + 1) * width + j + 1] + 1
          : Math.max(lcs[(i + 1) * width + j], lcs[i * width + j + 1]);
    }
  }

  const lines: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < before.length && j < after.length) {
    if (before[i] === after[j]) {
      lines.push({ op: 'context', text: before[i], left: i + 1, right: j + 1 });
      i += 1;
      j += 1;
    } else if (lcs[(i + 1) * width + j] >= lcs[i * width + j + 1]) {
      // Removals before additions on a replaced line: it reads as "was … now …".
      lines.push({ op: 'removed', text: before[i], left: i + 1, right: null });
      i += 1;
    } else {
      lines.push({ op: 'added', text: after[j], left: null, right: j + 1 });
      j += 1;
    }
  }
  while (i < before.length) {
    lines.push({ op: 'removed', text: before[i], left: i + 1, right: null });
    i += 1;
  }
  while (j < after.length) {
    lines.push({ op: 'added', text: after[j], left: null, right: j + 1 });
    j += 1;
  }
  return lines;
}

export interface DiffStats {
  added: number;
  removed: number;
}

export function diffStats(lines: DiffLine[]): DiffStats {
  return {
    added: lines.filter((line) => line.op === 'added').length,
    removed: lines.filter((line) => line.op === 'removed').length,
  };
}

/** "+4 −1" / "no changes" — the one-line headline above a diff. */
export function diffSummary(lines: DiffLine[]): string {
  const { added, removed } = diffStats(lines);
  if (added === 0 && removed === 0) return 'No changes';
  const parts: string[] = [];
  if (added > 0) parts.push(`${added} line${added === 1 ? '' : 's'} added`);
  if (removed > 0) parts.push(`${removed} line${removed === 1 ? '' : 's'} removed`);
  return parts.join(', ');
}

/**
 * Drop long stretches of unchanged text, keeping `context` lines either side of
 * every change — the `@@` hunks of a unified diff, without the header. A reader
 * comparing two revisions of a skill wants the edits, not the eighty lines
 * between them.
 */
export function collapseContext(lines: DiffLine[], context = 3): DiffLine[] {
  const keep = new Array<boolean>(lines.length).fill(false);
  lines.forEach((line, index) => {
    if (line.op === 'context') return;
    for (let k = Math.max(0, index - context); k <= Math.min(lines.length - 1, index + context); k += 1) {
      keep[k] = true;
    }
  });
  return lines.filter((_, index) => keep[index]);
}
