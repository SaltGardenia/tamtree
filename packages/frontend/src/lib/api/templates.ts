/**
 * Template packages: `/api/templates` mirrors
 * (`templates_api.py`). Packages travel base64-encoded in JSON (5 MB cap);
 * `inspect` is the read-only half of the import pipeline the wizard's
 * mapping step is built from, `import` installs everything as drafts.
 */

import { api, ApiError, type ApiErrorBody } from './api';
import type { StepKind } from '../../components/TemplateCover';

export interface TemplateResource {
  kind: string;
  name: string;
  display_name: string;
  /** Set on an EvalSuite — its case count. */
  test_cases?: number | null;
}

/** 7.3: whether the package ships test cases (the "Comes with tests"). */
export function comesWithTests(resources: TemplateResource[]): boolean {
  return resources.some((resource) => (resource.test_cases ?? 0) > 0);
}

export interface TemplateSecurity {
  skills_scanned_async: string[];
  code_nodes: string[];
  tools_expected: string[];
  policies_installed_as_advisory: string[];
}

/** What installing the package will let it do. Derived server-side
 *  from the validated specs, never from anything the publisher wrote. */
export interface TemplateGrants {
  endpoints: { host: string; resources: string[]; user_supplied: boolean }[];
  credentials: { type: string; resources: string[] }[];
  adds: { kind: string; name: string; version: number }[];
  settings: string[];
}

/** True when there is something to consent to. An empty summary means a
 *  pure-content package, which must not gain a confirmation step — a click
 *  people learn to dismiss is worse than no click at all. */
export const grantsAreEmpty = (grants: TemplateGrants | undefined): boolean =>
  !grants ||
  (grants.endpoints.length === 0 &&
    grants.credentials.length === 0 &&
    grants.adds.length === 0 &&
    grants.settings.length === 0);

/** What the workspace's own agent is missing relative to the
 *  package's. Agents only — `null` for every other kind. */
export interface TemplateAgentDelta {
  missing_skills?: string[];
  missing_policies?: string[];
  persona_conflict: boolean;
  /** `empty` | `additive` | `conflicting`. */
  verdict: string;
}

/** One package resource whose name is already taken here.
 *  `kind` is the snake_case wire spelling (`agent`, `knowledge_base`), which
 *  is also the first half of the `dispositions` key. */
export interface TemplateCollision {
  kind: string;
  package_name: string;
  existing_id: string;
  existing_name: string;
  /** `exact` | `normalized`. */
  match: string;
  /** `preferred` | `offered` | `gated` | `blocked` | `unavailable` — the last
   *  two mean reuse must not be offered at all. */
  reuse: string;
  reuse_blocked_reason?: string | null;
  delta?: TemplateAgentDelta | null;
  suggested_name: string;
  /** Promote mode offers to write the package's version
   *  onto this resource (a new draft for a workflow). It is then the default. */
  update?: boolean;
}

/** The wizard's answer for one collision. An *absent* key means
 *  rename-with-`_duplicate_name`, so sending the full map is equivalent to
 *  sending only the touched entries. */
export interface TemplateDisposition {
  /** `rename` | `reuse` | `update` (promote mode only). */
  action: string;
  /** For `rename`. */
  name?: string | null;
  /** For `reuse` and `update` — the existing resource's id. */
  target_id?: string | null;
  /** Mutates a resource the user owns, so never a default. */
  apply_delta?: boolean;
}

/** The `dispositions` map key — `"{kind}:{package_name}"`. */
export const collisionKey = (collision: TemplateCollision): string =>
  `${collision.kind}:${collision.package_name}`;

export interface TemplateInspection {
  name: string;
  version: string;
  description: string;
  resources: TemplateResource[];
  credentials: { slot: string; type: string }[];
  models: { slot: string; capability: string }[];
  plugins: { name: string; contracts: Record<string, string> }[];
  security: TemplateSecurity;
  grants?: TemplateGrants;
  /** Absent or empty in the common case, which is what keeps the
   *  two-click install two clicks. */
  collisions?: TemplateCollision[];
  /** Where an exported workflow came from. */
  source?: TemplatePackageSource | null;
  /** What the last import of this workflow here was connected to —
   *  only targets that still exist, so it is safe to pre-fill. */
  previous_bindings?: { credentials: Record<string, string>; models: Record<string, string> };
  /** Apps the workflow's App steps run; `present` is false when this
   *  workspace lacks one at a pinned version, which install refuses. */
  apps?: { slug: string; versions: number[]; present: boolean }[];
}

