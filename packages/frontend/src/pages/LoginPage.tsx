import { useQuery } from '@tanstack/react-query';
import { KeyRound } from 'lucide-react';
import { useState, type FormEvent } from 'react';
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router';

import { AuthLayout } from '../components/auth/AuthLayout';
import { Button, Card, Input, Label } from '../components/ui';
import { extensionLoginOptions } from '../ext/registry';
import { useSessionActions, type SessionUser } from '../lib/session';
import { listProviders, providerErrorMessage, startProviderLogin } from '../lib/api/sign-in';
import { startPath } from '../lib/start-pages';
import { authErrorMessage } from './RegisterPage';

export function LoginPage() {
  const { login, verifySecondFactor } = useSessionActions();
  const navigate = useNavigate();
  const location = useLocation();
  const [searchParams] = useSearchParams();
  const inviteToken = searchParams.get('invite') ?? '';
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  // A provider sign-in that failed comes back as `/login?error=<code>`.
  const providerError = searchParams.get('error');
  const [error, setError] = useState<string | null>(
    providerError ? providerErrorMessage(providerError) : null,
  );
  const [busy, setBusy] = useState(false);
  // The password (or a provider) was right and the account has a second
  // factor: ask for it. A provider sign-in arrives as `/login?step=mfa`.
  const [secondStep, setSecondStep] = useState(searchParams.get('step') === 'mfa');
  const from = (location.state as { from?: string } | null)?.from;

  function land(user: SessionUser) {
    // A deep link wins: someone sent to sign in from a page goes back to it.
    // Otherwise they land on the start page they chose for their account.
    navigate(from ?? startPath(user), { replace: true });
  }

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const result = await login(email, password, inviteToken || undefined);
      if ('mfaRequired' in result) {
        setSecondStep(true);
        return;
      }
      land(result.user);
    } catch (cause) {
      setError(authErrorMessage(cause));
    } finally {
      setBusy(false);
    }
  }

  if (secondStep) {
    return (
      <SecondFactorStep
        onVerify={async (proof) => land(await verifySecondFactor(proof, inviteToken || undefined))}
        onStartOver={() => {
          setSecondStep(false);
          setPassword('');
          setError(null);
        }}
      />
    );
  }

  return (
    <AuthLayout>
      <h1 className="text-2xl font-bold tracking-[-.01em] text-ink">Welcome back</h1>
      <p className="mt-[5px] mb-6 text-sm text-ink-3">
        {inviteToken
          ? 'Sign in to add this account to the workspace you were invited to.'
          : 'Sign in to your workspace to continue.'}
      </p>
      {inviteToken && (
        <p className="mb-4 rounded-sm bg-brand-soft px-3 py-2 text-sm text-brand-ink">
          You’re joining an existing workspace — signing in adds this account to it.
        </p>
      )}
      <ProviderOptions
        inviteToken={inviteToken || undefined}
        returnTo={from}
        onError={setError}
      />
      <Card className="p-4.5">
        <form className="space-y-4" onSubmit={onSubmit}>
          <div>
            <Label className="mb-[5px] block" htmlFor="email">
              Email
            </Label>
            <Input
              id="email"
              type="email"
              autoComplete="email"
              placeholder="you@company.com"
              required
              value={email}
              onChange={(event) => setEmail(event.target.value)}
            />
          </div>
          <div>
            <Label className="mb-[5px] block" htmlFor="password">
              Password
            </Label>
            <Input
              id="password"
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={(event) => setPassword(event.target.value)}
            />
          </div>
          {error && (
            <p className="rounded-sm bg-danger-soft px-3 py-2 text-sm text-danger-ink">
              {error}
            </p>
          )}
          <Button type="submit" className="mt-1 w-full" disabled={busy}>
            {busy ? 'Signing in…' : 'Sign in'}
          </Button>
        </form>
      </Card>
      <p className="mt-[18px] text-center text-sm text-ink-3">
        New here?{' '}
        <Link to="/register" className="font-medium text-brand-ink hover:underline">
          Create your workspace
        </Link>
      </p>
    </AuthLayout>
  );
}

