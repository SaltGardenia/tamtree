/**
 * The model-profile form's fields — shared by `/models/new`, `/models/:id` and
 * `NewModelProfileDrawer`, so the three cannot drift. The drawer only ever
 * uses the create path (a drawer has no notion of "editing" a profile you
 * didn't open from), which is what `editingName` marks.
 *
 * Every row is a `Field`: it owns the label, the hint and the wiring between
 * them, which a bare `Label` + control pair left to each caller to remember.
 */

import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';

import {
  Field,
  Input,
  RadioGroup,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '../ui';
import { cn } from '../../lib/ui/utils';
import { listCredentials } from '../../lib/api/credentials';
import { listModelCollections } from '../../lib/api/model-collections';
import { PROVIDERS, providerFor } from '../../lib/model-providers';
import {
  MODALITIES,
  MODALITY_HINT,
  MODALITY_LABEL,
  type ModelProfile,
  type ModelProfileCreate,
  type Modality,
} from '../../lib/api/models';

/** Per-provider hint for the free-text Model field — the id format differs
 * enough between providers that one generic example misleads. OpenRouter is
 * the one users reliably get wrong: it wants the `vendor/model` id, not the
 * bare model name. */
const MODEL_PLACEHOLDERS: Record<string, string> = {
  bedrock: 'e.g. us.anthropic.claude-sonnet-4-5-20250929-v1:0',
  openrouter: 'e.g. anthropic/claude-sonnet-4.5 — vendor/model, from openrouter.ai/models',
};
const DEFAULT_MODEL_PLACEHOLDER = 'e.g. claude-sonnet-5';

/** How a Bedrock model signs in to AWS: through a shared `aws_role`
 *  connection, or with access keys stored on the model itself. */
export type AwsSignIn = 'role' | 'keys';

export const EMPTY_MODEL_PROFILE_FORM = {
  name: '',
  provider: 'anthropic',
  modality: 'chat',
  model: '',
  apiKey: '',
  baseUrl: '',
  region: '',
  /** A role is the recommended way in: no long-lived key is stored, and one
   *  connection serves every model in the workspace. */
  awsSignIn: 'role' as AwsSignIn,
  connectionId: '',
  awsAccessKeyId: '',
  awsSecretAccessKey: '',
  awsSessionToken: '',
  /** Which collections this model is in. A flat set — the model form answers
   *  "which collections", the collection's own page answers "in what order". */
  collectionIds: [] as string[],
};

export type ModelProfileFormState = typeof EMPTY_MODEL_PROFILE_FORM;

/**
 * A Bedrock profile needs the workspace's own way into AWS — an AWS role
 * connection or an access key pair; there is no fallback to the AI worker's
 * AWS identity. On an edit, `hasStoredKey` means the pair is already saved and
 * blank fields keep it (see `hasStoredAwsKeys`).
 */
export function modelProfileFormCanSave(
  form: ModelProfileFormState,
  { hasStoredKey = false }: { hasStoredKey?: boolean } = {},
): boolean {
  if (form.name.trim() === '' || form.model.trim() === '') return false;
  if (form.provider !== 'bedrock') return true;
  if (form.awsSignIn === 'role') return form.connectionId !== '';
  const keyId = form.awsAccessKeyId.trim() !== '';
  const secret = form.awsSecretAccessKey.trim() !== '';
  return keyId === secret && (keyId || hasStoredKey);
}

/** Whether blank key fields would keep a stored key: the profile has a
 *  credential of its own, not a pointer at a shared role connection. Switching
 *  a role-backed model to access keys has no stored pair to keep. */
export const hasStoredAwsKeys = (profile: ModelProfile): boolean =>
  profile.has_credential && profile.credential?.type !== 'aws_role';

/**
 * Build the request body shared by create and update. A Bedrock profile
 * brings the workspace's own SigV4 creds (stored encrypted) — never the
 * worker's AWS credential chain. Region is the
 * only param that ever rides in plaintext `params` — the secrets go in
 * `aws_credential`. On an update, blank credential fields simply aren't
 * sent, so the stored key is kept.
 */
export function composeModelProfileBody(
  form: ModelProfileFormState,
  /**
   * Whether this form manages collection membership.
   *
   * Defaults to **false**, and that default is the point: on an update the
   * server reads an absent `collection_ids` as "leave membership alone" and a
   * present one as the complete set — so a form that cannot edit collections
   * sending its empty default would silently drop the profile out of every
   * collection it is in. Only the two surfaces that render the picker say true.
   */
  { collections = false }: { collections?: boolean } = {},
): ModelProfileCreate {
  const isBedrock = form.provider === 'bedrock';
  const viaRole = isBedrock && form.awsSignIn === 'role';
  const awsCredential =
    isBedrock && !viaRole && form.awsAccessKeyId.trim()
      ? {
          aws_access_key_id: form.awsAccessKeyId.trim(),
          aws_secret_access_key: form.awsSecretAccessKey.trim(),
          ...(form.awsSessionToken.trim() ? { aws_session_token: form.awsSessionToken.trim() } : {}),
          ...(form.region.trim() ? { aws_region_name: form.region.trim() } : {}),
        }
      : null;
  return {
    name: form.name.trim(),
    provider: form.provider,
    modality: form.modality,
    model: form.model.trim(),
    params: isBedrock
      ? form.region.trim()
        ? { aws_region_name: form.region.trim() }
        : {}
      : form.baseUrl.trim()
        ? { base_url: form.baseUrl.trim() }
        : {},
    ...(collections ? { collection_ids: form.collectionIds } : {}),
    ...(viaRole
      ? form.connectionId
        ? { connection_id: form.connectionId }
        : {}
      : awsCredential
        ? { aws_credential: awsCredential }
        : form.apiKey.trim()
          ? { api_key: form.apiKey.trim() }
          : {}),
  };
}

/** Prefill the form from an existing profile. Credential fields stay blank —
 * the stored key is kept unless the user retypes one. */
export function modelProfileFormFromProfile(profile: ModelProfile): ModelProfileFormState {
  const params = profile.params ?? {};
  const role = profile.credential?.type === 'aws_role' ? profile.credential : null;
  return {
    name: profile.name,
    provider: profile.provider,
    modality: profile.modality || 'chat',
    model: profile.model,
    apiKey: '',
    baseUrl: typeof params.base_url === 'string' ? params.base_url : '',
    region: typeof params.aws_region_name === 'string' ? params.aws_region_name : '',
    // A Bedrock model already on keys stays on keys; anything else opens on
    // the recommended role.
    awsSignIn: !role && profile.provider === 'bedrock' && profile.has_credential ? 'keys' : 'role',
    connectionId: role?.id ?? '',
    awsAccessKeyId: '',
    awsSecretAccessKey: '',
    awsSessionToken: '',
    collectionIds: profile.collection_ids ?? [],
  };
}

/* "Create new" leaves the page, so what has been typed is parked in
   sessionStorage under the page's path and picked up when the credential pages
   send the person back with `?connection=`. Secrets are never parked: the
   person comes back to the role path, which needs none. */
const draftKey = (path: string) => `tamtree:model-draft:${path}`;

export function stashModelDraft(path: string, form: ModelProfileFormState): void {
  const parked: ModelProfileFormState = {
    ...form,
    apiKey: '',
    awsAccessKeyId: '',
    awsSecretAccessKey: '',
    awsSessionToken: '',
  };
  try {
    sessionStorage.setItem(draftKey(path), JSON.stringify(parked));
  } catch {
    // Storage blocked: coming back starts from the saved record instead.
  }
}

export function takeModelDraft(path: string): ModelProfileFormState | null {
  try {
    const raw = sessionStorage.getItem(draftKey(path));
    sessionStorage.removeItem(draftKey(path));
    return raw ? { ...EMPTY_MODEL_PROFILE_FORM, ...(JSON.parse(raw) as object) } : null;
  } catch {
    return null;
  }
}

/** The form as it is when a new role connection comes back to it. */
export const withReturnedConnection = (
  form: ModelProfileFormState,
  connectionId: string,
): ModelProfileFormState => ({ ...form, provider: 'bedrock', awsSignIn: 'role', connectionId });

/**
 * The AWS role connection a Bedrock model signs in through. It is shared:
 * other models and Cloud Function steps may use the same role, so the hint
 * says so and links to the connection, where its setup lives.
 *
 * "Create new" goes to the credential form with the type and the role's purpose (its setup step's choice) preset
 * and comes back here afterwards (`returnTo`). Without a page to return to —
 * the create drawer — it opens in a new tab instead, and the list refreshes
 * when the person comes back to this one.
 */
function AwsRoleConnectionField({
  formId,
  form,
  onChange,
  returnTo,
}: {
  formId: string;
  form: ModelProfileFormState;
  onChange: (form: ModelProfileFormState) => void;
  returnTo?: string;
}) {
  const credentials = useQuery({ queryKey: ['credentials'], queryFn: listCredentials });
  const roles = (credentials.data?.items ?? []).filter((item) => item.type === 'aws_role');
  const chosen = roles.find((item) => item.id === form.connectionId);
  const create = new URLSearchParams({ type: 'aws_role', choice: 'bedrock' });
  if (returnTo) create.set('return_to', returnTo);

  return (
    <Field
      htmlFor={`${formId}-aws-role`}
      label="AWS role connection"
      className="sm:col-span-2"
      hint={
        <>
          {chosen && (
            <>
              Shared: everything using{' '}
              <Link
                to={`/credentials/${chosen.id}/edit?step=create-role&choice=bedrock`}
                className="font-semibold text-brand-ink hover:underline"
              >
                {chosen.name}
              </Link>{' '}
              signs in to AWS the same way.{' '}
            </>
          )}
          <Link
            to={`/credentials/new?${create.toString()}`}
            className="font-semibold text-brand-ink hover:underline"
            {...(returnTo
              ? { onClick: () => stashModelDraft(returnTo, form) }
              : { target: '_blank', rel: 'noopener noreferrer' })}
          >
            Create new AWS role connection
          </Link>
        </>
      }
    >
      <Select
        value={form.connectionId || undefined}
        onValueChange={(value) => onChange({ ...form, connectionId: value })}
      >
        <SelectTrigger id={`${formId}-aws-role`}>
          <SelectValue
            placeholder={
              credentials.isLoading
                ? 'Loading…'
                : roles.length === 0
                  ? 'No AWS role connections yet'
                  : 'Choose a connection'
            }
          />
        </SelectTrigger>
        <SelectContent>
          {roles.map((role) => (
            <SelectItem key={role.id} value={role.id}>
              {role.name}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </Field>
  );
}

/**
 * Which collections this model belongs to, as toggles.
 *
 * **Membership here; order on the collection's page.** A scoped reversal of
 * "one editable home per control": membership is a flat set, and asking "which
 * collections is this model in" from the model is the natural question — but
 * *position* decides which model a collection tries first, and a form that
 * could set it from two places would let saving a model silently re-point every
 * agent routing through that collection. So joining always appends to the tail,
 * and the hint says where the order lives.
 *
 * Filtered to the form's modality, because the server refuses the mismatch
 * (422 `modality_mismatch`) — offering a collection that cannot accept this
 * model would be an option whose only outcome is an error.
 */
function CollectionChips({
  formId,
  modality,
  selected,
  onToggle,
}: {
  formId: string;
  modality: string;
  selected: string[];
  onToggle: (id: string) => void;
}) {
  const collections = useQuery({
    queryKey: ['model-collections'],
    queryFn: listModelCollections,
  });
  const eligible = (collections.data?.items ?? []).filter(
    (collection) => collection.modality === modality,
  );

  return (
    <Field
      htmlFor={`${formId}-collections`}
      label="Collections"
      className="sm:col-span-2"
      hint="Order — and which model a collection tries first — is set on the collection."
    >
      {eligible.length === 0 ? (
        <p className="text-sm text-ink-3">
          {collections.isLoading ? (
            'Loading…'
          ) : (
            <>
              No collections take {MODALITY_LABEL[modality as Modality] ?? modality} models yet.{' '}
              <Link to="/model-collections" className="font-semibold text-brand-ink hover:underline">
                Make one →
              </Link>
            </>
          )}
        </p>
      ) : (
        <div id={`${formId}-collections`} role="group" aria-label="Collections" className="flex flex-wrap gap-1.5">
          {eligible.map((collection) => {
            const on = selected.includes(collection.id);
            return (
              <button
                key={collection.id}
                type="button"
                aria-pressed={on}
                onClick={() => onToggle(collection.id)}
                className={cn(
                  'rounded-full border px-3 py-1 text-sm transition-[border-color,background-color]',
                  'focus-visible:outline-none focus-visible:shadow-[0_0_0_3px_var(--brand-ring)]',
                  on
                    ? 'border-brand bg-brand-soft font-semibold text-brand-ink'
                    : 'border-line-2 bg-surface text-ink-2 hover:border-line-strong hover:bg-nested',
                )}
              >
                {collection.name}
              </button>
            );
          })}
        </div>
      )}
    </Field>
  );
}

export function ModelProfileFields({
  formId,
  form,
  onChange,
  onSubmit,
  error,
  editingName,
  showCollections = false,
  returnTo,
}: {
  formId: string;
  form: ModelProfileFormState;
  onChange: (form: ModelProfileFormState) => void;
  onSubmit: () => void;
  error?: string | null;
  /** Set while editing an existing profile — shows the "leave blank to keep
   *  the saved key" note `ModelsPage` shows today. `NewModelProfileDrawer`
   *  never sets this. */
  editingName?: string;
  /** Off in the ≤3-field create drawer, which is deliberately the shortest path
   *  to a working model — it tells you afterwards that the model is in no
   *  collection, rather than asking a question you have no context for yet. */
  showCollections?: boolean;
  /** This page's path, which "Create new AWS role connection" returns to with
   *  the new connection chosen. Unset in the drawer, which has no page of its
   *  own to come back to. */
  returnTo?: string;
}) {
  const provider = providerFor(form.provider);
  const isBedrock = form.provider === 'bedrock';
  const modelPlaceholder = MODEL_PLACEHOLDERS[form.provider] ?? DEFAULT_MODEL_PLACEHOLDER;

  return (
    <form
      id={formId}
      onSubmit={(event) => {
        event.preventDefault();
        onSubmit();
      }}
    >
      {editingName && (
        <p className="mb-4 text-sm text-ink-2">
          Editing <span className="font-medium text-ink">{editingName}</span>.
          {/* A role-backed model has no key of its own to keep. */}
          {!(isBedrock && form.awsSignIn === 'role') &&
            ' Leave the credential fields blank to keep the saved key.'}
        </p>
      )}
      <div className="grid gap-4 sm:grid-cols-2">
        <Field
          htmlFor={`${formId}-name`}
          label="Name"
          hint="What you'll pick this model by, in plain language."
        >
          {(field) => (
            <Input
              {...field}
              placeholder="e.g. Fast drafts"
              value={form.name}
              onChange={(event) => onChange({ ...form, name: event.target.value })}
            />
          )}
        </Field>
        {/* Plain-children `Field`: the id belongs on `SelectTrigger`, not on the
            composite's root, so the function form has nothing to hand it. */}
        <Field htmlFor={`${formId}-provider`} label="Provider">
          <Select value={form.provider} onValueChange={(value) => onChange({ ...form, provider: value })}>
            <SelectTrigger id={`${formId}-provider`}>
              <SelectValue placeholder="Choose a provider" />
            </SelectTrigger>
            <SelectContent>
              {PROVIDERS.map((entry) => (
                <SelectItem key={entry.value} value={entry.value}>
                  {entry.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Field>
        <Field htmlFor={`${formId}-model`} label="Model">
          {(field) => (
            <Input
              {...field}
              placeholder={modelPlaceholder}
              value={form.model}
              onChange={(event) => onChange({ ...form, model: event.target.value })}
            />
          )}
        </Field>
        <Field
          htmlFor={`${formId}-modality`}
          label="What is this model for?"
          hint={MODALITY_HINT[form.modality as Modality] ?? ''}
        >
          <Select
            value={form.modality}
            onValueChange={(value) => onChange({ ...form, modality: value })}
          >
            <SelectTrigger id={`${formId}-modality`} aria-label="What is this model for?">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {MODALITIES.map((entry) => (
                <SelectItem key={entry} value={entry}>
                  {MODALITY_LABEL[entry]}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Field>
        {showCollections && (
          <CollectionChips
            formId={formId}
            modality={form.modality}
            selected={form.collectionIds}
            onToggle={(id) =>
              onChange({
                ...form,
                collectionIds: form.collectionIds.includes(id)
                  ? form.collectionIds.filter((entry) => entry !== id)
                  : [...form.collectionIds, id],
              })
            }
          />
        )}
        {provider?.needsKey ? (
          <Field htmlFor={`${formId}-key`} label="API key">
            {(field) => (
              <Input
                {...field}
                type="password"
                placeholder="Paste the provider's API key"
                value={form.apiKey}
                onChange={(event) => onChange({ ...form, apiKey: event.target.value })}
              />
            )}
          </Field>
        ) : isBedrock ? (
          <>
            <RadioGroup<AwsSignIn>
              legend="Sign in to AWS with"
              className="sm:col-span-2"
              value={form.awsSignIn}
              onChange={(value) => onChange({ ...form, awsSignIn: value })}
              options={[
                {
                  value: 'role',
                  name: 'AWS role (recommended)',
                  description:
                    'Tamtree assumes a role in your account. No keys are stored, and one role serves every model.',
                },
                {
                  value: 'keys',
                  name: 'Access keys',
                  description: 'An IAM user’s access key, stored encrypted with this model.',
                },
              ]}
            />
            {form.awsSignIn === 'role' ? (
              <AwsRoleConnectionField
                formId={formId}
                form={form}
                onChange={onChange}
                returnTo={returnTo}
              />
            ) : (
              <>
                <Field htmlFor={`${formId}-aws-key`} label="AWS access key ID">
                  {(field) => (
                    <Input
                      {...field}
                      placeholder="AKIA…"
                      value={form.awsAccessKeyId}
                      onChange={(event) => onChange({ ...form, awsAccessKeyId: event.target.value })}
                    />
                  )}
                </Field>
                <Field htmlFor={`${formId}-aws-secret`} label="AWS secret access key">
                  {(field) => (
                    <Input
                      {...field}
                      type="password"
                      placeholder="Paste the secret access key"
                      value={form.awsSecretAccessKey}
                      onChange={(event) => onChange({ ...form, awsSecretAccessKey: event.target.value })}
                    />
                  )}
                </Field>
                <Field htmlFor={`${formId}-aws-token`} label="AWS session token (optional)">
                  {(field) => (
                    <Input
                      {...field}
                      type="password"
                      placeholder="For temporary credentials"
                      value={form.awsSessionToken}
                      onChange={(event) => onChange({ ...form, awsSessionToken: event.target.value })}
                    />
                  )}
                </Field>
              </>
            )}
            <Field htmlFor={`${formId}-region`} label="AWS region (optional)">
              {(field) => (
                <Input
                  {...field}
                  placeholder={
                    form.awsSignIn === 'role'
                      ? 'The connection’s region if left blank'
                      : 'us-east-1 if left blank'
                  }
                  value={form.region}
                  onChange={(event) => onChange({ ...form, region: event.target.value })}
                />
              )}
            </Field>
          </>
        ) : (
          // Keyless providers only: a keyed one authenticates with its bearer
          // key and LiteLLM knows its endpoint, and Bedrock derives its SigV4
          // endpoint from the region.
          //
          // An earlier version had briefly rendered this for keyed providers too, so a hosted
          // OpenAI-compatible embedding endpoint could take a key *and* an
          // address. That is main's call to make and main kept them exclusive
          // so this follows main. A gateway that needs both is still
          // reachable through the API, which sets no allowlist on `provider`.
          <Field htmlFor={`${formId}-url`} label="Server address (optional)">
            {(field) => (
              <Input
                {...field}
                placeholder="e.g. http://localhost:11434"
                value={form.baseUrl}
                onChange={(event) => onChange({ ...form, baseUrl: event.target.value })}
              />
            )}
          </Field>
        )}
      </div>
      {isBedrock && (
        <p className="mt-3 text-xs text-ink-3">
          {form.awsSignIn === 'role' ? (
            <>
              Bedrock runs on your own AWS account, through a role that may call{' '}
              <code>bedrock:InvokeModel</code>. The connection’s setup creates it.
            </>
          ) : (
            <>
              Bedrock runs on your own AWS account: enter an access key from an IAM user that may
              call <code>bedrock:InvokeModel</code> (stored encrypted).
            </>
          )}{' '}
          Enable model access for the model in your Bedrock console first.
        </p>
      )}
      {error && <p className="mt-3 text-sm text-danger-ink">{error}</p>}
    </form>
  );
}
