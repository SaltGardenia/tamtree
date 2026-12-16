/**
 * `/account` — the signed-in user's own profile and preferences
 * (user-profile). Open to every role: it edits only the caller's account, and
 * what it stores follows them across devices and workspaces.
 *
 * One column, no rail: an account has nothing measured to report, and an
 * invented rail is worse than none (detail-page skill, zone 4).
 *
 * The form (name, contact, time, appearance, notifications, picked avatar)
 * saves through the hero's primary. Three things are *not* form fields and act
 * at once, because each is its own verified step: the photo upload, the email
 * change (password + mailed link) and the password change.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query';
import {
  AtSign,
  Bell,
  Clock,
  KeyRound,
  LogOut,
  Palette,
  ShieldCheck,
  Trash2,
  Upload,
  UserRound,
} from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router';

import { LinkedAccountsSection, SecondFactorRow } from '../components/account/SignInSecurity';
import { isAvatarPreset, PresetGlyph, UserAvatar } from '../components/UserAvatar';
import {
  Button,
  Combobox,
  ConfirmDialog,
  DETAIL_PAGE_FRAME_STICKY,
  DETAIL_PAGE_WRAPPER,
  Field,
  Input,
  MetaBar,
  Modal,
  Notice,
  PageHeader,
  RadioGroup,
  Section,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Skeleton,
  StickyActionBar,
  SwitchRow,
  useToast,
} from '../components/ui';
import { useLeaveGuard, usePageHeader } from '../layouts/AppShell';
import {
  AVATAR_PRESETS,
  changePassword,
  cropToSquare,
  errorText,
  removeAvatar,
  requestEmailChange,
  revokeOtherSessions,
  updateProfile,
  uploadAvatar,
  type ProfilePatch,
  type TimeFormat,
} from '../lib/api/account';
import { deviceClock, deviceTimeZone, isValidTimeZone } from '../lib/ui/format';
import { identityClasses, monogram } from '../lib/identity';
import { useCan, useSession, type SessionUser } from '../lib/session';
import { providerErrorMessage } from '../lib/api/sign-in';
import { START_PAGES } from '../lib/start-pages';
import { currentChoice, setThemeChoice, type ThemeChoice } from '../lib/ui/theme';
import { cn } from '../lib/ui/utils';

interface AccountForm {
  name: string;
  jobTitle: string;
  phone: string;
  /** '' follows the device. */
  timezone: string;
  timeFormat: TimeFormat;
  theme: ThemeChoice;
  startPage: string;
  notifications: boolean;
  notifyApprovals: boolean;
  notifyRunFailures: boolean;
  /** '' is initials. */
  avatarPreset: string;
}

function formFrom(user: SessionUser): AccountForm {
  return {
    name: user.name,
    jobTitle: user.job_title ?? '',
    phone: user.phone ?? '',
    // No account choice yet: start on what this device uses. Left as it is,
    // nothing is saved and the account keeps following each device it is on.
    timezone: user.timezone || deviceTimeZone(),
    timeFormat:
      user.preferences?.time_format === '12h' || user.preferences?.time_format === '24h'
        ? user.preferences.time_format
        : deviceClock(),
    // No account choice yet: show what this browser is using.
    theme: user.preferences?.theme ?? currentChoice(),
    startPage: user.preferences?.start_page ?? 'dashboard',
    notifications: user.preferences?.notifications_enabled ?? true,
    notifyApprovals: user.preferences?.notify_approvals ?? true,
    notifyRunFailures: user.preferences?.notify_run_failures ?? true,
    avatarPreset:
      user.avatar?.kind === 'preset' && user.avatar.preset ? user.avatar.preset : '',
  };
}

/** Only what changed goes to the server, so two tabs editing different fields
 *  do not overwrite each other. */