/** One button per identity provider the operator configured, then whatever
 *  an extension adds (`loginOptions`). Nothing configured draws nothing, so
 *  the page is unchanged. */
function ProviderOptions({
  inviteToken,
  returnTo,
  onError,
}: {
  inviteToken?: string;
  returnTo?: string;
  onError: (message: string) => void;
}) {
  const providers = useQuery({ queryKey: ['login-providers'], queryFn: listProviders });
  const [starting, setStarting] = useState<string | null>(null);
  const items = providers.data?.items ?? [];
  const extra = extensionLoginOptions({ inviteToken, returnTo });
  if (items.length === 0 && extra.length === 0) return null;

  async function start(providerId: string) {
    setStarting(providerId);
    try {
      await startProviderLogin(providerId, { inviteToken, returnTo });
    } catch {
      onError(providerErrorMessage('failed'));
      setStarting(null);
    }
  }

  return (
    <div className="mb-4 flex flex-col gap-2">
      {items.map((provider) => (
        <Button
          key={provider.id}
          variant="secondary"
          className="w-full"
          icon={<KeyRound className="h-4 w-4" aria-hidden />}
          disabled={starting !== null}
          onClick={() => void start(provider.id)}
        >
          {starting === provider.id ? 'Opening…' : `Continue with ${provider.label}`}
        </Button>
      ))}
      {extra}
      <div className="my-2 flex items-center gap-3 text-xs text-ink-3" aria-hidden>
        <span className="h-px flex-1 bg-line" />
        or with your password
        <span className="h-px flex-1 bg-line" />
      </div>
    </div>
  );
}

type Proof = { code: string } | { recoveryCode: string };

/** The second sign-in step: a code from the authenticator app, or one of the
 *  recovery codes shown when the factor was turned on. */
function SecondFactorStep({
  onVerify,
  onStartOver,
}: {
  onVerify: (proof: Proof) => Promise<void>;
  onStartOver: () => void;
}) {
  const [useRecovery, setUseRecovery] = useState(false);
  const [value, setValue] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await onVerify(useRecovery ? { recoveryCode: value } : { code: value });
    } catch (cause) {
      setError(authErrorMessage(cause));
      setValue('');
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthLayout>
      <h1 className="text-2xl font-bold tracking-[-.01em] text-ink">Check your authenticator app</h1>
      <p className="mt-[5px] mb-6 text-sm text-ink-3">
        {useRecovery
          ? 'Enter one of the recovery codes you saved when you turned on the second factor. Each works once.'
          : 'Enter the 6-digit code your authenticator app shows for Tamtree.'}
      </p>
      <Card className="p-4.5">
        <form className="space-y-4" onSubmit={onSubmit}>
          <div>
            <Label className="mb-[5px] block" htmlFor="second-factor">
              {useRecovery ? 'Recovery code' : 'Code'}
            </Label>
            <Input
              id="second-factor"
              autoComplete="one-time-code"
              inputMode={useRecovery ? 'text' : 'numeric'}
              placeholder={useRecovery ? 'xxxxx-xxxxx' : '123456'}
              autoFocus
              required
              value={value}
              onChange={(event) => setValue(event.target.value)}
            />
          </div>
          {error && (
            <p className="rounded-sm bg-danger-soft px-3 py-2 text-sm text-danger-ink">
              {error}
            </p>
          )}
          <Button type="submit" className="mt-1 w-full" disabled={busy}>
            {busy ? 'Checking…' : 'Verify'}
          </Button>
        </form>
      </Card>
      <div className="mt-[18px] flex flex-col items-center gap-2 text-sm text-ink-3">
        <button
          type="button"
          className="font-medium text-brand-ink hover:underline"
          onClick={() => {
            setUseRecovery(!useRecovery);
            setValue('');
            setError(null);
          }}
        >
          {useRecovery ? 'Use a code from the app instead' : 'Use a recovery code instead'}
        </button>
        <button type="button" className="hover:underline" onClick={onStartOver}>
          Start over
        </button>
      </div>
    </AuthLayout>
  );
}
