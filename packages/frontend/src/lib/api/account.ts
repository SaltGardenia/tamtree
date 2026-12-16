/**
 * The signed-in user's own account (user-profile): profile fields, profile
 * picture, password, sessions and email. Server side: `account_api.py`.
 */

import { api, ApiError } from './api';
import type { SessionUser } from '../session';
import type { ThemeChoice } from '../ui/theme';

/** The built-in avatar gallery, in display order. Mirrors
 *  `profile.AVATAR_PRESETS` on the server; `account.test.ts` pins the two. */
export const AVATAR_PRESETS = [
  'leaf',
  'sprout',
  'fern',
  'pine',
  'acorn',
  'blossom',
  'mushroom',
  'river',
  'stone',
  'sun',
  'moon',
  'cloud',
] as const;

export type AvatarPreset = (typeof AVATAR_PRESETS)[number];

export interface Avatar {
  kind: 'photo' | 'preset' | 'initials';
  url?: string | null;
  preset?: string | null;
}

export type TimeFormat = 'auto' | '12h' | '24h';

export interface Preferences {
  theme: ThemeChoice | null;
  time_format: TimeFormat;
  start_page: string;
  notifications_enabled: boolean;
  notify_approvals: boolean;
  notify_run_failures: boolean;
}

export interface ProfilePatch {
  name?: string;
  job_title?: string | null;
  phone?: string | null;
  timezone?: string | null;
  avatar_preset?: string | null;
  preferences?: Partial<Preferences>;
}

export function updateProfile(patch: ProfilePatch): Promise<SessionUser> {
  return api<SessionUser>('/api/auth/me', { method: 'PATCH', body: patch });
}

/** Best-effort: the theme already changed in this browser; the account copy
 *  is what carries it to the next one. */
export function saveThemeChoice(choice: ThemeChoice): Promise<SessionUser | null> {
  return updateProfile({ preferences: { theme: choice } }).catch(() => null);
}

export const AVATAR_SIZE_PX = 256;

/** Centre-crop to a square and scale to 256px WebP in the browser, so the
 *  server stores a small image and needs no image library of its own. */
export async function cropToSquare(file: Blob): Promise<Blob> {
  const bitmap = await createImageBitmap(file);
  const side = Math.min(bitmap.width, bitmap.height);
  const canvas = document.createElement('canvas');
  canvas.width = AVATAR_SIZE_PX;
  canvas.height = AVATAR_SIZE_PX;
  const context = canvas.getContext('2d');
  if (!context) throw new Error('This browser cannot resize images.');
  context.drawImage(
    bitmap,
    (bitmap.width - side) / 2,
    (bitmap.height - side) / 2,
    side,
    side,
    0,
    0,
    AVATAR_SIZE_PX,
    AVATAR_SIZE_PX,
  );
  bitmap.close?.();
  const encode = (type: string) =>
    new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, type, 0.86));
  // Safari before 17 cannot encode WebP and hands back a PNG or null.
  const webp = await encode('image/webp');
  const blob = webp && webp.type === 'image/webp' ? webp : await encode('image/jpeg');
  if (!blob) throw new Error('This image could not be read.');
  return blob;
}

export async function uploadAvatar(image: Blob): Promise<SessionUser> {
  const form = new FormData();
  form.append('file', image, 'avatar');
  // Not `api()`: that helper sends JSON, and a multipart body must let the
  // browser write its own Content-Type boundary.
  const response = await fetch('/api/auth/me/avatar', {
    method: 'PUT',
    headers: { 'X-Tamtree-Client': 'studio' },
    credentials: 'same-origin',
    body: form,
  });
  if (!response.ok) {
    let body = { code: 'internal', message: response.statusText };
    try {
      const parsed = (await response.json()) as { error?: { code: string; message: string } };
      if (parsed.error?.code) body = parsed.error;
    } catch {
      // keep the status-text fallback
    }
    throw new ApiError(response.status, body);
  }
  return (await response.json()) as SessionUser;
}

export function removeAvatar(): Promise<SessionUser> {
  return api<SessionUser>('/api/auth/me/avatar', { method: 'DELETE' });
}

export function changePassword(currentPassword: string, newPassword: string): Promise<void> {
  return api<void>('/api/auth/password', {
    method: 'POST',
    body: { current_password: currentPassword, new_password: newPassword },
  });
}

export function revokeOtherSessions(): Promise<void> {
  return api<void>('/api/auth/sessions/revoke-others', { method: 'POST' });
}

export function requestEmailChange(
  newEmail: string,
  currentPassword: string,
): Promise<{ sent: boolean; message: string }> {
  return api('/api/auth/email/change', {
    method: 'POST',
    body: { new_email: newEmail, current_password: currentPassword },
  });
}

export function confirmEmailChange(token: string): Promise<SessionUser> {
  return api<SessionUser>('/api/auth/email/confirm', { method: 'POST', body: { token } });
}

// -- workspace mail server (Settings → Email) --------------------------------

export type SmtpSecurity = 'starttls' | 'ssl' | 'none';

export interface EmailSettings {
  configured: boolean;
  host: string;
  port: number;
  security: SmtpSecurity;
  username: string;
  has_password: boolean;
  from_name: string;
  from_address: string;
  updated_at: string | null;
  /** The ports this deployment accepts (a dev stack adds its mail catcher's). */
  allowed_ports?: number[];
  /** The operator set an instance-wide server, used while this workspace has none. */
  instance_fallback?: boolean;
  instance_from_address?: string;
}

export interface EmailSettingsInput {
  host: string;
  port: number;
  security: SmtpSecurity;
  username: string;
  /** Left out to keep the stored password. */
  password?: string;
  from_name: string;
  from_address: string;
}

export const SMTP_PORTS = [587, 465, 25, 2525] as const;

export function getEmailSettings(): Promise<EmailSettings> {
  return api<EmailSettings>('/api/settings/email');
}

export function saveEmailSettings(input: EmailSettingsInput): Promise<EmailSettings> {
  return api<EmailSettings>('/api/settings/email', { method: 'PUT', body: input });
}

export function deleteEmailSettings(): Promise<void> {
  return api<void>('/api/settings/email', { method: 'DELETE' });
}

export function sendTestEmail(): Promise<{ ok: boolean; message: string }> {
  return api('/api/settings/email/test', { method: 'POST' });
}

export function errorText(cause: unknown, fallback: string): string {
  return cause instanceof ApiError && cause.message ? cause.message : fallback;
}
