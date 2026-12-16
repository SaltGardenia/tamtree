/**
 * Asset Library API mirrors: `/api/assets` — the workspace's
 * single home for binary content. Uploaded brand assets and workflow-generated
 * assets are one table, one API; provenance is derived (`created_by_run_id`
 * null ⇒ uploaded, else generated). Field names match the server's Pydantic
 * `AssetOut` — the JSON is the contract.
 */

import { api, ApiError, type ApiErrorBody } from './api';

/** The asset `kind` vocabulary (mirrors `tamtree_kernel.assets.ASSET_KINDS`). */
export const ASSET_KINDS = [
  'image',
  'video',
  'audio',
  'font',
  'logo',
  'banner',
  'other',
] as const;
export type AssetKind = (typeof ASSET_KINDS)[number];

/** Plain-language kind labels (no raw enum values in the UI). */
export const ASSET_KIND_LABEL: Record<AssetKind, string> = {
  image: 'Image',
  video: 'Video',
  audio: 'Audio',
  font: 'Font',
  logo: 'Logo',
  banner: 'Banner',
  other: 'File',
};

export type AssetSource = 'uploaded' | 'generated';

export interface Asset {
  id: string;
  name: string;
  kind: string;
  mime_type: string;
  size_bytes: number;
  metadata: Record<string, unknown>;
  source: AssetSource;
  created_by_run_id: string | null;
  content_hash: string | null;
  created_at: string;
  updated_at: string;
  /** Set while the asset is in the trash. */
  deleted_at?: string | null;
  /** When a run last saved or reached it. */
  last_used_at?: string | null;
  /** The folder it sits in; null is the library's top level. */
  folder?: string | null;
  /** When it leaves the library on its own (a knowledge upload's 24 hours). */
  expires_at?: string | null;
  /** When it is next deleted without anyone asking — trashed by its expiry
   *  or by retention, or purged from the trash. Null: it stays. */
  deletes_at?: string | null;
}

/** Where knowledge uploads wait to be indexed. Managed: files arrive from
 *  the knowledge wizard and leave 24 hours later. */
export const KNOWLEDGE_FOLDER = 'knowledge';
/** The `folder` filter value for the top level (files in no folder). */
export const ROOT_FOLDER = '/';

export interface AssetFolder {
  name: string;
  files: number;
  size_bytes: number;
  updated_at: string;
  next_expiry: string | null;
  managed: boolean;
}

export const listAssetFolders = () => api<{ items: AssetFolder[] }>('/api/assets/folders');

/**
 * "Deletes in 3 days" — when `deletes_at` says the library will drop this
 * file on its own, in the largest whole unit that reads naturally. `null`
 * when nothing is scheduled. Past-due reads as "Deletes soon": the hourly
 * sweep has not reached it yet.
 */
export function deletesInLabel(
  deletesAt: string | null | undefined,
  now: Date = new Date(),
): string | null {
  if (!deletesAt) return null;
  const ms = new Date(deletesAt).getTime() - now.getTime();
  if (Number.isNaN(ms)) return null;
  if (ms <= 0) return 'Deletes soon';
  const hours = ms / 3_600_000;
  if (hours < 1) return 'Deletes in under an hour';
  if (hours < 48) {
    const whole = Math.floor(hours);
    return `Deletes in ${whole} hour${whole === 1 ? '' : 's'}`;
  }
  const days = Math.floor(hours / 24);
  return `Deletes in ${days} days`;
}

/** List order: newest first (the default) or largest first. */
export type AssetOrder = 'newest' | 'largest';

/** Server-side list filters (`GET /api/assets`). Omitted fields are unset. */
export interface AssetFilters {
  kind?: string;
  source?: AssetSource;
  /** AND-matched — an asset must carry every tag. */
  tag?: string[];
  /** Free-text match against the asset name. */
  q?: string;
  created_after?: string;
  created_before?: string;
  /** Only the assets this run saved (flat list only). */
  run_id?: string;
  /** One folder by name, or `ROOT_FOLDER` for files in no folder. */
  folder?: string;
  order?: AssetOrder;
  limit?: number;
  offset?: number;
}

/** One output in the library (`GET /api/assets/groups`): every asset a run
 *  saved, or a single upload. `key` is the run id, else the lone asset's id. */
