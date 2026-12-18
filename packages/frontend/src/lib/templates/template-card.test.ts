/**
 * The stats rules are normative copy, enforced here rather than in a
 * page test — they are pure functions of one entry, and the reason each rule
 * exists is easier to state next to its own case than three components away.
 */

import { describe, expect, it } from 'vitest';

import {
  coarseAge,
  downloadsLabel,
  publisherLine,
  statsAgeLabel,
  tierBadgeLabel,
} from './template-card';
import type { CatalogEntry, CatalogStats } from '../api/templates';

const HOUR = 3_600_000;
const DAY = 86_400_000;
const NOW = Date.parse('2026-09-16T12:00:00Z');

const ago = (ms: number) => new Date(NOW - ms).toISOString();

function stats(overrides: Partial<CatalogStats> = {}): CatalogStats {
  return {
    downloads: 4210,
    downloads_90d: 890,
    votes: 63,
    vote_score: 0.87,
    measured_at: ago(2 * HOUR),
    ...overrides,
  };
}

type Entry = Pick<CatalogEntry, 'trust' | 'author' | 'stats' | 'published_at'>;

function entry(overrides: Partial<Entry> = {}): Entry {
  return {
    trust: 'vendor',
    author: { name: 'Acme Automations', url: null, verified_domain: 'acme.com' },
    stats: stats(),
    published_at: ago(400 * DAY),
    ...overrides,
  };
}

describe('downloadsLabel', () => {
  it('names the measurement "downloads" and nothing else', () => {
    // Not "installs", not "used by", not "N companies": the registry counts
    // package fetches, and a fetch that failed to import still counts.
    expect(downloadsLabel(entry(), NOW)).toBe('4,210 downloads');
  });

  it('suppresses a number under the 50 floor', () => {
    // A small number is noise, and inviting comparison at that scale misleads.
    expect(downloadsLabel(entry({ stats: stats({ downloads: 49 }) }), NOW)).toBeNull();
    expect(downloadsLabel(entry({ stats: stats({ downloads: 50 }) }), NOW)).toBe('50 downloads');
  });

  it('says "New" instead when a quiet template is inside the 60-day window', () => {
    const fresh = entry({ stats: stats({ downloads: 3 }), published_at: ago(10 * DAY) });
    expect(downloadsLabel(fresh, NOW)).toBe('New');
  });

  it('says nothing at all for a quiet template older than the window', () => {
    const old = entry({ stats: stats({ downloads: 3 }), published_at: ago(90 * DAY) });
    expect(downloadsLabel(old, NOW)).toBeNull();
  });

  it('says nothing for a local tier, which carries no stats', () => {
    expect(downloadsLabel(entry({ stats: null, published_at: null }), NOW)).toBeNull();
  });
});

describe('statsAgeLabel — staleness is honest', () => {
  it('carries the age of the measurement', () => {
    expect(statsAgeLabel(entry(), NOW)).toBe('as of 2 hours ago');
  });

  it('is absent when the registry published no measurement time', () => {
    expect(statsAgeLabel(entry({ stats: stats({ measured_at: null }) }), NOW)).toBeNull();
  });
});

describe('publisherLine', () => {
  it('pairs publisher and stat on a registry tier', () => {
    expect(publisherLine(entry(), NOW)).toBe('Acme Automations · 4,210 downloads');
  });

  it('answers the workspace tier with who published it and when', () => {
    const workspace = entry({
      trust: 'workspace',
      author: { name: 'Priya', url: null },
      stats: null,
      published_at: ago(21 * DAY),
    });
    expect(publisherLine(workspace, NOW)).toBe('Published by Priya · 3 weeks ago');
  });

  it('degrades to the publisher alone rather than rendering a lonely number', () => {
    const quiet = entry({ stats: stats({ downloads: 4 }), published_at: ago(365 * DAY) });
    expect(publisherLine(quiet, NOW)).toBe('Acme Automations');
  });

  it('never prints the server’s "Unknown author" placeholder beside a tier badge', () => {
    const official = entry({
      trust: 'official',
      author: { name: 'Unknown author', url: null },
      stats: stats({ downloads: 4 }),
      published_at: ago(365 * DAY),
    });
    expect(publisherLine(official, NOW)).toBeNull();
  });
});

describe('tierBadgeLabel — the four tiers', () => {
  it('spells out the verified domain a vendor proved', () => {
    expect(tierBadgeLabel(entry() as CatalogEntry)).toBe('Verified · acme.com');
  });

  it('never lets an unverified publisher wear the verified badge', () => {
    const unverified = entry({
      author: { name: 'Acme', url: null, verified_domain: null },
    }) as CatalogEntry;
    expect(tierBadgeLabel(unverified)).toBe('Verified vendor');
    const community = entry({
      trust: 'community',
      author: { name: 'Jan', url: null, verified_domain: 'acme.com' },
    }) as CatalogEntry;
    expect(tierBadgeLabel(community)).toBe('Community');
  });

  it('labels the two local tiers by where they came from', () => {
    expect(tierBadgeLabel(entry({ trust: 'official' }) as CatalogEntry)).toBe('By Tamtree');
    expect(tierBadgeLabel(entry({ trust: 'workspace' }) as CatalogEntry)).toBe('Your workspace');
  });
});

describe('coarseAge', () => {
  it('stays in words past a day, where `relativeTime` falls back to a date', () => {
    // The whole point of these strings is to make a staleness judgement for
    // the reader; "12/03/2026" hands the subtraction back to them.
    expect(coarseAge(ago(2 * DAY), NOW)).toBe('2 days ago');
    expect(coarseAge(ago(21 * DAY), NOW)).toBe('3 weeks ago');
    expect(coarseAge(ago(100 * DAY), NOW)).toBe('3 months ago');
    expect(coarseAge(ago(400 * DAY), NOW)).toBe('1 year ago');
  });

  it('singularises', () => {
    expect(coarseAge(ago(HOUR), NOW)).toBe('1 hour ago');
    expect(coarseAge(ago(DAY), NOW)).toBe('1 day ago');
  });
});
