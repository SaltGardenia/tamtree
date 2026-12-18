/**
 * /models/:id — one model profile, on its own page.
 *
 * Edit used to happen in the listing's own create box: pressing Edit on a row
 * loaded that row into the form above the table, which meant the form's meaning
 * depended on state you could not see from the row you pressed, the primary
 * flipped to "Cancel", and testing a connection or reading who used a profile
 * happened somewhere else entirely.
 *
 * **The record is read out of the list query, not a route of its own.**
 * `/api/models` has no GET-by-id, and adding one would be a schema change, a
 * snapshot regeneration and a client rebuild for a workspace-scoped collection
 * of a few dozen rows. Sharing the `['model-profiles']` key with the listing
 * means arriving from it costs no request; a deep link costs one.
 *
 * Test connection is a hero secondary and its result lands in the rail: the
 * rail is read-only by construction, so the button cannot live there, and the
 * measurement it produces has no business in the form.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Cpu, MoreHorizontal, PlugZap, Trash2 } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import { useNavigate, useParams, useSearchParams } from 'react-router';

import {
  Badge,
  Button,
  ConfirmDialog,
  DETAIL_COLUMN,
  DETAIL_GRID,
  DETAIL_PAGE_FRAME_STICKY,
  DETAIL_PAGE_WRAPPER,
  DETAIL_RAIL_SCROLLING,
  EmptyState,
  IdentityTile,
  Menu,
  MenuContent,
  MenuItem,
  MenuTrigger,
  MetaBar,
  PageHeader,
  Section,
  Skeleton,
  StickyActionBar,
  Tooltip,
  SwitchRow,
  useToast,
} from '../../components/ui';
import {
  ModelProfileFields,
  composeModelProfileBody,
  hasStoredAwsKeys,
  modelProfileFormCanSave,
  modelProfileFormFromProfile,
  takeModelDraft,
  withReturnedConnection,
  type ModelProfileFormState,
} from '../../components/create/ModelProfileFields';
import { useLeaveGuard, usePageHeader } from '../../layouts/AppShell';
import { listAgents } from '../../lib/api/agents';
import { providerLabel } from '../../lib/model-providers';
import {
  deleteModelProfile,
  listModelProfiles,
  modalityLabel,
  testModelProfile,
  updateModelProfile,
  type TestConnectionResult,
} from '../../lib/api/models';
import { ModelRail } from './ModelRail';

const FORM_ID = 'model-detail-form';

export function ModelDetailPage() {
  const { id = '' } = useParams();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();

  const profiles = useQuery({ queryKey: ['model-profiles'], queryFn: listModelProfiles });
  const agents = useQuery({ queryKey: ['agents'], queryFn: listAgents });

  const profile = useMemo(
    () => profiles.data?.items.find((item) => item.id === id) ?? null,
    [profiles.data, id],
  );

  const [form, setForm] = useState<ModelProfileFormState | null>(null);
  /* Seeded during render, not in an effect. An effect leaves one render where
     the record has arrived and the form has not, which the not-found branch
     below reads as "deleted" and paints for a frame. Re-seeding is keyed on the
     id so a background refetch cannot throw away what has been typed since. */
  const [seededId, setSeededId] = useState<string | null>(null);
  /* Back from "Create new AWS role connection" with `?connection=`: the seed
     is what was typed before leaving, with the new connection chosen — unsaved,
     so the page reads dirty until Save. */
  const [searchParams, setSearchParams] = useSearchParams();
  const returned = searchParams.get('connection');
  if (profile && seededId !== profile.id) {
    setSeededId(profile.id);
    setForm(
      returned
        ? withReturnedConnection(
            takeModelDraft(`/models/${profile.id}`) ?? modelProfileFormFromProfile(profile),
            returned,
          )
        : modelProfileFormFromProfile(profile),
    );
  }
  useEffect(() => {
    if (returned && seededId) setSearchParams({}, { replace: true });
  }, [returned, seededId, setSearchParams]);

  const [result, setResult] = useState<TestConnectionResult | undefined>(undefined);
  const [confirmingDelete, setConfirmingDelete] = useState(false);

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ['model-profiles'] });
    void queryClient.invalidateQueries({ queryKey: ['models'] });
  };

  const save = useMutation({
    mutationFn: () => {
      if (!form) throw new Error('Nothing to save.');
      return updateModelProfile(id, composeModelProfileBody(form, { collections: true }));
    },
    onSuccess: (updated) => {
      setForm(modelProfileFormFromProfile(updated));
      invalidate();
      toast('Saved.', 'success');
    },
    onError: () => toast('Could not save this model.', 'error'),
  });

  /* Its own mutation rather than part of `save`: the switch is a one-click
     commit on a record you may be mid-edit on, and folding it into the form
     would make "make this the default" wait for a Save it has no business
     waiting for. */
  const setDefault = useMutation({
    mutationFn: (isDefault: boolean) => updateModelProfile(id, { is_default: isDefault }),
    onSuccess: invalidate,
    onError: () => toast('Could not change the workspace default.', 'error'),
  });

  const remove = useMutation({
    mutationFn: () => deleteModelProfile(id),
    onSuccess: () => {
      invalidate();
      toast('Model removed.', 'success');
      navigate('/models', { replace: true });
    },
    onError: () => toast('Could not remove this model.', 'error'),
  });

  /* A blank credential field means "keep the stored key", so it is never a
     change. Everything else compares against what the profile says — trimmed on
     both sides, because the form trims on save and a stored value with stray
     whitespace would otherwise read as dirty before anything was typed. */
  const dirty =
    profile !== null &&
    form !== null &&
    (form.name.trim() !== profile.name.trim() ||
      form.provider !== profile.provider ||
      form.modality !== (profile.modality || 'chat') ||
      form.model.trim() !== profile.model.trim() ||
      form.apiKey.trim() !== '' ||
      form.awsSignIn !== modelProfileFormFromProfile(profile).awsSignIn ||
      form.connectionId !== modelProfileFormFromProfile(profile).connectionId ||
      form.awsAccessKeyId.trim() !== '' ||
      form.awsSecretAccessKey.trim() !== '' ||
      form.awsSessionToken.trim() !== '' ||
      form.baseUrl.trim() !== modelProfileFormFromProfile(profile).baseUrl.trim() ||
      form.region.trim() !== modelProfileFormFromProfile(profile).region.trim() ||
      /* As a set: which collections, not what order they came back in. The
         server returns them ordered by collection name and the chips append in
         click order, so comparing sequences would call an untouched form dirty
         the moment someone toggled a chip off and back on. */
      [...form.collectionIds].sort().join(' ') !==
        [...profile.collection_ids].sort().join(' '));

  /* Saves before it probes when the form is dirty. The probe runs on a worker
     against the *stored* credential — `ModelResolver.test_connection` re-reads
     the row and decrypts whatever `p.credential_id` points at — so a key typed
     but not saved would silently test the previous one and report its failure
     as if it were the new key's. Nothing the form shows reaches the provider
     until it is persisted, so persist first. */
  const test = useMutation({
    mutationFn: async () => {
      if (dirty) {
        if (!form || !profile || !modelProfileFormCanSave(form, { hasStoredKey: hasStoredAwsKeys(profile) })) {
          toast('Fill in the required fields before testing.', 'error');
          return null;
        }
        /* `save` toasts its own failure; swallow it here so a save error is
           not followed by a misleading "could not reach this model". */
        const saved = await save.mutateAsync().catch(() => null);
        if (saved === null) return null;
      }
      return testModelProfile(id);
    },
    onSuccess: (probed) => {
      if (probed) setResult(probed);
    },
    onError: () => toast('Could not reach this model.', 'error'),
  });

  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  usePageHeader({ title: 'Model', icon: Cpu, back: '/models' });
  const guardLeave = dirty
    ? (event: React.MouseEvent) => {
        if (!window.confirm('Discard your changes?')) event.preventDefault();
      }
    : null;
  useLeaveGuard(guardLeave);

  if (profiles.isLoading) return <ModelDetailSkeleton />;

  if (profiles.isError) {
    return (
      <div className="p-8">
        <p className="text-sm text-danger-ink">Couldn’t load this model.</p>
        <Button className="mt-3" variant="ghost" onClick={() => void profiles.refetch()}>
          Retry
        </Button>
      </div>
    );
  }

  if (!profile || !form) {
    return (
      <div className={DETAIL_PAGE_FRAME_STICKY}>
        <div className={DETAIL_PAGE_WRAPPER}>
          <EmptyState
            title="This model no longer exists."
            detail="It may have been removed from another tab."
            action={
              <Button className="mt-4" variant="secondary" onClick={() => navigate('/models')}>
                Back to models
              </Button>
            }
          />
        </div>
      </div>
    );
  }

  return (
    <div className={DETAIL_PAGE_FRAME_STICKY}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          sticky
          back={{ to: '/models', label: 'Models', onClick: guardLeave ?? undefined }}
          eyebrow={
            <MetaBar
              items={[
                `${providerLabel(profile.provider)} · ${profile.model}`,
                modalityLabel(profile.modality),
                profile.credential?.type === 'aws_role'
                  ? `AWS role · ${profile.credential.name}`
                  : profile.has_credential
                    ? 'Key saved'
                    : 'No key',
                profile.is_default && <Badge key="default" tone="brand">Workspace default</Badge>,
              ]}
            />
          }
          title={
            <span className="flex items-center gap-3">
              <IdentityTile id={profile.id} label={profile.name} />
              {profile.name}
            </span>
          }
          actions={
            <>
              <Button
                variant="secondary"
                icon={<PlugZap className="h-4 w-4" aria-hidden />}
                disabled={test.isPending}
                onClick={() => test.mutate()}
              >
                {test.isPending
                  ? 'Testing…'
                  : /* Says so when it will save first, so the button never
                       commits the form behind your back. */
                    dirty
                    ? 'Save & test'
                    : 'Test connection'}
              </Button>
              <Menu>
                <Tooltip content={`More actions for ${profile.name}`}>
                  <MenuTrigger asChild>
                    <Button
                      variant="icon"
                      aria-label={`More actions for ${profile.name}`}
                      icon={<MoreHorizontal size={15} aria-hidden />}
                    />
                  </MenuTrigger>
                </Tooltip>
                <MenuContent align="end">
                  <MenuItem
                    danger
                    icon={<Trash2 className="h-4 w-4" aria-hidden />}
                    onSelect={() => setConfirmingDelete(true)}
                  >
                    Remove model
                  </MenuItem>
                </MenuContent>
              </Menu>
              <Button
                disabled={
                  !dirty ||
                  !modelProfileFormCanSave(form, { hasStoredKey: hasStoredAwsKeys(profile) }) ||
                  save.isPending
                }
                onClick={() => save.mutate()}
              >
                {save.isPending ? 'Saving…' : 'Save changes'}
              </Button>
            </>
          }
        />

        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            <Section
              density="page"
              icon={Cpu}
              title="The model"
              description={
                form.provider === 'bedrock' && form.awsSignIn === 'role'
                  ? 'Which provider to call, which model to ask for, and the AWS role connection that gets you in.'
                  : 'Which provider to call, which model to ask for, and the credential that gets you in. Leave the credential fields blank to keep the key already stored.'
              }
            >
              <div className="p-5">
                <ModelProfileFields
                  formId={FORM_ID}
                  form={form}
                  onChange={setForm}
                  onSubmit={() => save.mutate()}
                  showCollections
                  editingName={profile.name}
                  returnTo={`/models/${profile.id}`}
                  error={
                    save.isError
                      ? save.error instanceof Error
                        ? save.error.message
                        : 'Something went wrong.'
                      : null
                  }
                />
              </div>
            </Section>

            <Section
              density="page"
              icon={PlugZap}
              title="Workspace default"
              description="The model anything that hasn’t been given one of its own will use. Exactly one profile holds it."
            >
              <div className="p-5">
                {/* Committed on the click, not on Save — see `setDefault`. */}
                <SwitchRow
                  id="model-default"
                  label={`Use ${profile.name} by default`}
                  description="Turning this on takes the default away from whichever profile holds it now."
                  checked={profile.is_default}
                  disabled={setDefault.isPending}
                  onCheckedChange={(checked) => setDefault.mutate(checked)}
                />
              </div>
            </Section>
          </div>

          <div className={DETAIL_RAIL_SCROLLING}>
            <ModelRail
              profile={profile}
              result={result}
              testing={test.isPending}
              agents={agents.data?.items}
              agentsLoaded={agents.isSuccess}
            />
          </div>
        </div>
      </div>

      <StickyActionBar
        visible={dirty}
        left={
          <span>
            You have unsaved changes.
            {!modelProfileFormCanSave(form, { hasStoredKey: hasStoredAwsKeys(profile) }) &&
              (!form.name.trim() || !form.model.trim()
                ? ' A model needs both a name and a model id.'
                : form.awsSignIn === 'role'
                  ? ' A Bedrock model needs an AWS role connection.'
                  : ' A Bedrock model needs both an AWS access key ID and a secret access key.')}
          </span>
        }
        actions={
          <Button variant="ghost" onClick={() => setForm(modelProfileFormFromProfile(profile))}>
            Discard
          </Button>
        }
      />

      <ConfirmDialog
        isOpen={confirmingDelete}
        onClose={() => setConfirmingDelete(false)}
        onConfirm={() => remove.mutate()}
        title={`Remove “${profile.name}”?`}
        description="Anything still pointing at this profile falls back to the workspace default. The stored key is deleted with it."
        confirmLabel="Remove model"
        danger
        isConfirming={remove.isPending}
      />
    </div>
  );
}

function ModelDetailSkeleton() {
  return (
    <div className={DETAIL_PAGE_FRAME_STICKY}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <Skeleton className="h-9 w-64" />
        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            <Skeleton className="h-80 w-full" />
            <Skeleton className="h-32 w-full" />
          </div>
          <div className={DETAIL_RAIL_SCROLLING}>
            <Skeleton className="h-32 w-full" />
            <Skeleton className="h-32 w-full" />
            <Skeleton className="h-24 w-full" />
          </div>
        </div>
      </div>
    </div>
  );
}
