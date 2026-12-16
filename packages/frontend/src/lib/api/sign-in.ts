/**
 * Ways to sign in beyond the password: identity providers the operator
 * configured (`login_providers.py`), the account's linked identities
 * (`identities.py`) and the authenticator-app second factor (`mfa.py`).
 */

import { api } from './api';

export interface LoginProvider {
  id: string;
  label: string;
  /** `google`, `github`, `gitlab`, `microsoft` or `key`. */
  icon: string;
}

export function listProviders(): Promise<{ items: LoginProvider[] }> {
  return api('/api/auth/providers');
}

/** Begin a provider sign-in and send the browser to the provider. */
export async function startProviderLogin(
  providerId: string,
  options: { inviteToken?: string; returnTo?: string } = {},
): Promise<void> {
  const { authorize_url } = await api<{ authorize_url: string }>(
    `/api/auth/providers/${encodeURIComponent(providerId)}/login`,
    {
      method: 'POST',
      body: {
        ...(options.inviteToken ? { invite_token: options.inviteToken } : {}),
        ...(options.returnTo ? { return_to: options.returnTo } : {}),
      },
    },
  );
  window.location.assign(authorize_url);
}

/** Begin linking a provider to the signed-in account. */
export async function startProviderLink(providerId: string): Promise<void> {
  const { authorize_url } = await api<{ authorize_url: string }>(
    `/api/auth/providers/${encodeURIComponent(providerId)}/link`,
    { method: 'POST' },
  );
  window.location.assign(authorize_url);
}

/** What `/login?error=…` and `/account?link_error=…` mean, for people. */
export function providerErrorMessage(code: string): string {
  switch (code) {
    case 'no_account':
      return 'No account for this email. Ask a workspace owner for an invitation.';
    case 'link_required':
      return 'An account with this email already exists. Sign in with your password, then link this provider from your account page.';
    case 'unverified_email':
      return 'Your provider did not confirm your email address, so it cannot be used to sign in.';
    case 'invite_invalid':
      return 'That invite link is invalid, expired, already used, or for another email.';
    case 'identity_taken':
      return 'That account is already linked to another Tamtree account.';
    case 'cancelled':
      return 'Sign-in was cancelled.';
    case 'expired':
      return 'That sign-in took too long or was started elsewhere. Try again.';
    case 'rate_limited':
      return 'Too many sign-in attempts. Try again in a minute.';
    case 'no_workspace':
      return 'This account has no workspace.';
    default:
      return 'Signing in with that provider did not work. Try again.';
  }
}

export interface LinkedIdentity {
  id: string;
  provider: string;
  issuer: string;
  email_at_link: string | null;
  linked_at: string;
  last_login_at: string | null;
}

export function listIdentities(): Promise<{ items: LinkedIdentity[]; has_password: boolean }> {
  return api('/api/auth/identities');
}

export function unlinkIdentity(identityId: string): Promise<void> {
  return api(`/api/auth/identities/${encodeURIComponent(identityId)}`, { method: 'DELETE' });
}

// -- the second factor ---------------------------------------------------------

export interface SecondFactorStatus {
  enabled: boolean;
  enabled_at: string | null;
  recovery_codes_left: number;
}

export function secondFactorStatus(): Promise<SecondFactorStatus> {
  return api('/api/auth/mfa');
}

export function startSecondFactor(
  password: string,
): Promise<{ secret: string; otpauth_uri: string }> {
  return api('/api/auth/mfa/totp/start', { method: 'POST', body: { password } });
}

export function confirmSecondFactor(code: string): Promise<{ recovery_codes: string[] }> {
  return api('/api/auth/mfa/totp/confirm', { method: 'POST', body: { code } });
}

export function disableSecondFactor(
  proof: { password: string } | { code: string } | { recovery_code: string },
): Promise<void> {
  return api('/api/auth/mfa/disable', { method: 'POST', body: proof });
}
