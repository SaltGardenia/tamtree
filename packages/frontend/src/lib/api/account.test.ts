import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

import { AVATAR_PRESETS } from './account';
import { START_PAGES, startPath } from '../start-pages';

/** The server validates avatar ids and start-page keys against its own lists
 *  (`profile.py`). These pin the two sides together, so adding one here
 *  without the other fails a test instead of a save. */
const PROFILE_PY = readFileSync(
  resolve(__dirname, '../../../../server/tamtree_server/auth/profile.py'),
  'utf8',
);

function tuple(name: string): string[] {
  const match = PROFILE_PY.match(new RegExp(`${name}: tuple\\[str, \\.\\.\\.\\] = \\(([^)]*)\\)`));
  if (!match) throw new Error(`${name} not found in profile.py`);
  return Array.from(match[1].matchAll(/"([^"]+)"/g), (m) => m[1]);
}

describe('account lists match the server', () => {
  it('avatar presets', () => {
    expect([...AVATAR_PRESETS].sort()).toEqual(tuple('AVATAR_PRESETS').sort());
  });

  it('start pages', () => {
    expect(START_PAGES.map((page) => page.key).sort()).toEqual(tuple('START_PAGES').sort());
  });
});

describe('startPath', () => {
  it('maps the stored key to its route', () => {
    expect(startPath({ preferences: { start_page: 'runs' } })).toBe('/runs');
  });

  it('falls back to Home for a missing or unknown key', () => {
    expect(startPath(null)).toBe('/dashboard');
    expect(startPath({})).toBe('/dashboard');
    expect(startPath({ preferences: { start_page: '/admin' } })).toBe('/dashboard');
  });
});
