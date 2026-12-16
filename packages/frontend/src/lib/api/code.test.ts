import { describe, expect, it } from 'vitest';

import { codeDigest } from './code';

describe('codeDigest', () => {
  it('matches the worker’s `code_digest` byte for byte', () => {
    // The same values `test_code_digest_matches_the_editor` pins in Python —
    // non-ASCII on purpose, since both sides hash UTF-8, not UTF-16 units.
    expect(codeDigest('raise ValueError("é")\n')).toBe('ed62846b');
    expect(codeDigest('')).toBe('811c9dc5');
  });

  it('changes with any edit', () => {
    expect(codeDigest('a = 1')).not.toBe(codeDigest('a = 2'));
  });
});
