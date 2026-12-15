import { describe, expect, it } from 'vitest';

import {
  declaresReadOnly,
  markReadOnlyLabel,
  otherSubgroupLabel,
  readOnlySubgroupLabel,
} from './tool-annotations';

describe('declaresReadOnly', () => {
  it('is true when the tool claims readOnlyHint', () => {
    expect(declaresReadOnly({ annotations: { readOnlyHint: true } })).toBe(true);
  });

  it('is false when the server told us nothing', () => {
    expect(declaresReadOnly({ annotations: {} })).toBe(false);
  });

  it('is false when readOnlyHint is explicitly false', () => {
    expect(declaresReadOnly({ annotations: { readOnlyHint: false } })).toBe(false);
  });

  it('is false when the tool contradicts itself — claims both read-only and destructive', () => {
    expect(
      declaresReadOnly({ annotations: { readOnlyHint: true, destructiveHint: true } }),
    ).toBe(false);
  });
});

describe('label helpers', () => {
  it('count-suffixes the sub-group and bulk-action labels', () => {
    expect(readOnlySubgroupLabel(41)).toBe('Says it only reads data · 41');
    expect(otherSubgroupLabel(3)).toBe('Doesn’t say, or says it makes changes · 3');
    expect(markReadOnlyLabel(41)).toBe('Mark these 41 read-only');
    // Singular reads as a sentence, not "Mark these 1 read-only".
    expect(markReadOnlyLabel(1)).toBe('Mark this tool read-only');
  });
});
