/**
 * Derived facts for a credential card or table row — pure, so tone,
 * zero-suppression and the search predicate are unit-testable without mounting
 * anything (the listing benchmark's `lib/{kind}-card.ts` rule).
 *
 * The one judgement encoded here is what counts as **needing attention**: a
 * credential whose setup is not finished (`setup_pending` — an OAuth
 * round-trip not completed, an AWS role with no ARN yet), or any credential
 * whose secret never made it to the store. Both are states where the record
 * exists and cannot be used, which is exactly the case a listing has to
 * surface — an unfinished connection is otherwise indistinguishable from a
 * working one until a run fails on it.
 *
 * There is deliberately **no activity axis** here. `Credential` carries no
 * `last_used_at`, so "unused for 30 days" would be a guess, and the benchmark
 * would rather have three honest slices than four with one invented.
 */

import type { Credential } from '../api/credentials';

export type CredentialTone = 'neutral' | 'good' | 'warn';

/** OAuth affordances key on `auth_kind`, never on `type === 'oauth2'`:
 *  `google_api` and contributed types like `linkedin_api` are OAuth with names
 *  of their own, and keying on the type name left them unusable. */
export function isOAuth(credential: Pick<Credential, 'auth_kind'>): boolean {
  return credential.auth_kind === 'oauth2';
}

/** An OAuth credential still short of a usable token. */
export function needsOAuth(credential: Pick<Credential, 'auth_kind' | 'oauth_status'>): boolean {
  return (
    isOAuth(credential) &&
    (credential.oauth_status === 'pending' || credential.oauth_status === 'expired')
  );
}

/**
 * The row's status tone.
 *
 * `warn` is only ever something *true and actionable* — an unfinished OAuth
 * round-trip, or a missing secret. A plain API key that has simply never been
 * tested is not a problem; it is a credential nobody has had reason to probe.
 */
/** Setup not finished — any type's, from the server's `setup_pending`. An OAuth
 *  credential is also checked by status, for a server that predates steps. */
export function needsSetup(
  credential: Pick<Credential, 'auth_kind' | 'oauth_status' | 'setup_pending'>,
): boolean {
  return Boolean(credential.setup_pending) || needsOAuth(credential);
}

export function credentialTone(
  credential: Pick<Credential, 'auth_kind' | 'oauth_status' | 'has_secret' | 'setup_pending'>,
): CredentialTone {
  if (needsSetup(credential) || !credential.has_secret) return 'warn';
  if (isOAuth(credential) && credential.oauth_status === 'connected') return 'good';
  return 'neutral';
}

/** Plain-language OAuth state. Non-OAuth credentials have no such state, and
 *  render an em dash rather than a word that would imply one. */
export function oauthStatusLabel(status: string | null | undefined): string {
  if (status === 'connected') return 'Connected';
  if (status === 'pending') return 'Not connected';
  if (status === 'expired') return 'Reconnect required';
  return '—';
}

export interface CountChipSpec {
  count: number | string;
  label: string;
  tone?: 'neutral' | 'warn';
}

/**
 * The card's chips.
 *
 * Every chip here is a state, not a count — a credential has nothing to tally.
 * The attention chip carries the *word*, because tone never travels alone: the
 * colour reinforces the reason, it never replaces it.
 */
export function credentialChips(
  credential: Pick<Credential, 'auth_kind' | 'oauth_status' | 'has_secret' | 'setup_pending'>,
): CountChipSpec[] {
  const chips: CountChipSpec[] = [];
  if (!credential.has_secret) {
    chips.push({ count: '!', label: 'no secret stored', tone: 'warn' });
  } else if (needsOAuth(credential)) {
    chips.push({
      count: '!',
      label: credential.oauth_status === 'expired' ? 'reconnect required' : 'not connected',
      tone: 'warn',
    });
  } else if (credential.setup_pending) {
    chips.push({ count: '!', label: 'setup not finished', tone: 'warn' });
  } else if (isOAuth(credential) && credential.oauth_status === 'connected') {
    chips.push({ count: '✓', label: 'connected' });
  }
  return chips;
}

/** Name + type, case-folded substring — nothing cleverer, and never a network
 *  round-trip. The type is included because it is how people describe a
 *  credential they are hunting for ("the slack one"). */
export function credentialMatchesSearch(
  credential: Pick<Credential, 'name' | 'type'>,
  search: string,
): boolean {
  const needle = search.trim().toLowerCase();
  if (!needle) return true;
  return (
    credential.name.toLowerCase().includes(needle) ||
    credential.type.toLowerCase().includes(needle)
  );
}