/** `metadata.source`, stamped by Export. `version` is null for a draft. */
export interface TemplatePackageSource {
  instance: string | null;
  flow_id: string;
  version: number | null;
  content_sha: string;
}

/** Plain import, or re-deploying a workflow (update the one already here). */
export type ImportMode = 'install' | 'promote';

/** One line of the post-import checklist. */
export interface ImportChecklistItem {
  kind: string;
  title: string;
  detail: string;
  done: boolean;
  flow_id?: string | null;
}

/** Exactly one of these source fields identifies the package. `workspace` is
 *  the workspace's own: a template this workspace published, by its catalog slug. `registry`
 *  is the registry's: an entry in the signed index, by its immutable id — never a URL,
 *  because the server resolves the id in the index it verified itself and
 *  checks the downloaded bytes against that index's digest. */
export interface TemplateSource {
  data_base64?: string;
  url?: string;
  gallery?: string;
  workspace?: string;
  registry?: string;
}

export interface TemplateImportResult {
  install_id: string;
  flows: Record<string, string>;
  agents: Record<string, string>;
  skills: Record<string, string>;
  personas: Record<string, string>;
  knowledge_bases: Record<string, string>;
  policies: Record<string, string>;
  /** `"{kind}:{slug}"` for what got a new draft or version instead of a copy. */
  updated?: string[];
  eval_suites?: Record<string, string>;
  /** 7.3: flow slug -> the first test case its shipped suite installed. */
  test_cases?: Record<string, string>;
  assets?: Record<string, string>;
  checklist?: ImportChecklistItem[];
}

/** 7.3: the editor link for an installed flow — on Test with its first shipped
 *  case when it came with tests (`?case=`, see `editor/test-data/use-test-with`). */
export function installedFlowHref(result: TemplateImportResult, flowId: string): string {
  const slug = Object.keys(result.flows).find((key) => result.flows[key] === flowId);
  const caseId = slug ? result.test_cases?.[slug] : undefined;
  return `/flows/${flowId}/edit${caseId ? `?case=${encodeURIComponent(caseId)}` : ''}`;
}

/** One row per `POST /api/templates/import` call. */
export interface TemplateInstallSummary {
  id: string;
  package_name: string;
  package_version: string;
  source_kind: 'gallery' | 'url' | 'file' | 'workspace' | 'registry';
  source_ref: string | null;
  /** The importer's display name, already resolved server-side — `null` for
   *  an api-key import or a since-deleted user. */
  imported_by_name: string | null;
  created_at: string;
  resource_count: number;
}

export interface TemplateInstallResource {
  kind: string;
  slug: string;
  resource_id: string;
  /** `null` when `exists` is `false` (tombstone) — the resource was
   *  deleted after import, so there is nothing left to name. */
  display_name: string | null;
  exists: boolean;
}

export interface TemplateInstallDetail extends TemplateInstallSummary {
  resources: TemplateInstallResource[];
}

export interface GalleryEntry {
  name: string;
  version: string;
  description: string;
}

export const listGallery = () => api<{ items: GalleryEntry[] }>('/api/templates/gallery');

/** /catalog spec: the enriched gallery, with readiness computed against
 *  this workspace. `source` + `name` together are `id`'s two halves
 *  (`"official/support-crew"`). */
export interface CatalogAuthor {
  name: string;
  url: string | null;
  /** Set only where the signed index attests a domain-verified
   *  publisher — `null` on every local tier and on every community entry. */
  verified_domain?: string | null;
}

