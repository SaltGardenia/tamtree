import { describe, expect, it } from 'vitest';

import { hasFeature } from './edition';

describe('hasFeature', () => {
  const edition = { edition: 'x', features: ['a.one'], ext_version: '1.0.0' };

  it('is true only for a feature the edition lists', () => {
    expect(hasFeature(edition, 'a.one')).toBe(true);
    expect(hasFeature(edition, 'a.two')).toBe(false);
  });

  it('is false while the edition is still loading', () => {
    expect(hasFeature(undefined, 'a.one')).toBe(false);
  });
});
