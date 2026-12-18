/**
 * Settings → Email (user-profile): the workspace's own SMTP server. Tamtree
 * ships no mail service, so nothing is sent until an admin fills this in; today
 * that is the confirmation link for an email change, later notifications.
 *
 * The password is write-only. The server never returns it, so the field is
 * empty on load and leaving it empty keeps the stored one.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Send } from 'lucide-react';
import { useEffect, useState } from 'react';

import {
  Button,
  ConfirmDialog,
  Field,
  Input,
  Notice,
  RadioGroup,
  Section,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Skeleton,
  useToast,
} from '../../components/ui';
import {
  SMTP_PORTS,
  deleteEmailSettings,
  errorText,
  getEmailSettings,
  saveEmailSettings,
  sendTestEmail,
  type EmailSettings,
  type SmtpSecurity,
} from '../../lib/api/account';

interface EmailForm {
  host: string;
  port: string;
  security: SmtpSecurity;
  username: string;
  password: string;
  fromName: string;
  fromAddress: string;
}

function formFrom(settings: EmailSettings): EmailForm {
  return {
    host: settings.host,
    port: String(settings.port),
    security: settings.security,
    username: settings.username,
    password: '',
    fromName: settings.from_name,
    fromAddress: settings.from_address,
  };
}

const SECURITY_OPTIONS: { value: SmtpSecurity; name: string; description: string }[] = [
  { value: 'starttls', name: 'STARTTLS', description: 'Usual with port 587. Recommended.' },
  { value: 'ssl', name: 'SSL/TLS', description: 'Usual with port 465.' },
  { value: 'none', name: 'None', description: 'Unencrypted. Only for a relay inside your own network.' },
];

const EMAIL = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

export function EmailSection() {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const settings = useQuery({ queryKey: ['email-settings'], queryFn: getEmailSettings });
  const [form, setForm] = useState<EmailForm | null>(null);
  const [saved, setSaved] = useState<EmailForm | null>(null);
  const [removing, setRemoving] = useState(false);

  useEffect(() => {
    if (settings.data && form === null) {
      const initial = formFrom(settings.data);
      setForm(initial);
      setSaved(initial);
    }
  }, [settings.data, form]);

  const adopt = (updated: EmailSettings) => {
    queryClient.setQueryData(['email-settings'], updated);
    // `can_change_email` on the session depends on this.
    void queryClient.invalidateQueries({ queryKey: ['session'] });
    const fresh = formFrom(updated);
    setForm(fresh);
    setSaved(fresh);
  };

  const save = useMutation({
    mutationFn: () =>
      saveEmailSettings({
        host: form!.host.trim(),
        port: Number(form!.port),
        security: form!.security,
        username: form!.username.trim(),
        ...(form!.password ? { password: form!.password } : {}),
        from_name: form!.fromName.trim(),
        from_address: form!.fromAddress.trim(),
      }),
    onSuccess: (updated) => {
      adopt(updated);
      toast('Mail server saved.', 'success');
    },
  });

  const test = useMutation({ mutationFn: sendTestEmail });

  const remove = useMutation({
    mutationFn: deleteEmailSettings,
    onSuccess: () => {
      adopt({
        allowed_ports: settings.data?.allowed_ports,
        configured: false,
        host: '',
        port: 587,
        security: 'starttls',
        username: '',
        has_password: false,
        from_name: '',
        from_address: '',
        updated_at: null,
      });
      test.reset();
      toast('Mail server removed.', 'success');
    },
    onError: (cause) => toast(errorText(cause, 'Could not remove the mail server.'), 'error'),
  });

  if (settings.isError)
    return <p className="text-sm text-danger-ink">Couldn’t load the email settings.</p>;
  if (!settings.data || !form || !saved) return <Skeleton className="h-96 w-full max-w-xl" />;

  const set = <K extends keyof EmailForm>(key: K, value: EmailForm[K]) =>
    setForm((current) => (current ? { ...current, [key]: value } : current));

  const configured = settings.data.configured;
  const fallback = settings.data.instance_fallback === true;
  const dirty = JSON.stringify(form) !== JSON.stringify(saved);
  const hostError = /\s/.test(form.host.trim()) ? 'A server name cannot contain spaces.' : null;
  const fromError =
    form.fromAddress.trim() !== '' && !EMAIL.test(form.fromAddress.trim())
      ? 'Enter an email address.'
      : null;
  const complete = form.host.trim() !== '' && form.fromAddress.trim() !== '';
  const canSave = dirty && complete && !hostError && !fromError && !save.isPending;

  return (
    <Section
      title="Mail server"
      description={
        fallback
          ? 'Tamtree sends email through your own SMTP server, or through this installation’s mail server while you have none.'
          : 'Tamtree sends email through your own SMTP server. Until one is set, nobody in this workspace can change their email address.'
      }
    >
      <form
        className="flex max-w-xl flex-col gap-4 p-5"
        onSubmit={(event) => {
          event.preventDefault();
          if (canSave) save.mutate();
        }}
      >
        {!configured && fallback && (
          <Notice tone="info" title="Using this installation’s mail server">
            Email for this workspace is sent from{' '}
            {settings.data.instance_from_address || 'the installation’s address'}. Enter your own
            SMTP details to send from your own domain instead.
          </Notice>
        )}
        {!configured && !fallback && (
          <Notice tone="info" title="Not set up">
            Enter the SMTP details from your email provider. Most providers list them under
            “SMTP” or “sending settings”.
          </Notice>
        )}
        <div className="grid gap-4 sm:grid-cols-[1fr_140px]">
          <Field htmlFor="smtp-host" label="Server" error={hostError}>
            {(field) => (
              <Input
                {...field}
                placeholder="smtp.example.com"
                value={form.host}
                onChange={(event) => set('host', event.target.value)}
              />
            )}
          </Field>
          <Field htmlFor="smtp-port" label="Port">
            <Select value={form.port} onValueChange={(value) => set('port', value)}>
              <SelectTrigger id="smtp-port">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {(settings.data.allowed_ports?.length
                  ? settings.data.allowed_ports
                  : SMTP_PORTS
                ).map((port) => (
                  <SelectItem key={port} value={String(port)}>
                    {port}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
        </div>
        <RadioGroup
          legend="Security"
          value={form.security}
          onChange={(value) => set('security', value)}
          options={SECURITY_OPTIONS}
        />
        <div className="grid gap-4 sm:grid-cols-2">
          <Field htmlFor="smtp-username" label="Username" hint="Leave empty if the server needs none.">
            {(field) => (
              <Input
                {...field}
                autoComplete="off"
                value={form.username}
                onChange={(event) => set('username', event.target.value)}
              />
            )}
          </Field>
          <Field
            htmlFor="smtp-password"
            label="Password"
            hint={
              settings.data.has_password
                ? 'A password is saved. Leave empty to keep it.'
                : 'Stored encrypted. It is never shown again.'
            }
          >
            {(field) => (
              <Input
                {...field}
                type="password"
                autoComplete="new-password"
                value={form.password}
                onChange={(event) => set('password', event.target.value)}
              />
            )}
          </Field>
        </div>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field htmlFor="smtp-from-name" label="From name" hint="Who the email appears to be from.">
            {(field) => (
              <Input
                {...field}
                placeholder="Tamtree"
                value={form.fromName}
                onChange={(event) => set('fromName', event.target.value)}
              />
            )}
          </Field>
          <Field
            htmlFor="smtp-from-address"
            label="From address"
            hint="An address your server is allowed to send as."
            error={fromError}
          >
            {(field) => (
              <Input
                {...field}
                type="email"
                placeholder="no-reply@example.com"
                value={form.fromAddress}
                onChange={(event) => set('fromAddress', event.target.value)}
              />
            )}
          </Field>
        </div>

        {save.isError && (
          <p className="text-sm text-danger-ink">
            {errorText(save.error, 'Could not save the mail server.')}
          </p>
        )}
        {test.data && (
          <Notice
            tone={test.data.ok ? 'success' : 'error'}
            title={test.data.ok ? 'Test email sent' : 'The test email was not sent'}
          >
            {test.data.message}
          </Notice>
        )}
        {test.isError && (
          <Notice tone="error" title="The test email was not sent">
            {errorText(test.error, 'Try again.')}
          </Notice>
        )}

        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap gap-2">
            <Button
              type="button"
              variant="secondary"
              icon={<Send className="h-4 w-4" aria-hidden />}
              disabled={(!configured && !fallback) || dirty || test.isPending}
              title={dirty ? 'Save your changes first' : undefined}
              onClick={() => test.mutate()}
            >
              {test.isPending ? 'Sending…' : 'Send test email'}
            </Button>
            {configured && (
              <Button
                type="button"
                variant="ghost"
                disabled={remove.isPending}
                onClick={() => setRemoving(true)}
              >
                Remove
              </Button>
            )}
          </div>
          <Button type="submit" disabled={!canSave}>
            {save.isPending ? 'Saving…' : 'Save changes'}
          </Button>
        </div>
      </form>

      <ConfirmDialog
        isOpen={removing}
        onClose={() => setRemoving(false)}
        onConfirm={() => {
          setRemoving(false);
          remove.mutate();
        }}
        danger
        title="Remove the mail server?"
        description="Tamtree stops sending email for this workspace, and people here can no longer change their email address until a server is set again."
        confirmLabel="Remove"
      />
    </Section>
  );
}
