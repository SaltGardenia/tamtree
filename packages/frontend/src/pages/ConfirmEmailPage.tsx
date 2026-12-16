/**
 * `/confirm-email?token=…` — where the link in an email-change message lands
 * (user-profile). It sits behind the session gate on purpose: the server
 * applies a change only for the signed-in account that asked for it, so a
 * signed-out visitor is sent to sign in and brought back here with the token.
 *
 * The change is applied on a button press, not on load: a mail client or a
 * link scanner that opens the URL must not be able to complete it.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { MailCheck } from 'lucide-react';
import { Link, useSearchParams } from 'react-router';

import { Button, Notice } from '../components/ui';
import { usePageHeader } from '../layouts/AppShell';
import { confirmEmailChange, errorText } from '../lib/api/account';
import { ApiError } from '../lib/api/api';

export function ConfirmEmailPage() {
  const [params] = useSearchParams();
  const token = params.get('token') ?? '';
  const queryClient = useQueryClient();
  usePageHeader({ title: 'Confirm email', icon: MailCheck });

  const confirm = useMutation({
    mutationFn: () => confirmEmailChange(token),
    onSuccess: (user) => queryClient.setQueryData(['session'], user),
  });

  const expired = confirm.error instanceof ApiError && confirm.error.status === 410;

  return (
    <div className="p-8">
      <div className="mx-auto flex max-w-[520px] flex-col gap-4">
        <h1 className="text-2xl font-semibold tracking-tight text-ink">Confirm your new email</h1>
        {!token ? (
          <Notice tone="error" title="This link is incomplete">
            Open the link from the confirmation email again, or ask for a new one from your
            account page.
          </Notice>
        ) : confirm.isSuccess ? (
          <Notice tone="success" title="Your email was changed">
            You now sign in with {confirm.data.email}. Your other devices were signed out.
          </Notice>
        ) : (
          <>
            <p className="text-base text-ink-2">
              Confirming makes this the address you sign in with, and signs your other devices
              out.
            </p>
            {confirm.isError && (
              <Notice
                tone="error"
                title={expired ? 'This link is no longer valid' : 'Your email was not changed'}
              >
                {expired
                  ? 'It may have expired, been used already, or been requested from a different account. Ask for a new link from your account page.'
                  : errorText(confirm.error, 'Try again.')}
              </Notice>
            )}
            <div>
              <Button disabled={confirm.isPending} onClick={() => confirm.mutate()}>
                {confirm.isPending ? 'Confirming…' : 'Confirm new email'}
              </Button>
            </div>
          </>
        )}
        <Link to="/account" className="text-sm text-brand-ink hover:underline">
          Back to your account
        </Link>
      </div>
    </div>
  );
}
