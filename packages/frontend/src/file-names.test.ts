/**
 * One naming rule for source files, so a file is found by its name alone.
 *
 * - kebab-case for modules: `lib/api/vector-stores.ts`, `lib/ui/use-in-view.ts`;
 * - PascalCase for a file named after its component: `AgentsPage.tsx`, and its
 *   tests (`ModeChip.test.ts`);
 * - `useThing` for a file named after its React hook: `hooks/useRunStream.ts`.
 *
 * A test or other dotted suffix (`.test`, `.contract`, `.gen`) follows the
 * stem. `eslint-plugin-unicorn` has a rule for this, but it would be a new
 * dependency for one check.
 */
import { globSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

const KEBAB = /^[a-z0-9]+(-[a-z0-9]+)*$/;
const PASCAL = /^[A-Z][A-Za-z0-9]*$/;
const HOOK = /^use[A-Z][A-Za-z0-9]*$/;
const SUFFIX = /(\.[a-z0-9]+(-[a-z0-9]+)*)*$/;

function stemOf(path: string): string {
  const name = path.split('/').pop() ?? path;
  return name.replace(/\.tsx?$/, '').replace(SUFFIX, '');
}

describe('source file names', () => {
  const files = globSync('src/**/*.{ts,tsx}');

  it('scans the tree', () => {
    expect(files.length).toBeGreaterThan(500);
  });

  it('are kebab-case, a PascalCase component or a useHook', () => {
    const offenders = files.filter((file) => {
      const stem = stemOf(file);
      return !(KEBAB.test(stem) || PASCAL.test(stem) || HOOK.test(stem));
    });
    expect(offenders).toEqual([]);
  });
});