function patchFrom(form: AccountForm, saved: AccountForm): ProfilePatch {
  const patch: ProfilePatch = {};
  if (form.name !== saved.name) patch.name = form.name.trim();
  if (form.jobTitle !== saved.jobTitle) patch.job_title = form.jobTitle.trim() || null;
  if (form.phone !== saved.phone) patch.phone = form.phone.trim() || null;
  if (form.timezone !== saved.timezone) patch.timezone = form.timezone || null;
  if (form.avatarPreset !== saved.avatarPreset) patch.avatar_preset = form.avatarPreset || null;
  const preferences: NonNullable<ProfilePatch['preferences']> = {};
  if (form.timeFormat !== saved.timeFormat) preferences.time_format = form.timeFormat;
  if (form.theme !== saved.theme) preferences.theme = form.theme;
  if (form.startPage !== saved.startPage) preferences.start_page = form.startPage;
  if (form.notifications !== saved.notifications)
    preferences.notifications_enabled = form.notifications;
  if (form.notifyApprovals !== saved.notifyApprovals)
    preferences.notify_approvals = form.notifyApprovals;
  if (form.notifyRunFailures !== saved.notifyRunFailures)
    preferences.notify_run_failures = form.notifyRunFailures;
  if (Object.keys(preferences).length > 0) patch.preferences = preferences;
  return patch;
}

const PHONE = /^\+?[0-9 ().-]{3,32}$/;

const THEME_OPTIONS: { value: ThemeChoice; name: string; description: string }[] = [
  { value: 'light', name: 'Light', description: 'Always light.' },
  { value: 'dark', name: 'Dark', description: 'Always dark.' },
  { value: 'system', name: 'Match system', description: 'Follows this device’s setting.' },
];

const TIME_FORMAT_OPTIONS: { value: TimeFormat; name: string }[] = [
  { value: '12h', name: '12-hour' },
  { value: '24h', name: '24-hour' },
];

function zoneOptions(): { value: string; label: string }[] {
  let zones: string[] = [];
  try {
    zones = Intl.supportedValuesOf('timeZone');
  } catch {
    zones = [];
  }
  const all = new Set(['UTC', ...zones]);
  return Array.from(all, (zone) => ({ value: zone, label: zone.replace(/_/g, ' ') }));
}

function AccountSkeleton() {
  return (
    <div className={DETAIL_PAGE_FRAME_STICKY}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <Skeleton className="h-9 w-72" />
        <div className="flex max-w-[760px] flex-col gap-5">
          {Array.from({ length: 4 }, (_, i) => (
            <Skeleton key={i} className="h-44 w-full" />
          ))}
        </div>
      </div>
    </div>
  );
}

// -- photo and avatar ----------------------------------------------------------

function AvatarPicker({
  user,
  value,
  onChange,
  onUserChange,
}: {
  user: SessionUser;
  value: string;
  onChange: (preset: string) => void;
  onUserChange: (user: SessionUser) => void;
}) {
  const { toast } = useToast();
  const fileInput = useRef<HTMLInputElement>(null);
  const hasPhoto = user.avatar?.kind === 'photo';

  const upload = useMutation({
    mutationFn: async (file: File) => uploadAvatar(await cropToSquare(file)),
    onSuccess: (updated) => {
      onUserChange(updated);
      toast('Photo updated.', 'success');
    },
    onError: (cause) => toast(errorText(cause, 'Could not upload that image.'), 'error'),
  });
  const remove = useMutation({
    mutationFn: removeAvatar,
    onSuccess: (updated) => {
      onUserChange(updated);
      toast('Photo removed.', 'success');
    },
    onError: (cause) => toast(errorText(cause, 'Could not remove the photo.'), 'error'),
  });
  const busy = upload.isPending || remove.isPending;

  // What the avatar will be once saved: the photo if there is one, else the
  // tile selected below.
  const preview = hasPhoto
    ? user.avatar
    : value
      ? { kind: 'preset' as const, preset: value }
      : { kind: 'initials' as const };

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center gap-4">
        <UserAvatar id={user.id} label={user.name || user.email} avatar={preview} size="lg" />
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="secondary"
            icon={<Upload className="h-4 w-4" aria-hidden />}
            disabled={busy}
            onClick={() => fileInput.current?.click()}
          >
            {upload.isPending ? 'Uploading…' : hasPhoto ? 'Replace photo' : 'Upload photo'}
          </Button>
          {hasPhoto && (
            <Button
              variant="ghost"
              icon={<Trash2 className="h-4 w-4" aria-hidden />}
              disabled={busy}
              onClick={() => remove.mutate()}
            >
              Remove photo
            </Button>
          )}
          <input
            ref={fileInput}
            type="file"
            accept="image/png,image/jpeg,image/webp"
            className="sr-only"
            aria-label="Choose a profile photo"
            onChange={(event) => {
              const file = event.target.files?.[0];
              event.target.value = ''; // picking the same file again still fires
              if (file) upload.mutate(file);
            }}
          />
        </div>
      </div>

      <div
        role="radiogroup"
        aria-label="Avatar without a photo"
        className="flex flex-wrap gap-2"
      >
        {['', ...AVATAR_PRESETS].map((preset) => {
          const selected = value === preset;
          const hue = identityClasses(preset || user.id);
          return (
            <button
              key={preset || 'initials'}
              type="button"
              role="radio"
              aria-checked={selected}
              aria-label={preset ? `${preset} avatar` : 'Initials'}
              title={preset ? preset[0].toUpperCase() + preset.slice(1) : 'Initials'}
              onClick={() => onChange(preset)}
              className={cn(
                'grid h-11 w-11 place-items-center rounded-full border text-sm font-semibold',
                hue.bg,
                hue.text,
                selected ? 'border-brand ring-2 ring-brand-ring' : hue.border,
              )}
            >
              {isAvatarPreset(preset) ? (
                <PresetGlyph preset={preset} />
              ) : (
                <span aria-hidden>{monogram(user.name || user.email)}</span>
              )}
            </button>
          );
        })}
      </div>
      <p className="text-sm text-ink-3">
        {hasPhoto
          ? 'Your photo is shown. The avatar picked here is used if you remove it.'
          : 'Shown wherever your name appears. Upload a photo to use that instead.'}
      </p>
    </div>
  );
}

