import { describe, expect, it } from 'vitest';

import type { Credential } from '../../lib/api/credentials';
import { connectionState } from './ConnectionStatus';

const base: Credential = {
  id: 'cr1',
  name: 'Google Service Account',
  type: 'google_service_account',
  has_secret: true,
  created_at: '',
  updated_at: '',
};

describe('connectionState', () => {
  it('claims only what the record knows', () => {
    expect(connectionState(base)).toEqual({ tone: 'good', text: 'Ready to use' });
    expect(connectionState({ ...base, auth_kind: 'oauth2', oauth_status: 'connected' }).text).toBe(
      'Connected',
    );
  });

  it('is amber when the author owes it something', () => {
    expect(connectionState({ ...base, auth_kind: 'oauth2', oauth_status: 'expired' }).tone).toBe('warn');
    expect(connectionState({ ...base, auth_kind: 'oauth2', oauth_status: 'pending' }).tone).toBe('warn');
    expect(connectionState({ ...base, has_secret: false }).tone).toBe('warn');
    const setup = connectionState({ ...base, setup_pending: 'share' });
    expect(setup).toMatchObject({ tone: 'warn', fixLabel: 'Finish setup' });
    expect(setup.fixHref).toBe('/credentials/cr1/edit?step=share');
  });

  it('is red when it is failing', () => {
    expect(connectionState({ ...base, oauth_status: 'error' }).tone).toBe('danger');
  });
});
