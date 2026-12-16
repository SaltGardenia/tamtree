/**
 * /credentials/:id/edit — renaming a credential, replacing its secret, and
 * finishing its setup.
 *
 * This replaces `CredentialsPage`'s second `SlidePanel`, "Rotate key", which
 * could do exactly one of the two things this page does. Rotating on a page is
 * the same work with the room to say what it costs (nothing: every server
 * linked to the credential keeps its link), and renaming stops needing an API
 * client.
 *
 * **There is no `GET /api/credentials/:id` mirror**, so the record comes out of
 * the `['credentials']` list the listing already caches — one query, shared, and
 * a direct visit fetches it the same way. A missing id is a real state here
 * (deleted in another tab, a stale bookmark) and gets its own empty state
 * rather than a spinner that never resolves.
 *
 * **Below Identity are the type's setup steps** (credential setup,
 * 0008), in order — the same steps the new form started, so an AWS role's
 * handshake and an OAuth sign-in render here through one component, with no
 * branch on the type.
 *
 * **Every field change merges** (`PATCH …/data`): only what was changed is
 * sent, and everything else stored stays as it is — replacing an API key no
 * longer means retyping its header name, and changing an AWS role's region
 * cannot wipe its ARN. `PUT` is left for the rename. A plain field shows its
 * stored value; a secret or masked one shows as dots, and stays unless typed
 * over.
 *
 * One primary saves all of it. A credential with setup steps stays on this
 * page after a save, because its next step — usually Test — is here.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { KeyRound, Plug } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import { useNavigate, useParams, useSearchParams } from 'react-router';

import {
  Button,
  DETAIL_COLUMN,
  DETAIL_GRID,
  DETAIL_PAGE_FRAME_STICKY,
  DETAIL_PAGE_WRAPPER,
  DETAIL_RAIL_SCROLLING,
  EmptyState,
  Field,
  IdentityTile,
  Identifier,
  Input,
  MetaBar,
  Notice,
  PageHeader,
  Section,
  Skeleton,
  StatusDot,
  StickyActionBar,
  Timestamp,
  useToast,
} from '../../components/ui';
import { useLeaveGuard, usePageHeader } from '../../layouts/AppShell';
import {
  getStoredFields,
  listCredentialTypes,
  listCredentials,
  oauthAuthorizeUrl,
  patchCredentialData,
  safeReturnTo,
  setupSteps,
  showsStoredValue,
  testCredential,
  updateCredential,
  withConnection,
  type Credential,
  type CredentialSetupStep,
  type CredentialTypeSpec,
  type StoredField,
  type TestConnectionResult,
} from '../../lib/api/credentials';
import { oauthStatusLabel } from '../../lib/credentials/credential-card';
import { CredentialRail } from './CredentialFields';
import { SetupStepSection, TestAction, stepAnchor, stepStatus } from './CredentialSetupStep';

const EMPTY_DATA: Record<string, string> = {};


export function CredentialEditPage() {
  const { id = '' } = useParams();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();
  // Set when another page sent someone here to finish a connection — a
  // model's "Create new" — or by the new form's save: which step to open, the
  // step's preset choice, and where to go back to with this credential chosen.
  // `purpose` is the pre-steps name for `choice`, still read for old links.
  const [searchParams, setSearchParams] = useSearchParams();
  const stepParam = searchParams.get('step');
  const choiceParam = searchParams.get('choice') ?? searchParams.get('purpose');
  const returnTo = safeReturnTo(searchParams.get('return_to'));

  const credentials = useQuery({ queryKey: ['credentials'], queryFn: listCredentials });
  const types = useQuery({ queryKey: ['credential-types'], queryFn: listCredentialTypes });
  // What is already saved, so a plain field (a region) shows its value and a
  // secret or masked one (an API key, a Role ARN) shows as dots.
  const storedFields = useQuery({
    queryKey: ['credential-fields', id],
    queryFn: () => getStoredFields(id),
  });
  const stored: Record<string, StoredField> = useMemo(
    () => Object.fromEntries((storedFields.data ?? []).map((field) => [field.name, field])),
    [storedFields.data],
  );

  const credential: Credential | undefined = credentials.data?.items.find(
    (entry) => entry.id === id,
  );
  const spec: CredentialTypeSpec | undefined = useMemo(
    () => types.data?.items.find((entry) => entry.type === credential?.type),
    [credential?.type, types.data?.items],
  );
  const steps: CredentialSetupStep[] = useMemo(() => (spec ? setupSteps(spec) : []), [spec]);
  const hasSetupSteps = steps.some((step) => step.stage === 'setup');
  /** The stored value of a field the page shows as itself, else undefined. */
  const storedValue = (name: string): string | undefined => {
    const field = spec?.fields.find((entry) => entry.name === name);
    const saved = stored[name];
    return field && showsStoredValue(field) && saved?.stored ? (saved.preview ?? '') : undefined;
  };
  const required = (field: string) =>
    spec?.fields.find((entry) => entry.name === field)?.required ?? false;

  const [name, setName] = useState<string | null>(null);
  // What has been typed into any step's fields; saved as a merge.
  const [edits, setEdits] = useState(EMPTY_DATA);
  const [choices, setChoices] = useState<Record<string, string>>({});
  const [probe, setProbe] = useState<TestConnectionResult | undefined>(undefined);

  // The stored name is the starting value, but only once — typing must not be
  // overwritten by a refetch of the list this page reads from.
  const nameValue = name ?? credential?.name ?? '';
  /** What to send: every field typed into that now differs from what is
   *  stored. An empty value is sent only to clear a stored, optional field
   *  shown as itself (a region); an empty secret means "keep it". */
  const changes: Record<string, string> = Object.fromEntries(
    Object.entries(edits).filter(([field, value]) => {
      if (value === storedValue(field)) return false;
      if (value.trim() !== '') return true;
      return storedValue(field) !== undefined && !required(field);
    }),
  );

  /** A step's choice: what was picked here, else the link's preset, else what
   *  the credential has stored, else the step's default — each only when it is
   *  one of the options. A provider step that asks nothing itself follows the
   *  nearest earlier step of the same provider that does, so an AWS role's
   *  "where to find the ARN" names the stack that the purpose picked in step 1
   *  creates. */
  const choiceFor = (step: CredentialSetupStep): string | undefined => {
    const asking = step.choice
      ? step
      : steps
          .slice(0, steps.indexOf(step))
          .reverse()
          .find((earlier) => earlier.choice && step.provider && earlier.provider === step.provider);
    if (!asking?.choice) return undefined;
    const { options, field } = asking.choice;
    const offered = (value?: string | null) =>
      options.find((option) => option.value === value)?.value;
    return (
      offered(choices[asking.id]) ??
      offered(choiceParam) ??
      offered(field ? stored[field]?.preview : undefined) ??
      asking.choice.default
    );
  };
  /** The choices somebody made — picked here, or preset by the link that led
   *  here — that are stored in a field and not stored yet. They ride along
   *  with a save: following a model's "Create new" and pasting the ARN records
   *  Bedrock without the radio ever being touched. A step still on its default
   *  records nothing; nobody chose it. */
  const unsavedChoices = (): Record<string, string> =>
    Object.fromEntries(
      steps.flatMap((step) => {
        const field = step.choice?.field;
        const made = step.choice?.options.find(
          (option) => option.value === (choices[step.id] ?? choiceParam),
        )?.value;
        return field && made && made !== stored[field]?.preview ? [[field, made]] : [];
      }),
    );

  /* Picking is saving, for a choice with a field: nothing else on the step is
     typed, so there is no Save to wait for. One write at a time (`scope`), so
     two quick picks land in the order they were made. The link's preset has
     had its say once something is picked, and leaves the URL so a reload shows
     the pick. */
  const storeChoice = useMutation({
    scope: { id: `credential-choice-${id}` },
    mutationFn: (change: Record<string, string>) => patchCredentialData(id, change),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ['credential-fields', id] }),
    onError: () => toast('Couldn’t save that choice. It is saved with your next change.', 'error'),
  });
  const pickChoice = (step: CredentialSetupStep, value: string) => {
    setChoices((prev) => ({ ...prev, [step.id]: value }));
    if (searchParams.has('choice') || searchParams.has('purpose')) {
      const next = new URLSearchParams(searchParams);
      next.delete('choice');
      next.delete('purpose');
      setSearchParams(next, { replace: true });
    }
    const field = step.choice?.field;
    if (field) storeChoice.mutate({ [field]: value });
  };

  // Open the step the link names, once the page has something to scroll to.
  useEffect(() => {
    if (!stepParam || !credential || !spec) return;
    document.getElementById(stepAnchor(stepParam))?.scrollIntoView?.({ block: 'start' });
  }, [stepParam, credential, spec]);

  const save = useMutation({
    mutationFn: async () => {
      let saved: Credential | undefined;
      const renamedNow = nameValue.trim() !== credential?.name;
      if (renamedNow) saved = await updateCredential(id, { name: nameValue.trim() });
      if (Object.keys(changes).length > 0) {
        saved = await patchCredentialData(id, { ...unsavedChoices(), ...changes });
      }
      return saved;
    },
    onSuccess: (updated) => {
      void queryClient.invalidateQueries({ queryKey: ['credentials'] });
      void queryClient.invalidateQueries({ queryKey: ['credential-setup', id] });
      void queryClient.invalidateQueries({ queryKey: ['credential-fields', id] });
      const rotated = Object.keys(changes).length > 0;
      setName(null);
      setEdits(EMPTY_DATA);
      const savedId = updated?.id ?? id;
      if (returnTo) {
        toast(
          `Saved. Back to where you were, with “${updated?.name ?? nameValue}” chosen.`,
          'success',
        );
        navigate(withConnection(returnTo, savedId), { replace: true });
        return;
      }
      if (hasSetupSteps) {
        // Its next step — usually Test — is on this page, so stay.
        toast(updated?.setup_pending ? 'Saved.' : 'Saved — now test it.', 'success');
        return;
      }
      toast(rotated ? 'Saved — every linked server keeps its connection.' : 'Saved.', 'success');
      navigate(`/credentials?id=${savedId}`, { replace: true });
    },
    onError: () => toast('Couldn’t save that credential. Try again.', 'error'),
  });

  const test = useMutation({
    mutationFn: () => testCredential(id),
    onSuccess: (result) => setProbe(result),
    onError: () => toast('Couldn’t reach that service — check the secret and try again.', 'error'),
  });

  const renamed = credential !== undefined && nameValue.trim() !== credential.name;
  const dirty = !save.isSuccess && (renamed || Object.keys(changes).length > 0);
  /* A required field typed empty would be refused (a merge may not blank
     one), so Save holds and the field says why. */
  const blanked = Object.keys(edits).filter(
    (field) => required(field) && edits[field].trim() === '' && storedValue(field) !== undefined,
  );
  const canSave = dirty && nameValue.trim() !== '' && blanked.length === 0;

  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  usePageHeader({
    title: credential?.name || 'Credential',
    icon: KeyRound,
    back: '/credentials',
  });
  // Named rather than inline: the hero's own back control is a plain `<Link>`,
  // which the leave-guard context never sees, so it takes the same function
  // through `PageHeader`'s `back.onClick`.
  const guardLeave = dirty
    ? (event: React.MouseEvent) => {
        if (!window.confirm('Discard these changes?')) event.preventDefault();
      }
    : null;

  useLeaveGuard(guardLeave);

  if (credentials.isError || types.isError) {
    return (
      <div className="p-8">
        <p className="text-sm text-danger-ink">Couldn’t load this credential.</p>
        <Button
          variant="ghost"
          className="mt-3"
          onClick={() => {
            void credentials.refetch();
            void types.refetch();
          }}
        >
          Retry
        </Button>
      </div>
    );
  }

  // A list still refetching may simply predate this credential (one made a
  // moment ago); "no longer exists" waits for the fresh one.
  if (credentials.isLoading || types.isLoading || (!credential && credentials.isFetching)) {
    return <CredentialEditSkeleton />;
  }

  if (!credential) {
    return (
      <div className={DETAIL_PAGE_FRAME_STICKY}>
        <div className={DETAIL_PAGE_WRAPPER}>
          <EmptyState
            title="That credential no longer exists."
            detail="It may have been removed from another tab or by someone else in this workspace."
            action={
              <Button variant="secondary" className="mt-4" onClick={() => navigate('/credentials')}>
                Back to credentials
              </Button>
            }
          />
        </div>
      </div>
    );
  }

  // Until its setup is finished the credential cannot work, so a test would
  // only report what the steps already say.
  const unfinished = Boolean(credential.setup_pending);

  const stepAction = (step: CredentialSetupStep) => {
    if (step.action === 'test') {
      return (
        <TestAction
          onTest={() => test.mutate()}
          testing={test.isPending}
          disabled={unfinished || dirty}
          probe={probe}
        />
      );
    }
    if (step.action === 'authorize') {
      const reconnect =
        credential.oauth_status === 'connected' || credential.oauth_status === 'expired';
      return (
        <div className="flex flex-wrap items-center gap-3">
          <Button
            variant={credential.oauth_status === 'connected' ? 'secondary' : 'primary'}
            icon={<Plug className="h-4 w-4" aria-hidden />}
            onClick={() => window.location.assign(oauthAuthorizeUrl(credential.id))}
          >
            {reconnect ? 'Reconnect' : 'Connect'}
          </Button>
          <span className="text-sm text-ink-2">{oauthStatusLabel(credential.oauth_status)}</span>
        </div>
      );
    }
    return undefined;
  };

  return (
    <div className={DETAIL_PAGE_FRAME_STICKY}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          back={{ to: '/credentials', label: 'Credentials', onClick: guardLeave ?? undefined }}
          sticky
          eyebrow={
            <MetaBar
              items={[
                <StatusDot
                  key="state"
                  tone={unfinished || !credential.has_secret ? 'warn' : 'good'}
                  label={
                    unfinished
                      ? 'Setup not finished'
                      : credential.has_secret
                        ? 'Secret saved'
                        : 'No secret'
                  }
                />,
                spec?.display_name ?? credential.type,
                ...(credential.oauth_status ? [oauthStatusLabel(credential.oauth_status)] : []),
                <Identifier key="id">{credential.id}</Identifier>,
                <span key="updated">
                  updated <Timestamp iso={credential.updated_at} format="relative" />
                </span>,
              ]}
            />
          }
          title={
            <span className="flex items-center gap-3">
              <IdentityTile id={credential.id} label={credential.name} />
              {credential.name}
            </span>
          }
          lede={
            hasSetupSteps
              ? 'Rename it, or work through its setup below.'
              : 'Rename it, or replace the secret it signs in with.'
          }
          actions={
            <>
              <Button
                variant="secondary"
                onClick={() => test.mutate()}
                disabled={test.isPending || unfinished}
              >
                {test.isPending ? 'Testing…' : 'Test connection'}
              </Button>
              <Button disabled={!canSave || save.isPending} onClick={() => save.mutate()}>
                {save.isPending ? 'Saving…' : 'Save changes'}
              </Button>
            </>
          }
        />

        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            {save.isError && (
              <Notice tone="error" title="Couldn’t save that credential">
                {save.error instanceof Error ? save.error.message : 'Please try again.'}
              </Notice>
            )}

            <Section
              density="page"
              icon={KeyRound}
              title="Identity"
              description="The name you pick this credential by when a server or a workflow asks for one. Renaming it changes nothing about what it can sign in to."
            >
              <div className="flex flex-col gap-4 p-5">
                <Field
                  htmlFor="cred-name"
                  label="Name"
                  error={
                    nameValue.trim() === '' ? 'A credential needs a name.' : undefined
                  }
                >
                  {(field) => (
                    <Input
                      {...field}
                      value={nameValue}
                      onChange={(event) => setName(event.target.value)}
                    />
                  )}
                </Field>
                <Field htmlFor="cred-type" label="Type" hint="A credential's type is fixed — add a new one to sign in a different way.">
                  {(field) => (
                    <Input {...field} value={spec?.display_name ?? credential.type} disabled readOnly />
                  )}
                </Field>
              </div>
            </Section>

            {spec ? (
              steps.map((step) => {
                // A step holding a secret says how a secret is replaced; any
                // other step keeps its own description.
                const holdsSecret = spec.fields.some(
                  (field) => step.fields.includes(field.name) && field.secret,
                );
                return (
                  <SetupStepSection
                    key={step.id}
                    spec={spec}
                    step={step}
                    steps={steps}
                    status={stepStatus(steps, step, credential.setup_pending)}
                    credentialId={credential.id}
                    idPrefix={`edit-${step.id}`}
                    description={
                      holdsSecret
                        ? 'A saved secret is never shown again — it shows as dots. Type a new value to replace it; anything you leave as it is keeps its saved value.'
                        : undefined
                    }
                    footnote={
                      holdsSecret
                        ? 'A replaced secret is a rotation, not a re-link: every MCP server and workflow already using this credential keeps working, with nothing to reconnect.'
                        : undefined
                    }
                    choice={choiceFor(step)}
                    onChoice={(value) => pickChoice(step, value)}
                    values={edits}
                    onChange={(field, value) => setEdits((prev) => ({ ...prev, [field]: value }))}
                    errorFor={(field) =>
                      blanked.includes(field) ? 'Required — it can be replaced, not cleared.' : undefined
                    }
                    stored={stored}
                    action={stepAction(step)}
                  />
                );
              })
            ) : (
              <Notice tone="warn" title="This credential's type is no longer registered">
                Its fields can’t be shown, so the secret can’t be replaced here. The extension
                that contributed the type may have been removed.
              </Notice>
            )}
          </div>

          <div className={DETAIL_RAIL_SCROLLING}>
            <CredentialRail credential={credential} spec={spec} probe={probe} />
          </div>
        </div>
      </div>

      <StickyActionBar
        visible={dirty}
        left={
          <span>
            You have unsaved changes.
            {blanked.length > 0 && ' A required field is empty — type a value, or discard.'}
          </span>
        }
        actions={
          <Button
            variant="ghost"
            onClick={() => {
              setName(null);
              setEdits(EMPTY_DATA);
            }}
          >
            Discard
          </Button>
        }
      />
    </div>
  );
}

/** The loaded layout's proportions, so nothing reflows when the record lands. */
function CredentialEditSkeleton() {
  return (
    <div className={DETAIL_PAGE_FRAME_STICKY}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <Skeleton className="h-9 w-64 rounded" />
        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            <Skeleton className="h-48 rounded" />
            <Skeleton className="h-64 rounded" />
          </div>
          <div className={DETAIL_RAIL_SCROLLING}>
            <Skeleton className="h-32 rounded" />
            <Skeleton className="h-24 rounded" />
          </div>
        </div>
      </div>
    </div>
  );
}
