/**
 * What the Targets page says about a Target: pure, so the wording and the
 * kind a typed address becomes are unit-tested without mounting anything.
 */

import type { BadgeTone } from '../../components/ui';
import type { Target, TargetKind, TargetMethod } from '../api/targets';

/** An address that starts with a scheme is a URL Target; anything else is a
 *  domain. The server normalizes and refuses; this only picks the kind. */
export function kindOf(address: string): TargetKind {
  return /^[a-z][a-z0-9+.-]*:\/\//i.test(address.trim()) ? 'url' : 'domain';
}

/** Subdomains can be included only for a domain verified by DNS: a file on
 *  one host proves nothing about its siblings. */
export function canIncludeSubdomains(kind: TargetKind, method: TargetMethod): boolean {
  return kind === 'domain' && method === 'dns';
}

export const STATE_LABEL: Record<Target['state'], string> = {
  pending: 'Not verified',
  verified: 'Verified',
  lapsed: 'Lapsed',
};

export const STATE_TONE: Record<Target['state'], BadgeTone> = {
  pending: 'neutral',
  verified: 'good',
  lapsed: 'danger',
};

export const METHOD_LABEL: Record<TargetMethod, string> = {
  dns: 'DNS record',
  http: 'Web file',
};

/** What the Target covers, in a few words. */
export function coverage(target: Pick<Target, 'kind' | 'include_subdomains'>): string {
  if (target.kind === 'url') return 'This address and the pages under it';
  return target.include_subdomains ? 'This domain and its subdomains' : 'This domain only';
}

/** The verify button's word: a verified Target is checked again. */
export function checkLabel(state: Target['state']): string {
  return state === 'verified' ? 'Check again' : 'Verify';
}
