import { describe, expect, it } from 'vitest';

import { canIncludeSubdomains, checkLabel, coverage, kindOf } from './targets';

describe('targets helpers', () => {
  it('reads an address with a scheme as a URL and anything else as a domain', () => {
    expect(kindOf('https://example.com/app')).toBe('url');
    expect(kindOf('  HTTP://example.com')).toBe('url');
    expect(kindOf('example.com')).toBe('domain');
    expect(kindOf('example.com/path')).toBe('domain');
  });

  it('allows subdomains only for a domain proved by DNS', () => {
    expect(canIncludeSubdomains('domain', 'dns')).toBe(true);
    expect(canIncludeSubdomains('domain', 'http')).toBe(false);
    expect(canIncludeSubdomains('url', 'dns')).toBe(false);
  });

  it('says what a target covers', () => {
    expect(coverage({ kind: 'domain', include_subdomains: true })).toMatch(/subdomains/);
    expect(coverage({ kind: 'domain', include_subdomains: false })).toBe('This domain only');
    expect(coverage({ kind: 'url', include_subdomains: false })).toMatch(/pages under it/);
  });

  it('checks a verified target again rather than verifying it', () => {
    expect(checkLabel('verified')).toBe('Check again');
    expect(checkLabel('pending')).toBe('Verify');
    expect(checkLabel('lapsed')).toBe('Verify');
  });
});