// -- email change --------------------------------------------------------------

function EmailChangeDialog({ onClose }: { onClose: () => void }) {
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const request = useMutation({
    mutationFn: () => requestEmailChange(email.trim(), password),
  });
  const valid = /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email.trim()) && password.length > 0;

  if (request.isSuccess) {
    return (
      <Modal
        isOpen
        onClose={onClose}
        title="Check your inbox"
        footer={<Button onClick={onClose}>Done</Button>}
      >
        <p className="text-sm text-ink-2">{request.data.message}</p>
        <p className="mt-3 text-sm text-ink-2">
          Open the link within an hour, while signed in here. Your address does not change
          until you do.
        </p>
      </Modal>
    );
  }

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Change your email"
      description="We send a confirmation link to the new address. Your email changes when you open it."
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={request.isPending}>
            Cancel
          </Button>
          <Button disabled={!valid || request.isPending} onClick={() => request.mutate()}>
            {request.isPending ? 'Sending…' : 'Send confirmation link'}
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <Field htmlFor="email-new" label="New email">
          {(field) => (
            <Input
              {...field}
              type="email"
              autoComplete="email"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
            />
          )}
        </Field>
        <Field
          htmlFor="email-password"
          label="Current password"
          hint="So nobody else at your keyboard can move your account."
          error={request.isError ? errorText(request.error, 'Could not send the link.') : null}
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
      </div>
    </Modal>
  );
}

// -- password ------------------------------------------------------------------

/** Mirrors `MIN_PASSWORD_CHARS` in the server's auth.py. */
const MIN_PASSWORD = 10;

function PasswordDialog({ onClose }: { onClose: () => void }) {
  const { toast } = useToast();
  const [current, setCurrent] = useState('');
  const [next, setNext] = useState('');
  const [again, setAgain] = useState('');
  const change = useMutation({
    mutationFn: () => changePassword(current, next),
    onSuccess: () => {
      toast('Password changed. Other devices were signed out.', 'success');
      onClose();
    },
  });
  const mismatch = again !== '' && again !== next ? 'The two passwords do not match.' : null;
  const tooShort =
    next !== '' && next.length < MIN_PASSWORD ? `Use at least ${MIN_PASSWORD} characters.` : null;
  const valid = current !== '' && next.length >= MIN_PASSWORD && again === next;

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Change your password"
      description="Changing it signs you out everywhere except here."
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={change.isPending}>
            Cancel
          </Button>
          <Button disabled={!valid || change.isPending} onClick={() => change.mutate()}>
            {change.isPending ? 'Changing…' : 'Change password'}
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <Field
          htmlFor="pw-current"
          label="Current password"
          error={change.isError ? errorText(change.error, 'Could not change the password.') : null}
        >
          {(field) => (
            <Input
              {...field}
              type="password"
              autoComplete="current-password"
              value={current}
              onChange={(event) => setCurrent(event.target.value)}
            />
          )}
        </Field>
        <Field htmlFor="pw-new" label="New password" error={tooShort}>
          {(field) => (
            <Input
              {...field}
              type="password"
              autoComplete="new-password"
              value={next}
              onChange={(event) => setNext(event.target.value)}
            />
          )}
        </Field>
        <Field htmlFor="pw-again" label="New password again" error={mismatch}>
          {(field) => (
            <Input
              {...field}
              type="password"
              autoComplete="new-password"
              value={again}
              onChange={(event) => setAgain(event.target.value)}
            />
          )}
        </Field>
      </div>
    </Modal>
  );
}

