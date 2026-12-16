/**
 * /credentials/new — the credential form, before the credential exists.
 *
 * This replaces the `SlidePanel` `CredentialsPage` used to open over itself,
 * which was an undocumented deviation from the create-surface benchmark and
 * the wrong container besides: the fields are the *server's* (a type spec can
 * carry five of them, and a contributed type more), the secret is
 * unrecoverable once saved, and an OAuth type leaves the app entirely on Save.
 * None of that belongs behind a panel that a stray click dismisses.
 *
 * **What the form asks is the type's create steps** (credential setup). A plain type has one, "Secret", with every field. A type whose
 * setup only begins at the save (an AWS role needs the External ID the save
 * generates) has none, and asks for a name alone — its later steps are listed
 * under "What happens next", and the save lands on the first of them.
 *
 * **Save & connect leaves the page on purpose.** An OAuth type redirects the
 * whole window to `/api/credentials/:id/authorize`; the callback brings it back
 * to `/credentials?oauth=connected` (`oauth_api.py:_connected_redirect`). The
 * credential is already written by then, so there is nothing on this page left
 * to lose — which is exactly why the MCP connect page, whose server still needs
 * a sync afterwards, opens its sign-in in a tab instead.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { KeyRound, ListChecks } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router';

import {
  Button,
  DETAIL_COLUMN,
  DETAIL_GRID,
  DETAIL_PAGE_FRAME,
  DETAIL_PAGE_WRAPPER,
  DETAIL_RAIL_SCROLLING,
  Field,
  Input,
  Notice,
  PageHeader,
  Section,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Skeleton,
  useToast,
} from '../../components/ui';
import { useLeaveGuard, usePageHeader } from '../../layouts/AppShell';
import {
  createCredential,
  listCredentialTypes,
  oauthAuthorizeUrl,
  safeReturnTo,
  setupSteps,
  type CredentialTypeSpec,
} from '../../lib/api/credentials';
import { CredentialRailEmpty } from './CredentialFields';
import { SetupStepSection, stepTitle } from './CredentialSetupStep';

const DEFAULT_TYPE = 'api_key';

export function CredentialNewPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();

  const types = useQuery({ queryKey: ['credential-types'], queryFn: listCredentialTypes });
  // `?type=` preselects one: the step panel's "Create new" names the kind it
  // asked for. An unknown type falls back once the list has loaded (below).
  const [searchParams] = useSearchParams();
  const [type, setType] = useState(searchParams.get('type') || DEFAULT_TYPE);
  // Tamtree MCP: an agent's setup link (`credentials_begin_setup`) can name it.
  const [name, setName] = useState(searchParams.get('name') ?? '');
  const [data, setData] = useState<Record<string, string>>({});

  const spec: CredentialTypeSpec | undefined = useMemo(
    () => types.data?.items.find((entry) => entry.type === type),
    [type, types.data?.items],
  );
  useEffect(() => {
    if (types.data && !spec) setType(DEFAULT_TYPE);
  }, [types.data, spec]);

  const steps = spec ? setupSteps(spec) : [];
  const createSteps = steps.filter((step) => step.stage === 'create');
  const laterSteps = steps.filter((step) => step.stage === 'setup');
  const asked = new Set(createSteps.flatMap((step) => step.fields));

  const create = useMutation({
    mutationFn: () => createCredential({ name: name.trim(), type, data }),
    onSuccess: (created) => {
      // Reset, not invalidate: the edit page we are about to open reads this
      // credential out of the list, and the page that sent us here (a model's
      // "Create new") may have left a list request in flight from *before*
      // the save. Invalidation skips a query that has never resolved, so the
      // edit page would join that request and say the credential "no longer
      // exists"; a reset cancels it, and the edit page fetches afresh. Found
      // by the bedrock-role e2e.
      void queryClient.resetQueries({ queryKey: ['credentials'] });
      if (laterSteps[0]?.action === 'authorize') {
        window.location.assign(oauthAuthorizeUrl(created.id));
        return;
      }
      toast(`Saved “${created.name}”.`, 'success');
      // A credential with setup steps after the save is only half made: go
      // to the first of them — not to `setup_pending`, which skips a
      // guidance-only step like "Create the role in AWS" — carrying the step's
      // choice (a model's "Create new" presets Bedrock) and where to return
      // once it is set up.
      const next = laterSteps[0]?.id;
      if (next) {
        const onward = new URLSearchParams({ step: next });
        const choice = searchParams.get('choice') ?? searchParams.get('purpose');
        if (choice) onward.set('choice', choice);
        const returnTo = safeReturnTo(searchParams.get('return_to'));
        if (returnTo) onward.set('return_to', returnTo);
        navigate(`/credentials/${created.id}/edit?${onward.toString()}`, { replace: true });
        return;
      }
      // `replace`, so Back from the listing does not return to a create form
      // for a credential that now exists. `?id=` is what the listing scrolls
      // to and highlights.
      navigate(`/credentials?id=${created.id}`, { replace: true });
    },
  });

  const canSave =
    name.trim() !== '' &&
    spec !== undefined &&
    spec.fields
      .filter((field) => field.required && asked.has(field.name))
      .every((field) => (data[field.name] ?? '').trim() !== '');

  /* Typed-but-unsaved work is still work — and a half-typed API key is work
     nobody can retrieve. `create.isSuccess` gates the guards off once the POST
     lands, or leaving on success would prompt about what we just saved. */
  const dirty =
    !create.isSuccess &&
    (name.trim() !== '' || Object.values(data).some((value) => (value ?? '').trim() !== ''));
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  usePageHeader({ title: 'New Credential', icon: KeyRound, back: '/credentials' });
  // Named rather than inline: the hero's own back control is a plain `<Link>`,
  // which the leave-guard context never sees, so it takes the same function
  // through `PageHeader`'s `back.onClick`.
  const guardLeave = dirty
    ? (event: React.MouseEvent) => {
        if (!window.confirm('Discard this credential?')) event.preventDefault();
      }
    : null;

  useLeaveGuard(guardLeave);

  const connectsNext = laterSteps[0]?.action === 'authorize';

  return (
    <div className={DETAIL_PAGE_FRAME}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          back={{ to: '/credentials', label: 'Credentials', onClick: guardLeave ?? undefined }}
          sticky
          title="New credential"
          lede="One account or API key your agents can sign in with — stored encrypted."
          docs="user-guide/workspace/credentials"
          actions={
            /* `disabled` while incomplete rather than absent: a primary that
               materialises once you type is one you cannot find before you type. */
            <Button disabled={!canSave || create.isPending} onClick={() => create.mutate()}>
              {create.isPending
                ? 'Saving…'
                : connectsNext
                  ? 'Save & connect'
                  : laterSteps.length > 0
                    ? 'Save & continue setup'
                    : 'Save credential'}
            </Button>
          }
        />

        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            {types.isError && (
              <Notice
                tone="warn"
                title="Couldn’t load the credential types"
                actions={
                  <Button variant="ghost" size="sm" onClick={() => void types.refetch()}>
                    Retry
                  </Button>
                }
              >
                Without them there are no fields to fill in — retry, or refresh the page.
              </Notice>
            )}

            {create.isError && (
              <Notice tone="error" title="Couldn’t save that credential">
                {create.error instanceof Error ? create.error.message : 'Please try again.'}
              </Notice>
            )}

            <Section
              density="page"
              icon={KeyRound}
              title="Identity"
              description="What this credential is called, and which service it signs in to. The name is what you'll pick from when a server or a workflow asks for one."
            >
              <div className="flex flex-col gap-4 p-5">
                <Field htmlFor="cred-name" label="Name">
                  {(field) => (
                    <Input
                      {...field}
                      autoFocus
                      placeholder="e.g. Acme Slack"
                      value={name}
                      onChange={(event) => setName(event.target.value)}
                    />
                  )}
                </Field>
                <Field htmlFor="cred-type" label="Type" hint={spec?.description || undefined}>
                  <Select
                    value={type}
                    onValueChange={(value) => {
                      setType(value);
                      // The next type asks for different fields; carrying the
                      // last one's values over would post them under names the
                      // new spec never mentioned.
                      setData({});
                    }}
                  >
                    <SelectTrigger id="cred-type">
                      <SelectValue placeholder="Choose a type" />
                    </SelectTrigger>
                    <SelectContent>
                      {(types.data?.items ?? []).map((entry) => (
                        <SelectItem key={entry.type} value={entry.type}>
                          {entry.display_name}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </Field>
              </div>
            </Section>

            {types.isLoading && <Skeleton className="h-24 rounded" />}
            {spec &&
              createSteps.map((step) => (
                <SetupStepSection
                  key={step.id}
                  spec={spec}
                  step={step}
                  steps={steps}
                  idPrefix="cred"
                  values={data}
                  onChange={(field, value) => setData((prev) => ({ ...prev, [field]: value }))}
                />
              ))}

            {spec && laterSteps.length > 0 && (
              <Section
                density="page"
                icon={ListChecks}
                title="What happens next"
                description={
                  connectsNext
                    ? 'Saving sends you to sign in, then brings you back to your credentials.'
                    : 'Some of this credential can only be set up once it exists. Saving takes you to these steps, in order.'
                }
              >
                <ol className="flex flex-col gap-3 p-5">
                  {laterSteps.map((step) => (
                    <li key={step.id} className="flex flex-col gap-0.5">
                      <span className="text-sm font-semibold text-ink">
                        {stepTitle(steps, step)}
                      </span>
                      {step.description && (
                        <span className="text-sm text-ink-2">{step.description}</span>
                      )}
                    </li>
                  ))}
                </ol>
              </Section>
            )}
          </div>

          <div className={DETAIL_RAIL_SCROLLING}>
            <CredentialRailEmpty spec={spec} />
          </div>
        </div>
      </div>
    </div>
  );
}