export interface AssetGroup {
  key: string;
  run_id: string | null;
  flow_id: string | null;
  flow_name: string | null;
  title: string;
  created_at: string;
  size_bytes: number;
  cover: Asset | null;
  items: Asset[];
}

function filterParams(filters: AssetFilters): URLSearchParams {
  const params = new URLSearchParams();
  if (filters.kind) params.set('kind', filters.kind);
  if (filters.source) params.set('source', filters.source);
  for (const tag of filters.tag ?? []) params.append('tag', tag);
  if (filters.q) params.set('q', filters.q);
  if (filters.created_after) params.set('created_after', filters.created_after);
  if (filters.created_before) params.set('created_before', filters.created_before);
  if (filters.run_id) params.set('run_id', filters.run_id);
  if (filters.folder) params.set('folder', filters.folder);
  if (filters.order && filters.order !== 'newest') params.set('order', filters.order);
  if (filters.limit != null) params.set('limit', String(filters.limit));
  if (filters.offset != null) params.set('offset', String(filters.offset));
  return params;
}

export function listAssets(filters: AssetFilters = {}) {
  const qs = filterParams(filters).toString();
  return api<{ items: Asset[] }>(`/api/assets${qs ? `?${qs}` : ''}`);
}

/** The library grouped by run, paged by group, with the total group count. */
export function listAssetGroups(filters: AssetFilters = {}) {
  const qs = filterParams(filters).toString();
  return api<{ items: AssetGroup[]; total: number }>(`/api/assets/groups${qs ? `?${qs}` : ''}`);
}


export interface FacetCount {
  value: string;
  count: number;
}

/** File counts per filter value (`GET /api/assets/facets`). Each dimension is
 *  counted under every other filter but not its own, so picking a kind leaves
 *  the other kinds counted; `tags` is the top tags under all filters. */
export interface AssetFacets {
  kinds: FacetCount[];
  sources: Record<AssetSource, number>;
  tags: FacetCount[];
}

export function getAssetFacets(filters: AssetFilters = {}) {
  // Counts are over the whole filtered library, not one page of it.
  const qs = filterParams({
    ...filters,
    limit: undefined,
    offset: undefined,
    run_id: undefined,
    order: undefined,
  }).toString();
  return api<AssetFacets>(`/api/assets/facets${qs ? `?${qs}` : ''}`);
}

export const getAsset = (id: string) => api<Asset>(`/api/assets/${id}`);

export interface AssetUploadFields {
  name?: string;
  kind?: string;
  /** Comma-separated convenience — merged into `metadata.tags` server-side. */
  tags?: string;
  /** A JSON object string. */
  metadata?: string;
  /** The folder to file it in. `knowledge` puts it on a 24-hour clock. */
  folder?: string;
}

/**
 * Multipart upload (`POST /api/assets`). Uses `fetch` directly rather than the
 * JSON `api()` helper: the body is `FormData`, and the browser must set the
 * `multipart/*; boundary=…` Content-Type itself. The studio client header still
 * rides along, and error envelopes parse into `ApiError` so the
 * page can show the server's 413 / validation copy legibly (post-R3 the server
 * rejects oversized/empty uploads early).
 */
export async function uploadAsset(file: File, fields: AssetUploadFields = {}): Promise<Asset> {
  const form = new FormData();
  form.append('file', file);
  if (fields.name) form.append('name', fields.name);
  if (fields.kind) form.append('kind', fields.kind);
  if (fields.tags) form.append('tags', fields.tags);
  if (fields.metadata) form.append('metadata', fields.metadata);
  if (fields.folder) form.append('folder', fields.folder);

  const response = await fetch('/api/assets', {
    method: 'POST',
    headers: { 'X-Tamtree-Client': 'studio' },
    credentials: 'same-origin',
    body: form,
  });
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
  return (await response.json()) as Asset;
}

export interface AssetUpdate {
  name?: string;
  metadata?: Record<string, unknown>;
  /** Move it; `null` for the top level. Moving a file out of `knowledge`
   *  keeps it (its clock stays behind). Nothing moves into `knowledge`. */
  folder?: string | null;
}

export const updateAsset = (id: string, body: AssetUpdate) =>
  api<Asset>(`/api/assets/${id}`, { method: 'PATCH', body });