// -- the page ------------------------------------------------------------------

export function AccountPage() {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const session = useSession();
  const canWriteSettings = useCan('write:settings');
  const user = session.data ?? null;

  const [form, setForm] = useState<AccountForm | null>(null);
  const [saved, setSaved] = useState<AccountForm | null>(null);
  const [dialog, setDialog] = useState<'email' | 'password' | 'sessions' | null>(null);

  // Back from linking a provider: `?linked=<id>` or `?link_error=<code>`.
  const [searchParams, setSearchParams] = useSearchParams();
  useEffect(() => {
    const linked = searchParams.get('linked');
    const failed = searchParams.get('link_error');
    if (!linked && !failed) return;
    if (linked) {
      toast('Linked. You can now sign in with it.', 'success');
      void queryClient.invalidateQueries({ queryKey: ['linked-identities'] });
    } else if (failed) {
      toast(providerErrorMessage(failed), 'error');
    }
    const rest = new URLSearchParams(searchParams);
    rest.delete('linked');
    rest.delete('link_error');
    setSearchParams(rest, { replace: true });
  }, [searchParams, setSearchParams, toast, queryClient]);

  // Load once, and again after a save. Not on every session refetch: that
  // would overwrite what is being typed.
  useEffect(() => {
    if (user && form === null) {
      const initial = formFrom(user);
      setForm(initial);
      setSaved(initial);
    }
  }, [user, form]);

  const set = <K extends keyof AccountForm>(key: K, value: AccountForm[K]) =>
    setForm((current) => (current ? { ...current, [key]: value } : current));

  const dirty =
    form !== null && saved !== null && JSON.stringify(form) !== JSON.stringify(saved);

  const adopt = (updated: SessionUser) => {
    queryClient.setQueryData(['session'], updated);
  };

  const save = useMutation({
    mutationFn: () => updateProfile(patchFrom(form!, saved!)),
    onSuccess: (updated) => {
      adopt(updated);
      const fresh = formFrom(updated);
      setForm(fresh);
      setSaved(fresh);
      setThemeChoice(fresh.theme);
      toast('Saved.', 'success');
    },
    onError: (cause) => toast(errorText(cause, 'Could not save. Try again.'), 'error'),
  });

  const revoke = useMutation({
    mutationFn: revokeOtherSessions,
    onSuccess: () => toast('Signed out of your other devices.', 'success'),
    onError: (cause) => toast(errorText(cause, 'Could not sign out other devices.'), 'error'),
  });

  // Back is always Home, not the user's start page: the account is not a
  // child of Runs just because Runs is where this user chose to land.
  usePageHeader({ title: 'Your account', icon: UserRound, back: '/dashboard' });

  const guardLeave = dirty
    ? (event: React.MouseEvent) => {
        if (!window.confirm('Discard unsaved changes?')) event.preventDefault();
      }
    : null;
  useLeaveGuard(guardLeave);
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  const zones = useMemo(zoneOptions, []);
  const device = useMemo(deviceTimeZone, []);

  if (session.isError) {
    return (
      <div className="p-8">
        <p className="text-sm text-danger-ink">Couldn’t load your account.</p>
        <Button variant="ghost" className="mt-3" onClick={() => void session.refetch()}>
          Retry
        </Button>
      </div>
    );
  }
  if (!user || !form || !saved) return <AccountSkeleton />;

  const nameError = form.name.trim() === '' ? 'Your account needs a name.' : null;
  const phoneError =
    form.phone.trim() !== '' && !PHONE.test(form.phone.trim())
      ? 'Digits, spaces and + ( ) . - only.'
      : null;
  const zoneError =
    form.timezone !== '' && !isValidTimeZone(form.timezone) ? 'That is not a timezone name.' : null;
  const invalid = nameError !== null || phoneError !== null || zoneError !== null;
  const canChangeEmail = user.capabilities?.can_change_email === true;

  return (
    <div className={DETAIL_PAGE_FRAME_STICKY}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          sticky
          back={{ to: '/dashboard', label: 'Home', onClick: guardLeave ?? undefined }}
          eyebrow={
            <MetaBar
              items={[
                <span key="role" className="capitalize">
                  {user.role}
                </span>,
                user.workspace_name,
                user.email,
              ]}
            />
          }
          title={
            <span className="flex items-center gap-3">
              <UserAvatar
                id={user.id}
                label={form.name || user.email}
                avatar={user.avatar}
                size="md"
              />
              {form.name || <span className="text-ink-3 italic">No name</span>}
            </span>
          }
          lede={form.jobTitle || <span className="text-ink-3 italic">No job title yet</span>}
          actions={
            <Button disabled={!dirty || invalid || save.isPending} onClick={() => save.mutate()}>
              {save.isPending ? 'Saving…' : 'Save changes'}
            </Button>
          }
        />

        <div className="flex max-w-[760px] flex-col gap-5">
          <Section
            density="page"
            icon={UserRound}
            title="Profile"
            description="How you appear to the people you work with. This is the same in every workspace you belong to."
          >
            <div className="flex flex-col gap-4 p-5">
              <AvatarPicker
                user={user}
                value={form.avatarPreset}
                onChange={(preset) => set('avatarPreset', preset)}
                onUserChange={adopt}
              />
              <div className="grid gap-4 sm:grid-cols-2">
                <Field htmlFor="account-name" label="Name" error={nameError}>
                  {(field) => (
                    <Input
                      {...field}
                      autoComplete="name"
                      value={form.name}
                      onChange={(event) => set('name', event.target.value)}
                    />
                  )}
                </Field>
                <Field
                  htmlFor="account-title"
                  label="Job title"
                  hint="Shown beside your name in the members list."
                >
                  {(field) => (
                    <Input
                      {...field}
                      autoComplete="organization-title"
                      placeholder="e.g. Support lead"
                      value={form.jobTitle}
                      onChange={(event) => set('jobTitle', event.target.value)}
                    />
                  )}
                </Field>
              </div>
            </div>
          </Section>

          <Section
            density="page"
            icon={Clock}
            title="Date and time"
            description="Every time in Tamtree is shown in this timezone."
          >
            <div className="flex flex-col gap-5 p-5">
              <Field
                htmlFor="account-zone"
                label="Timezone"
                hint={`Type a city or region, like Colombo or Europe/London. This device is on ${device.replace(/_/g, ' ')}.`}
                error={zoneError}
              >
                <Combobox
                  id="account-zone"
                  value={form.timezone}
                  onChange={(zone) => set('timezone', zone)}
                  options={zones}
                  placeholder="Search timezones…"
                />
              </Field>
              <RadioGroup
                legend="Clock"
                columns={2}
                value={form.timeFormat}
                onChange={(value) => set('timeFormat', value)}
                options={TIME_FORMAT_OPTIONS}
              />
            </div>
          </Section>

          <Section
            density="page"
            icon={AtSign}
            title="Contact"
            description="How to reach you. Your email is also what you sign in with; teammates in your workspaces can see both."
          >
            <div className="flex flex-col gap-4 p-5">
              <Field
                htmlFor="account-email"
                label="Email"
                hint={
                  canChangeEmail ? (
                    'Changing it sends a confirmation link to the new address.'
                  ) : (
                    <>
                      Email changes need a mail server.{' '}
                      {canWriteSettings ? (
                        <Link to="/settings/email" className="text-brand-ink hover:underline">
                          Set one up in Settings
                        </Link>
                      ) : (
                        'Ask a workspace admin to set one up.'
                      )}
                    </>
                  )
                }
              >
                {(field) => (
                  <div className="flex gap-2">
                    <Input {...field} value={user.email} readOnly className="flex-1" />
                    <Button
                      variant="secondary"
                      disabled={!canChangeEmail}
                      onClick={() => setDialog('email')}
                    >
                      Change
                    </Button>
                  </div>
                )}
              </Field>
              <Field
                htmlFor="account-phone"
                label="Phone"
                hint="Optional. Include the country code."
                error={phoneError}
              >
                {(field) => (
                  <Input
                    {...field}
                    type="tel"
                    autoComplete="tel"
                    placeholder="+94 77 123 4567"
                    className="max-w-xs"
                    value={form.phone}
                    onChange={(event) => set('phone', event.target.value)}
                  />
                )}
              </Field>
            </div>
          </Section>

          <Section
            density="page"
            icon={Palette}
            title="Appearance"
            description="How Tamtree looks and where it opens. These follow your account to any browser you sign in on."
          >
            <div className="flex flex-col gap-4 p-5">
              <RadioGroup
                legend="Theme"
                columns={3}
                value={form.theme}
                onChange={(value) => set('theme', value)}
                options={THEME_OPTIONS}
              />
              <Field
                htmlFor="account-start"
                label="Start page"
                hint="Where you land after signing in or switching workspace. A link to a specific page still opens that page."
              >
                <Select value={form.startPage} onValueChange={(value) => set('startPage', value)}>
                  <SelectTrigger id="account-start" className="max-w-xs">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {START_PAGES.map((page) => (
                      <SelectItem key={page.key} value={page.key}>
                        {page.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>
            </div>
          </Section>

          <Section
            density="page"
            icon={Bell}
            title="Notifications"
            description={
              canChangeEmail
                ? 'Emails Tamtree sends you about the work in your workspaces.'
                : 'Emails Tamtree sends you about the work in your workspaces. This workspace has no mail server yet, so none are sent until an admin sets one up.'
            }
          >
            <div className="flex flex-col gap-4 p-5">
              <SwitchRow
                id="account-notifications"
                label="Send me notifications"
                description="Messages about your account’s security, like an email change, are always sent."
                checked={form.notifications}
                onCheckedChange={(checked) => set('notifications', checked)}
              />
              <SwitchRow
                id="account-notify-approvals"
                label="A run is waiting for approval"
                description="When a run of a flow you can run stops for a person to review it."
                checked={form.notifications && form.notifyApprovals}
                disabled={!form.notifications}
                onCheckedChange={(checked) => set('notifyApprovals', checked)}
                className="border-t border-line pt-4"
              />
              <SwitchRow
                id="account-notify-run-failures"
                label="A run fails"
                description="When a published flow you can run fails. At most one email per flow each hour."
                checked={form.notifications && form.notifyRunFailures}
                disabled={!form.notifications}
                onCheckedChange={(checked) => set('notifyRunFailures', checked)}
                className="border-t border-line pt-4"
              />
            </div>
          </Section>

          <Section
            density="page"
            icon={ShieldCheck}
            title="Security"
            description="Your password, the second factor, and the devices signed in to your account. These act straight away, not when you save."
          >
            <div className="flex flex-col gap-4 p-5">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <p className="text-sm font-medium text-ink">Password</p>
                  <p className="text-sm text-ink-3">
                    Changing it signs you out everywhere except here.
                  </p>
                </div>
                <Button
                  variant="secondary"
                  icon={<KeyRound className="h-4 w-4" aria-hidden />}
                  onClick={() => setDialog('password')}
                >
                  Change password
                </Button>
              </div>
              <SecondFactorRow />
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <p className="text-sm font-medium text-ink">Other devices</p>
                  <p className="text-sm text-ink-3">
                    Sign out every other browser and device. You stay signed in here.
                  </p>
                </div>
                <Button
                  variant="secondary"
                  icon={<LogOut className="h-4 w-4" aria-hidden />}
                  disabled={revoke.isPending}
                  onClick={() => setDialog('sessions')}
                >
                  Sign out other devices
                </Button>
              </div>
            </div>
          </Section>

          <LinkedAccountsSection />

          {save.isError && (
            <Notice tone="error" title="Your changes were not saved">
              {errorText(save.error, 'Try again.')}
            </Notice>
          )}
        </div>
      </div>

      <StickyActionBar
        visible={dirty}
        left={
          <span>
            You have unsaved changes.
            {invalid && ' Fix the fields marked above before saving.'}
          </span>
        }
        actions={
          <Button variant="ghost" disabled={save.isPending} onClick={() => setForm(saved)}>
            Discard
          </Button>
        }
      />

      {dialog === 'email' && <EmailChangeDialog onClose={() => setDialog(null)} />}
      {dialog === 'password' && <PasswordDialog onClose={() => setDialog(null)} />}
      <ConfirmDialog
        isOpen={dialog === 'sessions'}
        onClose={() => setDialog(null)}
        onConfirm={() => {
          setDialog(null);
          revoke.mutate();
        }}
        title="Sign out other devices?"
        description="Every other browser and device signed in to your account is signed out now. You stay signed in here."
        confirmLabel="Sign out other devices"
      />
    </div>
  );
}
