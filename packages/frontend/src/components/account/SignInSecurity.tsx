/**
 * The account page's sign-in pieces: the authenticator-app second factor (a
 * row in Security) and the identity providers linked to the account (their own
 * section). Both act at once, like the password change, not on Save.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Copy, KeyRound, Link2, ShieldCheck, Smartphone, Unlink } from 'lucide-react';
import { useState } from 'react';

import { errorText } from '../../lib/api/account';
import { formatDate } from '../../lib/ui/format';
import {
  confirmSecondFactor,
  disableSecondFactor,
  listIdentities,
  listProviders,
  secondFactorStatus,
  startProviderLink,
  startSecondFactor,
  unlinkIdentity,
  type LinkedIdentity,
} from '../../lib/api/sign-in';
import { Button, ConfirmDialog, Field, Input, Modal, Notice, Section, useToast } from '../ui';
import { QrCode } from './QrCode';

const STATUS_KEY = ['second-factor'];
const IDENTITIES_KEY = ['linked-identities'];

// -- second factor -------------------------------------------------------------

export function SecondFactorRow() {
  const status = useQuery({ queryKey: STATUS_KEY, queryFn: secondFactorStatus });
  const [dialog, setDialog] = useState<'setup' | 'off' | null>(null);
  const on = status.data?.enabled === true;

  return (
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div>
        <p className="text-sm font-medium text-ink">Second factor</p>
        <p className="text-sm text-ink-3">
          {status.isPending
            ? 'Checking…'
            : on
              ? `On since ${formatDate(status.data!.enabled_at!)}. ${status.data!.recovery_codes_left} recovery codes left.`
              : 'Off. Turn it on to ask for a code from an authenticator app after your password.'}
        </p>
      </div>
      {on ? (
        <Button variant="danger" onClick={() => setDialog('off')}>
          Turn off
        </Button>
      ) : (
        <Button
          variant="secondary"
          icon={<Smartphone className="h-4 w-4" aria-hidden />}
          disabled={status.isPending || status.isError}
          onClick={() => setDialog('setup')}
        >
          Turn on
        </Button>
      )}
      {dialog === 'setup' && <SetupDialog onClose={() => setDialog(null)} />}
      {dialog === 'off' && <TurnOffDialog onClose={() => setDialog(null)} />}
    </div>
  );
}

function SetupDialog({ onClose }: { onClose: () => void }) {
  const queryClient = useQueryClient();
  const [password, setPassword] = useState('');
  const [code, setCode] = useState('');
  const start = useMutation({ mutationFn: () => startSecondFactor(password) });
  const confirm = useMutation({
    mutationFn: () => confirmSecondFactor(code),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: STATUS_KEY }),
  });

  // Step 3: the recovery codes, shown once.
  if (confirm.data) {
    return <RecoveryCodes codes={confirm.data.recovery_codes} onClose={onClose} />;
  }

  // Step 2: scan, then prove it with a first code.
  if (start.data) {
    return (
      <Modal
        isOpen
        onClose={onClose}
        title="Scan with your authenticator app"
        description="Google Authenticator, 1Password, Authy or any app that shows 6-digit codes."
        footer={
          <>
            <Button variant="ghost" onClick={onClose} disabled={confirm.isPending}>
              Cancel
            </Button>
            <Button
              disabled={code.trim().length < 6 || confirm.isPending}
              onClick={() => confirm.mutate()}
            >
              {confirm.isPending ? 'Checking…' : 'Turn on'}
            </Button>
          </>
        }
      >
        <div className="flex flex-col items-center gap-4">
          <QrCode value={start.data.otpauth_uri} label="QR code for your authenticator app" />
          <div className="w-full text-sm text-ink-3">
            Can’t scan it? Enter this key in the app:
            <code className="mt-1 block rounded-sm bg-surface-2 px-2 py-1 font-mono text-xs break-all text-ink">
              {start.data.secret.replace(/(.{4})/g, '$1 ').trim()}
            </code>
          </div>
          <Field
            htmlFor="mfa-first-code"
            label="Code from the app"
            className="w-full"
            error={confirm.isError ? errorText(confirm.error, 'That code is not right.') : null}
          >
            {(field) => (
              <Input
                {...field}
                autoComplete="one-time-code"
                inputMode="numeric"
                placeholder="123456"
                value={code}
                onChange={(event) => setCode(event.target.value)}
              />
            )}
          </Field>
        </div>
      </Modal>
    );
  }

  // Step 1: the password, so a borrowed session cannot do this.
  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Turn on the second factor"
      description="After your password, Tamtree will ask for a code from an app on your phone. Turning it on signs you out of your other devices."
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={start.isPending}>
            Cancel
          </Button>
          <Button disabled={password === '' || start.isPending} onClick={() => start.mutate()}>
            {start.isPending ? 'Checking…' : 'Continue'}
          </Button>
        </>
      }
    >
      <Field
        htmlFor="mfa-password"
        label="Your password"
        error={start.isError ? errorText(start.error, 'Could not start.') : null}
      >
        {(field) => (
          <Input
            {...field}
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
          />
        )}
      </Field>
    </Modal>
  );
}

function RecoveryCodes({ codes, onClose }: { codes: string[]; onClose: () => void }) {
  const { toast } = useToast();
  const text = codes.join('\n');
  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Save your recovery codes"
      description="Each one signs you in once if you lose your phone. They are shown only now."
      footer={<Button onClick={onClose}>I’ve saved them</Button>}
    >
      <div className="flex flex-col gap-3">
        <Notice tone="success" title="The second factor is on">
          You were signed out of your other devices.
        </Notice>
        <ul
          aria-label="Recovery codes"
          className="grid grid-cols-2 gap-x-6 gap-y-1 rounded-sm bg-surface-2 p-3 font-mono text-sm text-ink"
        >
          {codes.map((code) => (
            <li key={code}>{code}</li>
          ))}
        </ul>
        <div className="flex gap-2">
          <Button
            variant="secondary"
            icon={<Copy className="h-4 w-4" aria-hidden />}
            onClick={() =>
              void navigator.clipboard
                ?.writeText(text)
                .then(() => toast('Copied.', 'success'))
                .catch(() => toast('Could not copy. Select the codes instead.', 'error'))
            }
          >
            Copy
          </Button>
          <Button
            variant="secondary"
            onClick={() => {
              const link = document.createElement('a');
              link.href = URL.createObjectURL(new Blob([`${text}\n`], { type: 'text/plain' }));
              link.download = 'tamtree-recovery-codes.txt';
              link.click();
              URL.revokeObjectURL(link.href);
            }}
          >
            Download
          </Button>
        </div>
      </div>
    </Modal>
  );
}

function TurnOffDialog({ onClose }: { onClose: () => void }) {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const [password, setPassword] = useState('');
  const off = useMutation({
    mutationFn: () => disableSecondFactor({ password }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: STATUS_KEY });
      toast('The second factor is off. Other devices were signed out.', 'success');
      onClose();
    },
  });
  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Turn off the second factor?"
      description="Signing in will ask only for your password. Your recovery codes stop working."
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={off.isPending}>
            Cancel
          </Button>
          <Button
            variant="danger"
            disabled={password === '' || off.isPending}
            onClick={() => off.mutate()}
          >
            {off.isPending ? 'Turning off…' : 'Turn off'}
          </Button>
        </>
      }
    >
      <Field
        htmlFor="mfa-off-password"
        label="Your password"
        error={off.isError ? errorText(off.error, 'Could not turn it off.') : null}
      >
        {(field) => (
          <Input
            {...field}
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
          />
        )}
      </Field>
    </Modal>
  );
}

// -- linked accounts -------------------------------------------------------------

/** Identity providers linked to the account, and the configured ones it can
 *  still link. Draws nothing when the install has none and nothing is linked. */