/** The measurements. Registry tiers only; `null` on official and
 *  workspace, which is how the card knows to render a publisher line instead
 *  of a downloads count. Read `statsLine` in `lib/templates/template-card` before
 *  rendering any of these — the suppression rules are normative. */
export interface CatalogStats {
  downloads: number | null;
  downloads_90d: number | null;
  votes: number | null;
  vote_score: number | null;
  measured_at: string | null;
}

/** The degraded states as a value, not an inference. `disabled` and an
 *  empty vendor tier are different pages and the user is owed the difference. */
export type FederationState = 'ok' | 'stale' | 'unreachable' | 'unverified' | 'disabled';

export interface CatalogFederation {
  enabled: boolean;
  state: FederationState;
  /** Only on `stale` — how old the cache being rendered is. */
  age_seconds: number | null;
  generated_at: string | null;
}

export interface CatalogMissing {
  kind: 'credentials' | 'models' | 'plugins' | 'mcp' | 'knowledge';
  detail: string;
}

export interface CatalogRequires {
  credentials: { slot: string; type: string }[];
  models: { slot: string; capability: string }[];
  plugins: { name: string; contracts: Record<string, string> }[];
  mcp: { slot: string; description: string; tools: string[] }[];
  knowledge: { slot: string; description: string; embedder: string | null }[];
}

export type CatalogReadiness = 'ready' | 'needs-setup' | 'blocked';

/** Unlabelled, on the wire — the compact shape `TemplateCover` draws. */
export interface CatalogShape {
  kind: 'pipeline' | 'crew';
  nodes: { i: number; k: StepKind; g: string | null }[];
  edges: [number, number][];
  truncated: boolean;
}

export interface CatalogEntry {
  id: string; // "official/<name>" — source-scoped, matches the detail route
  name: string;
  version: string;
  title: string;
  description: string;
  summary: string;
  category: string;
  integrations: string[];
  primitives: string[];
  tags: string[];
  author: CatalogAuthor;
  license: string | null;
  homepage: string | null;
  trust: string;
  requires: CatalogRequires;
  readiness: CatalogReadiness;
  missing: CatalogMissing[];
  shape: CatalogShape | null;
  setup_minutes: number;
  package_url: string;
  /** Local tiers never carry stats; registry tiers do. */
  stats: CatalogStats | null;
  /** workspace tier only; `null` elsewhere. `published_by` gates the
   *  card's `Manage` action, and `template_id` is the row the unpublish route
   *  takes — `id` above is the display form (`workspace/<slug>`) the detail
   *  route uses, and the two are not interchangeable. */
  published_by?: string | null;
  template_id?: string | null;
  /** `published_at` drives the "New" rule and the workspace tier's
   *  "Published by Priya · 3 weeks ago"; `updated_at` is the detail hero's
   *  "updated 9 days ago". Both `null` on the bundled tier. */
  published_at?: string | null;
  updated_at?: string | null;
  /** Where "Vote on tamtree.dev" points, when the index publishes it. */
  vote_url?: string | null;
}

/** The five tabs are a view over one list — `trust` is the entry's own,
 *  and `all` is not a trust value. */
export type CatalogTrust = 'official' | 'workspace' | 'vendor' | 'community';

export interface TemplateDetail extends CatalogEntry {
  resources: TemplateResource[];
  readme: string;
}

/**
 * Which `TemplateSource` installs a given catalog entry — one function, because
 * the card and the detail page were each deriving it and the detail page's copy
 * was still sending every tier through `gallery`, which 404s on anything the
 * release image does not ship.
 *
 * The tiers are genuinely different acquisition paths, not one path with a
 * label: `gallery` reads the release image, `workspace` reads this workspace's
 * object store, and `registry` resolves the id against the signed index and
 * checks the downloaded bytes against its digest.
 */
export function installSourceFor(entry: CatalogEntry): TemplateSource {
  if (entry.trust === 'workspace') return { workspace: entry.package_url };
  if (entry.trust === 'vendor' || entry.trust === 'community') return { registry: entry.id };
  return { gallery: entry.name };
}

export interface CatalogPage {
  items: CatalogEntry[];
  federation: CatalogFederation;
}

