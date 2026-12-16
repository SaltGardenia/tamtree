/**
 * Credentials API mirrors: `/api/credentials` CRUD, type registry, and
 * test-connection. Secrets are write-only — list/get return `has_secret` only.
 */

import { api } from './api';

export interface CredentialFieldSpec {
  name: string;
  label: string;
  secret: boolean;
  required: boolean;
  placeholder?: string | null;
  /** What the server writes on create when the field is left blank — a
   *  vendor's fixed authorize/token URL, say. The form folds such a field
   *  into "Advanced" so nobody retypes what the plugin already knows. */
  default?: string | null;
  /** Set by Tamtree when the credential is created (an AWS ExternalId) and
   *  never editable, so the form neither asks for it nor requires it. */
  generated?: boolean;
  /** Not a secret, but shown masked once saved (an AWS Role ARN). */
  masked?: boolean;
}

/** What the edit page may show of one stored field: the value of a plain
 *  field, `••••` and the last four characters of a masked one, nothing of a
 *  secret one. */
export interface StoredField {
  name: string;
  stored: boolean;
  preview?: string | null;
}

/** A field's stored value is shown as itself; a secret or masked one only
 *  as dots. */
export const showsStoredValue = (field: CredentialFieldSpec) => !field.secret && !field.masked;

/**
 * Credential setup: what a step shows. A closed vocabulary — the
 * page renders these and nothing else, so it never needs to know which
 * credential type it is looking at, and a contributed provider cannot put
 * markup on it.
 */
export type SetupBlock =
  | { kind: 'text'; body: string }
  | { kind: 'value'; label: string; value: string; copyable: boolean }
  | { kind: 'command'; label: string; value: string; placeholders: string[]; note?: string | null }
  | { kind: 'link'; label: string; url: string; primary: boolean }
  | { kind: 'download'; label: string; filename: string; body: string; media_type: string }
  | { kind: 'notice'; tone: 'info' | 'warn' | 'error'; title: string; body: string }
  | {
      kind: 'howto';
      title: string;
      items: { title: string; body: string; command?: string | null; placeholders: string[] }[];
    };

export interface SetupChoice {
  legend: string;
  options: { value: string; label: string; description: string }[];
  default: string;
  /** The credential field the choice is stored in. Unset, it lasts as long as
   *  the page. */
  field?: string | null;
}

/**
 * One step of a credential's setup. `/api/credentials/types` always sends the
 * *effective* steps — declared, or derived for a plain type (one create step
 * with every field, plus a sign-in step for OAuth) — so every type renders
 * through the same code.
 */
export interface CredentialSetupStep {
  id: string;
  title: string;
  description?: string | null;
  /** `create` renders on the new form, before the credential exists; `setup`
   *  after the save. */
  stage: 'create' | 'setup';
  fields: string[];
  blocks: SetupBlock[];
  provider?: string | null;
  choice?: SetupChoice | null;
  action?: 'authorize' | 'test' | null;
  done_when?: 'fields' | 'authorized' | 'never' | null;
}

export interface CredentialTypeSpec {
  type: string;
  display_name: string;
  description: string;
  icon?: string | null;
  auth_kind: string;
  fields: CredentialFieldSpec[];
  test_url_field?: string | null;
  setup?: CredentialSetupStep[] | null;
}

/** The type's steps; a spec from an older server has none, and reads as one
 *  create step with every field, which is what it would have derived. */
export function setupSteps(spec: CredentialTypeSpec): CredentialSetupStep[] {
  if (spec.setup && spec.setup.length > 0) return spec.setup;
  return [
    {
      id: 'secret',
      title: 'Secret',
      stage: 'create',
      fields: spec.fields.filter((field) => !field.generated).map((field) => field.name),
      blocks: [],
    },
  ];
}

export interface Credential {
  id: string;
  name: string;
  type: string;
  /**
   * From the credential's merged spec. Key OAuth affordances on this, never on
   * `type === 'oauth2'` — `google_api` and contributed types like
   * `linkedin_api` are OAuth with names of their own.
   */
  auth_kind?: string | null;
  has_secret: boolean;
  oauth_status?: string | null;
  /** The first setup step this credential has not done, or null when it is
   *  ready to use. The listing shows "Finish setup" from it. */
  setup_pending?: string | null;
  created_at: string;
  updated_at: string;
}

export interface CredentialCreate {
  name: string;
  type: string;
  data: Record<string, string>;
}

export interface CredentialUpdate {
  name?: string;
  data?: Record<string, string>;
}

export interface TestConnectionResult {
  ok: boolean;
  message: string;
  latency_ms: number;
}

/** What a passing Test found out beyond "it works". An AWS connection names
 *  whose keys or which role it reached, so the person can check that against
 *  the policy they attached; a bare "connected" adds nothing to "Working". */
export const probeDetail = (result: TestConnectionResult): string | undefined =>
  result.ok && result.message !== 'connected' ? result.message : undefined;

export const listCredentialTypes = () =>
  api<{ items: CredentialTypeSpec[] }>('/api/credentials/types');

export const listCredentials = () => api<{ items: Credential[] }>('/api/credentials');

export const createCredential = (body: CredentialCreate) =>
  api<Credential>('/api/credentials', { method: 'POST', body });

export const updateCredential = (id: string, body: CredentialUpdate) =>
  api<Credential>(`/api/credentials/${id}`, { method: 'PUT', body });

/**
 * Rejects with a 409 when MCP servers still use this credential — the message
 * names them. Pass `force` to delete anyway, which unlinks every one of those
 * servers and leaves them making unauthenticated calls.
 */
export const deleteCredential = (id: string, force = false) =>
  api<void>(`/api/credentials/${id}${force ? '?force=true' : ''}`, { method: 'DELETE' });

/** Merge fields into the stored data — a setup step saves only its own. */
export const patchCredentialData = (id: string, data: Record<string, string>) =>
  api<Credential>(`/api/credentials/${id}/data`, { method: 'PATCH', body: { data } });

/** Which fields are stored, and what of each may be shown. Never a secret. */
export const getStoredFields = (id: string) =>
  api<StoredField[]>(`/api/credentials/${encodeURIComponent(id)}/fields`);

/** What one setup step shows for this credential, given the step's choice. */
export const getSetupStep = (id: string, step: string, choice?: string) =>
  api<SetupBlock[]>(
    `/api/credentials/${encodeURIComponent(id)}/setup/${encodeURIComponent(step)}` +
      (choice ? `?choice=${encodeURIComponent(choice)}` : ''),
  );

export const testCredential = (id: string) =>
  api<TestConnectionResult>(`/api/credentials/${id}/test`, { method: 'POST' });

/** Browser redirect to start OAuth2 authorization for a stored credential. */
export const oauthAuthorizeUrl = (id: string) => `/api/credentials/${id}/authorize`;

/**
 * A page that sends someone off to make a connection ("Create new" on a
 * Bedrock model) passes `return_to`, and the credential pages carry it through
 * to the save. Only a path inside this app is honoured: a `return_to` naming
 * another origin would turn the credential form into an open redirect.
 */
export function safeReturnTo(value: string | null): string | null {
  if (!value || !value.startsWith('/') || value.startsWith('//') || value.startsWith('/\\')) {
    return null;
  }
  return value;
}

/** Back to the page that asked for a new connection, with it chosen. */
export function withConnection(returnTo: string, id: string): string {
  return `${returnTo}${returnTo.includes('?') ? '&' : '?'}connection=${encodeURIComponent(id)}`;
}