export function LinkedAccountsSection() {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const providers = useQuery({ queryKey: ['login-providers'], queryFn: listProviders });
  const identities = useQuery({ queryKey: IDENTITIES_KEY, queryFn: listIdentities });
  const [removing, setRemoving] = useState<LinkedIdentity | null>(null);
  const [linking, setLinking] = useState<string | null>(null);
  const unlink = useMutation({
    mutationFn: (identity: LinkedIdentity) => unlinkIdentity(identity.id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: IDENTITIES_KEY });
      toast('Unlinked.', 'success');
    },
    onError: (cause) => toast(errorText(cause, 'Could not unlink it.'), 'error'),
  });

  const configured = providers.data?.items ?? [];
  const linked = identities.data?.items ?? [];
  if (configured.length === 0 && linked.length === 0) return null;
  const label = (id: string) => configured.find((p) => p.id === id)?.label ?? id;
  const linkable = configured.filter((p) => !linked.some((i) => i.provider === p.id));
  const lastWayIn = identities.data?.has_password === false && linked.length === 1;

  return (
    <Section
      density="page"
      icon={ShieldCheck}
      title="Sign-in methods"
      description="Accounts you can sign in with instead of your password. Linking and unlinking act straight away."
    >
      <div className="flex flex-col gap-3 p-5">
        {linked.map((identity) => (
          <div key={identity.id} className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <p className="text-sm font-medium text-ink">{label(identity.provider)}</p>
              <p className="text-sm text-ink-3">
                {identity.email_at_link ?? 'No email'} · linked {formatDate(identity.linked_at)}
              </p>
            </div>
            <Button
              variant="secondary"
              icon={<Unlink className="h-4 w-4" aria-hidden />}
              disabled={lastWayIn || unlink.isPending}
              title={lastWayIn ? 'This is the only way to sign in to this account.' : undefined}
              onClick={() => setRemoving(identity)}
            >
              Unlink
            </Button>
          </div>
        ))}
        {linkable.length > 0 && (
          <div className="flex flex-wrap gap-2 border-t border-line pt-3">
            {linkable.map((provider) => (
              <Button
                key={provider.id}
                variant="secondary"
                icon={<Link2 className="h-4 w-4" aria-hidden />}
                disabled={linking !== null}
                onClick={() => {
                  setLinking(provider.id);
                  startProviderLink(provider.id).catch((cause) => {
                    toast(errorText(cause, `Could not reach ${provider.label}.`), 'error');
                    setLinking(null);
                  });
                }}
              >
                {linking === provider.id ? 'Opening…' : `Link ${provider.label}`}
              </Button>
            ))}
          </div>
        )}
        {linked.length === 0 && linkable.length === 0 && (
          <p className="flex items-center gap-2 text-sm text-ink-3">
            <KeyRound className="h-4 w-4" aria-hidden /> Only your password for now.
          </p>
        )}
      </div>
      <ConfirmDialog
        isOpen={removing !== null}
        onClose={() => setRemoving(null)}
        onConfirm={() => {
          if (removing) unlink.mutate(removing);
          setRemoving(null);
        }}
        danger
        title={`Unlink ${removing ? label(removing.provider) : ''}?`}
        description="You will no longer be able to sign in with it. You can link it again later."
        confirmLabel="Unlink"
      />
    </Section>
  );
}