export const listCatalog = () => api<CatalogPage>('/api/templates/catalog');

/** The community-catalog configuration. Readable by any member — the catalog
 *  page has to tell "off" from "empty" — and writable by owner/admin only. */
export interface RegistryConfig {
  enabled: boolean;
  url: string;
  url_is_override: boolean;
  default_url: string;
}

export const getRegistryConfig = () => api<RegistryConfig>('/api/templates/registry');

export const putRegistryConfig = (body: { enabled: boolean; url?: string | null }) =>
  api<RegistryConfig>('/api/templates/registry', { method: 'PUT', body });

export const getCatalogEntry = (source: string, name: string) =>
  api<TemplateDetail>(`/api/templates/${source}/${name}`);

/** "what did package X give me" — every install in this workspace,
 *  newest first. */
export const listInstalls = () =>
  api<{ items: TemplateInstallSummary[] }>('/api/templates/installs');

export const getInstall = (installId: string) =>
  api<TemplateInstallDetail>(`/api/templates/installs/${installId}`);

/** "where did this resource come from" — one recorded install, or a 404
 *  when this resource (or its workspace) has no provenance on record. */
export interface TemplateOrigin {
  install_id: string;
  package_name: string;
  package_version: string;
  slug: string;
  imported_at: string;
}

export const getOrigin = (kind: string, resourceId: string) =>
  api<TemplateOrigin>(`/api/templates/origin/${kind}/${resourceId}`);

export const inspectTemplate = (source: TemplateSource, mode: ImportMode = 'install') =>
  api<TemplateInspection>('/api/templates/inspect', {
    method: 'POST',
    body: { ...source, ...(mode === 'promote' ? { mode } : {}) },
  });

export const importTemplate = (
  source: TemplateSource,
  mappings: { credentials: Record<string, string>; models: Record<string, string> },
  /** Set once the installer has seen and confirmed the grants summary.
   *  The server refuses (422 `grants_not_acknowledged`) without it whenever the
   *  summary is non-empty, so this is a real gate rather than a UI courtesy. */
  acknowledgedGrants = false,
  /** The Names step's answers, keyed `"{kind}:{package_name}"`. Omitted
   *  from the body when empty, so the no-collision path sends exactly what it
   *  sent before. */
  dispositions: Record<string, TemplateDisposition> = {},
  /** workflow-promote: `promote` updates the workflow an earlier import
   *  created instead of adding a copy. Omitted when `install`. */
  mode: ImportMode = 'install',
) =>
  api<TemplateImportResult>('/api/templates/import', {
    method: 'POST',
    body: {
      ...source,
      ...mappings,
      acknowledged_grants: acknowledgedGrants,
      ...(Object.keys(dispositions).length > 0 ? { dispositions } : {}),
      ...(mode === 'promote' ? { mode } : {}),
    },
  });

/* --: publishing a flow into the workspace catalog ---------------------- */

/** One line of the modal's "what will be stripped" list, grouped by
 *  `kind`. The sentences are the server's — the export rules read back off
 *  the package it just built, so the list cannot claim a strip the exporter
 *  did not perform. */
export interface PublishStripped {
  kind: 'credentials' | 'knowledge' | 'triggers';
  detail: string;
}

/** The derivation, as the modal's starting form values. */
export interface PublishCatalogPrefill {
  title: string;
  category: string;
  summary: string;
  integrations: string[];
  primitives: string[];
  tags: string[];
  setup_minutes: number;
}

export interface PublishedTemplate {
  id: string;
  name: string;
  slug: string;
  version: string;
  published_by: string | null;
  published_at: string;
  updated_at: string;
}

export interface PublishPreview {
  flow_id: string;
  /** The package name and the catalog id it derives to — both fixed by the
   *  flow's name, neither editable here, and both what a slug collision is
   *  refused on. */
  name: string;
  slug: string;
  version: string;
  resources: TemplateResource[];
  stripped: PublishStripped[];
  catalog: PublishCatalogPrefill;
  shape: CatalogShape | null;
  /** The entry a republish would overwrite; `null` on a first publish. */
  published: Pick<PublishedTemplate, 'id' | 'name' | 'version' | 'published_by'> & {
    published_at: string;
  } | null;
}

