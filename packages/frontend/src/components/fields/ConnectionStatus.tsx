/**
 * The line under a connection picker that says what the
 * chosen connection's state is, in colour and in words, with the way to it.
 *
 * `✓ Connected · Google service account · View details ↗` — green when it is
 * ready, amber when it needs the author (expired, not yet authorised, setup
 * unfinished), red when it is failing. The picker names the connection; this
 * line never repeats the name, so the connection is said once.
 *
 * Only what the credential record itself knows is claimed. A key-based
 * connection that has never been tested is "Ready to use", not "Connected":
 * nothing has connected yet.
 */
import { CircleAlert, CircleCheck, CircleX, ExternalLink } from 'lucide-react';
import { Link } from 'react-router';

import type { Credential } from '../../lib/api/credentials';
import { cn } from '../../lib/ui/utils';

export type ConnectionTone = 'good' | 'warn' | 'danger';

export interface ConnectionState {
  tone: ConnectionTone;
  text: string;
  /** Where the author fixes it, when it needs fixing: a setup step. */
  fixHref?: string;
  fixLabel?: string;
}

const FAILING = new Set(['error', 'failed', 'revoked', 'invalid']);

export function connectionState(credential: Credential): ConnectionState {
  if (credential.setup_pending) {
    return {
      tone: 'warn',
      text: 'Setup isn’t finished, so steps using it will fail',
      fixHref: `/credentials/${credential.id}/edit?step=${encodeURIComponent(credential.setup_pending)}`,
      fixLabel: 'Finish setup',
    };
  }
  const oauth = credential.auth_kind === 'oauth2';
  const status = credential.oauth_status ?? null;
  if (status && FAILING.has(status)) return { tone: 'danger', text: 'Failing' };
  if (oauth && status === 'expired') return { tone: 'warn', text: 'Expired, reconnect to use it' };
  if (oauth && status === 'pending') return { tone: 'warn', text: 'Not connected yet' };
  if (oauth) return { tone: 'good', text: 'Connected' };
  if (!credential.has_secret) return { tone: 'warn', text: 'No secret saved yet' };
  return { tone: 'good', text: 'Ready to use' };
}

const TONE_INK: Record<ConnectionTone, string> = {
  good: 'text-good-ink',
  warn: 'text-warn-ink',
  danger: 'text-danger-ink',
};

const TONE_ICON = { good: CircleCheck, warn: CircleAlert, danger: CircleX } as const;

export function ConnectionStatus({
  credential,
  kindLabel,
}: {
  credential: Credential;
  /** The connection type's display name — "Google service account". */
  kindLabel: string;
}) {
  const state = connectionState(credential);
  const Icon = TONE_ICON[state.tone];
  return (
    <p
      className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-sm leading-snug"
      data-testid="connection-status"
      data-tone={state.tone}
    >
      <span className={cn('inline-flex items-center gap-1 font-[650]', TONE_INK[state.tone])}>
        <Icon className="size-4 shrink-0" aria-hidden />
        {state.text}
      </span>
      <span className="text-ink-3" aria-hidden>
        ·
      </span>
      <span className="text-ink-3">{kindLabel}</span>
      <span className="text-ink-3" aria-hidden>
        ·
      </span>
      {state.fixHref ? (
        <Link to={state.fixHref} className="font-semibold text-brand-ink hover:underline">
          {state.fixLabel}
        </Link>
      ) : (
        <Link
          to={`/credentials/${credential.id}/edit`}
          target="_blank"
          rel="noreferrer"
          className="inline-flex items-center gap-0.5 font-semibold text-brand-ink hover:underline"
        >
          View details
          <ExternalLink className="size-3.5" aria-hidden />
        </Link>
      )}
    </p>
  );
}
