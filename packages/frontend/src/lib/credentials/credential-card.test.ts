import { describe, expect, it } from 'vitest';

import {
  credentialChips,
  credentialMatchesSearch,
  credentialTone,
  isOAuth,
  needsOAuth,
  oauthStatusLabel,
} from './credential-card';
import type { Credential } from '../api/credentials';

const credential = (overrides: Partial<Credential> = {}): Credential => ({
  id: 'cred-1',
  name: 'Stripe',
  type: 'api_key',
  auth_kind: 'api_key',
  has_secret: true,
  created_at: '2026-08-01T10:00:00',
  updated_at: '2026-08-01T10:00:00',
  ...overrides,
});

describe('isOAuth', () => {
  it('keys on auth_kind, not the type name', () => {
    // `google_api` and a contributed `linkedin_api` are OAuth with names of
    // their own; keying on the type name left them with no way to connect.
    expect(isOAuth(credential({ type: 'google_api', auth_kind: 'oauth2' }))).toBe(true);
    expect(isOAuth(credential({ type: 'oauth2', auth_kind: 'api_key' }))).toBe(false);
  });
});

describe('needsOAuth', () => {
  it('is true only for an unfinished OAuth round-trip', () => {
    expect(needsOAuth(credential({ auth_kind: 'oauth2', oauth_status: 'pending' }))).toBe(true);
    expect(needsOAuth(credential({ auth_kind: 'oauth2', oauth_status: 'expired' }))).toBe(true);
    expect(needsOAuth(credential({ auth_kind: 'oauth2', oauth_status: 'connected' }))).toBe(false);
    expect(needsOAuth(credential({ auth_kind: 'api_key', oauth_status: 'pending' }))).toBe(false);
  });
});

describe('credentialTone', () => {
  it('warns on an unfinished OAuth round-trip', () => {
    expect(credentialTone(credential({ auth_kind: 'oauth2', oauth_status: 'pending' }))).toBe('warn');
  });

  it('warns when no secret ever reached the store', () => {
    expect(credentialTone(credential({ has_secret: false }))).toBe('warn');
  });

  it('is good for a connected OAuth credential', () => {
    expect(credentialTone(credential({ auth_kind: 'oauth2', oauth_status: 'connected' }))).toBe(
      'good',
    );
  });

  it('leaves an untested API key neutral — never tested is not a problem', () => {
    expect(credentialTone(credential())).toBe('neutral');
  });
});

describe('oauthStatusLabel', () => {
  it('names each state in plain language', () => {
    expect(oauthStatusLabel('connected')).toBe('Connected');
    expect(oauthStatusLabel('pending')).toBe('Not connected');
    expect(oauthStatusLabel('expired')).toBe('Reconnect required');
  });

  it('renders an em dash where there is no OAuth state to report', () => {
    expect(oauthStatusLabel(null)).toBe('—');
    expect(oauthStatusLabel(undefined)).toBe('—');
  });
});

describe('credentialChips', () => {
  it('carries the reason as a word, never colour alone', () => {
    expect(credentialChips(credential({ has_secret: false }))).toEqual([
      { count: '!', label: 'no secret stored', tone: 'warn' },
    ]);
    expect(
      credentialChips(credential({ auth_kind: 'oauth2', oauth_status: 'expired' })),
    ).toEqual([{ count: '!', label: 'reconnect required', tone: 'warn' }]);
  });

  it('reports a missing secret ahead of the OAuth state — it is the deeper fault', () => {
    expect(
      credentialChips(credential({ auth_kind: 'oauth2', oauth_status: 'pending', has_secret: false })),
    ).toEqual([{ count: '!', label: 'no secret stored', tone: 'warn' }]);
  });

  it('says nothing about a plain, working API key', () => {
    expect(credentialChips(credential())).toEqual([]);
  });
});

describe('credentialMatchesSearch', () => {
  it('matches name and type, case-folded', () => {
    expect(credentialMatchesSearch(credential(), 'STRI')).toBe(true);
    expect(credentialMatchesSearch(credential({ type: 'slack_api' }), 'slack')).toBe(true);
    expect(credentialMatchesSearch(credential(), 'notion')).toBe(false);
  });

  it('matches everything on an empty or whitespace needle', () => {
    expect(credentialMatchesSearch(credential(), '')).toBe(true);
    expect(credentialMatchesSearch(credential(), '   ')).toBe(true);
  });
});
