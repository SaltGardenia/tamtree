/**
 * (spec) — the first time a Cloud Function step is run from the
 * editor on a connection, say what pressing the button does: it calls the
 * customer's real function, in their account, on their bill. A trial run is
 * `run.mode="test"` in the envelope, but only the function can act on that.
 *
 * Once per connection, not once per step: the fact being confirmed is "this
 * connection reaches something real", and it does not change between steps.
 * Remembered in `localStorage` as a per-viewer convenience, guarded as
 * `editor-prefs.ts` guards it — storage that throws asks again, which is the
 * safe way to be wrong.
 */

import { useState, type ReactNode } from 'react';

import { ConfirmDialog } from '../../components/ui';
import { CLOUD_FUNCTION_CONNECTIONS } from '../../lib/api/cloud-functions';

const CONFIRMED_PREFIX = 'tamtree.editor.cloud-call-confirmed.';

export const CLOUD_FUNCTION_TYPE = 'tamtree.cloud_function';

function isConfirmed(credentialId: string): boolean {
  try {
    return localStorage.getItem(CONFIRMED_PREFIX + credentialId) === '1';
  } catch {
    return false;
  }
}

function remember(credentialId: string): void {
  try {
    localStorage.setItem(CONFIRMED_PREFIX + credentialId, '1');
  } catch {
    // storage unavailable: the next run asks again
  }
}

/** The connection a Cloud Function step would call through — the first bound
 *  slot the chosen provider accepts — or `null` when none is bound yet. */
export function cloudConnectionId(
  params: Record<string, unknown>,
  credentials: Record<string, string>,
): string | null {
  const provider = typeof params.provider === 'string' ? params.provider : 'https';
  const types = CLOUD_FUNCTION_CONNECTIONS[provider] ?? [];
  return types.map((type) => credentials[type]).find(Boolean) ?? null;
}

/** Wraps `run` so its first use on `credentialId` asks first. With no
 *  connection bound there is nothing real to call, and `run` passes through. */
export function useCloudCallConfirm(
  run: (() => void) | undefined,
  credentialId: string | null,
): { run: (() => void) | undefined; dialog: ReactNode } {
  const [open, setOpen] = useState(false);
  const guarded =
    run &&
    (() => {
      if (credentialId && !isConfirmed(credentialId)) setOpen(true);
      else run();
    });
  const dialog = (
    <ConfirmDialog
      isOpen={open}
      onClose={() => setOpen(false)}
      onConfirm={() => {
        if (credentialId) remember(credentialId);
        setOpen(false);
        run?.();
      }}
      title="Call your real function?"
      description="This calls your real function, in your account, and may be billed."
      confirmLabel="Call your function"
    >
      <p className="text-sm text-ink-2">
        The call is marked as a test (<code className="font-mono text-xs">run.mode</code> is{' '}
        <code className="font-mono text-xs">"test"</code>), so your function can skip real side
        effects if it checks. You won't be asked again for this connection.
      </p>
    </ConfirmDialog>
  );
  return { run: guarded, dialog };
}