/** What publishing this flow would carry, strip and be filed under. Read-only
 *  — it writes nothing and hands back no package bytes. */
export const getPublishPreview = (flowId: string) =>
  api<PublishPreview>(`/api/flows/${flowId}/publish-preview`);

/** Publish into the workspace tier. `catalog` carries only the fields the
 *  person actually edited: the server merges them over the derivation, so a
 *  field sent as `undefined` keeps its derived value rather than blanking it. */
export const publishTemplate = (flowId: string, catalog: Partial<PublishCatalogPrefill>) =>
  api<PublishedTemplate>('/api/templates/publish', {
    method: 'POST',
    body: { flow_id: flowId, ...(Object.keys(catalog).length > 0 ? { catalog } : {}) },
  });

/** The `Manage` action. Installed copies are unaffected — an install is a
 *  copy, not a link. */
export const unpublishTemplate = (templateId: string) =>
  api<PublishedTemplate>(`/api/templates/workspace/${templateId}`, { method: 'DELETE' });

/** The export download URL for a flow (same-origin; cookies ride along). */
/** `published` (the default) exports what is live and
 *  tested; `draft` the current draft; a number that exact version. */
export type ExportVersion = 'published' | 'draft' | number;

export interface FlowExportOptions {
  version?: ExportVersion;
  /** Carry the gate evaluation suites and their cases (opt-in). */
  includeEvals?: boolean;
}

export const flowExportUrl = (flowId: string, options: FlowExportOptions = {}) => {
  const params = new URLSearchParams();
  if (options.version !== undefined && options.version !== 'published') {
    params.set('version', String(options.version));
  }
  if (options.includeEvals) params.set('include_evals', 'true');
  const query = params.toString();
  return `/api/flows/${flowId}/export${query ? `?${query}` : ''}`;
};

/** What an export actually did — the version it took and anything the person
 *  downloading should know (an unpublished flow went as its draft). */
export interface FlowExportOutcome {
  /** A version number, or `draft`. */
  version: string;
  warnings: string[];
}

/**
 * Download a flow's template package as a browser file save. The response is
 * a zip, so this can't go through `api()` (which parses JSON) — but refusals
 * still arrive as error envelopes (422 `secret_material_found` when the
 * closure carries secret-looking text) and throw the same typed `ApiError`.
 */
export async function downloadFlowExport(
  flowId: string,
  options: FlowExportOptions = {},
): Promise<FlowExportOutcome> {
  const response = await fetch(flowExportUrl(flowId, options), { credentials: 'same-origin' });
  if (!response.ok) {
    let body: ApiErrorBody = { code: 'internal', message: response.statusText };
    try {
      const parsed = (await response.json()) as { error?: ApiErrorBody };
      if (parsed.error?.code) body = parsed.error;
    } catch {
      // non-JSON error body: keep the status-text fallback
    }
    throw new ApiError(response.status, body);
  }
  const disposition = response.headers.get('Content-Disposition') ?? '';
  const filename = /filename="([^"]+)"/.exec(disposition)?.[1] ?? 'template.zip';
  let warnings: string[] = [];
  try {
    const raw = response.headers.get('X-Tamtree-Export-Warnings');
    if (raw) warnings = JSON.parse(decodeURIComponent(raw)) as string[];
  } catch {
    // a malformed header is not worth failing a download that succeeded
  }
  const outcome: FlowExportOutcome = {
    version: response.headers.get('X-Tamtree-Export-Version') ?? 'draft',
    warnings,
  };
  const url = URL.createObjectURL(await response.blob());
  try {
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = filename;
    anchor.click();
  } finally {
    URL.revokeObjectURL(url);
  }
  return outcome;
}

/** Read a picked file into the base64 the import endpoints expect. */
export async function fileToBase64(file: File): Promise<string> {
  const buffer = await file.arrayBuffer();
  let binary = '';
  const bytes = new Uint8Array(buffer);
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}