/** Move an asset to the trash; `permanent` deletes it for good. */
export const deleteAsset = (id: string, { permanent = false }: { permanent?: boolean } = {}) =>
  api<void>(`/api/assets/${id}${permanent ? '?permanent=true' : ''}`, { method: 'DELETE' });

/** Move several assets (an output's files, a selection) to the trash. */
export const bulkDeleteAssets = (ids: string[]) =>
  api<{ trashed: string[] }>('/api/assets/bulk-delete', { method: 'POST', body: { ids } });

export const restoreAsset = (id: string) =>
  api<Asset>(`/api/assets/${id}/restore`, { method: 'POST' });

/** The trash, most recently deleted first. Totals cover the whole trash. */
export interface AssetTrash {
  items: Asset[];
  total_files: number;
  total_bytes: number;
  /** Trashed files are deleted for good after this many days. */
  purge_after_days: number;
}

export const listTrash = ({ limit, offset }: { limit?: number; offset?: number } = {}) => {
  const params = new URLSearchParams();
  if (limit != null) params.set('limit', String(limit));
  if (offset != null) params.set('offset', String(offset));
  const qs = params.toString();
  return api<AssetTrash>(`/api/assets/trash${qs ? `?${qs}` : ''}`);
};

export const emptyTrash = () =>
  api<{ purged: number }>('/api/assets/trash/empty', { method: 'POST' });

/** Output retention: run outputs not used for `retention_days` move to
 *  the trash. Null = off. `preview` answers for the asked-for days. */
export interface AssetRetention {
  retention_days: number | null;
  preview: { days: number; outputs: number; files: number; bytes: number } | null;
  keep_tag: string;
}

export const getRetention = (days?: number) =>
  api<AssetRetention>(`/api/assets/retention${days ? `?days=${days}` : ''}`);

export const setRetention = (retentionDays: number | null) =>
  api<AssetRetention>('/api/assets/retention', {
    method: 'PUT',
    body: { retention_days: retentionDays },
  });

/** What deleting one asset touches. `flows` is a lower bound: only literal
 *  `Load Asset` references are found. */
export interface AssetImpact {
  asset_id: string;
  name: string;
  size_bytes: number;
  run_count: number;
  run_ids: string[];
  flows: { id: string; name: string }[];
  load_by_name: 'unchanged' | 'repoints' | 'missing';
}

export function getDeleteImpact(ids: string[]) {
  const params = new URLSearchParams();
  for (const id of ids) params.append('ids', id);
  return api<{ items: AssetImpact[] }>(`/api/assets/delete-impact?${params.toString()}`);
}

/** The attachment-download URL for an asset's bytes. Same-origin, so
 *  session cookies ride along on both `<a download>` and `<img src>`. */
export const assetContentUrl = (id: string) => `/api/assets/${id}/content`;

/** A kind outside the vocabulary (a newer server, a hand-edited row) is
 *  title-cased rather than shown as the raw enum value. */
export function assetKindLabel(kind: string): string {
  return ASSET_KIND_LABEL[kind as AssetKind] ?? kind.charAt(0).toUpperCase() + kind.slice(1);
}

export function assetSourceLabel(source: AssetSource): string {
  return source === 'uploaded' ? 'Uploaded' : 'Generated';
}

/** The asset's tags, pulled from `metadata.tags` (the reserved convention). */
export function assetTags(asset: Asset): string[] {
  const tags = asset.metadata?.tags;
  return Array.isArray(tags) ? tags.filter((t): t is string => typeof t === 'string') : [];
}

/** Human-readable file size (1 KB = 1024 B). */
export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const units = ['KB', 'MB', 'GB', 'TB'];
  let value = bytes / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value >= 100 ? Math.round(value) : value.toFixed(1)} ${units[unit]}`;
}

/** The soonest `deletes_at` among some files — what an output with several
 *  files says about itself, since it starts going when its first file does. */
export function soonestDeletesAt(items: Pick<Asset, 'deletes_at'>[]): string | null {
  let soonest: string | null = null;
  for (const item of items) {
    if (!item.deletes_at) continue;
    if (soonest === null || new Date(item.deletes_at) < new Date(soonest)) soonest = item.deletes_at;
  }
  return soonest;
}
