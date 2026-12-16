/**
 * Global search: the client side of `GET /api/search` and
 * the member's recents (`/api/search/recent`).
 *
 * Recents are server-side, so they follow a member across devices. A
 * page records an open with `useRecordOpen`; the palette records the ones it
 * makes itself. Recording is fire-and-forget: a failed write must never get
 * in the way of opening the thing.
 */

import { useEffect } from 'react';
import {
  BookOpen,
  Bot,
  Boxes,
  Cpu,
  Gauge,
  GitBranch,
  Images,
  KeyRound,
  LayoutTemplate,
  ListChecks,
  ShieldCheck,
  Sparkles,
  Theater,
  type LucideIcon,
} from 'lucide-react';

import { api } from './api';

export type SearchKind =
  | 'flow'
  | 'agent'
  | 'run'
  | 'skill'
  | 'knowledge'
  | 'template'
  | 'persona'
  | 'model'
  | 'model_collection'
  | 'credential'
  | 'asset'
  | 'eval'
  | 'policy';

export interface SearchHit {
  kind: SearchKind;
  id: string;
  title: string;
  subtitle: string | null;
  /** HTML-escaped by the server, with `<mark>` as its only tag. Render it
   *  with `snippetParts`, never as HTML. */
  snippet_html: string | null;
  url: string;
  meta: Record<string, unknown>;
  score: number;
}

export interface SearchGroup {
  kind: SearchKind;
  label: string;
  total: number;
  items: SearchHit[];
}

export interface SearchResults {
  groups: SearchGroup[];
  took_ms: number;
}

export interface RecentHit {
  kind: SearchKind;
  id: string;
  title: string;
  subtitle: string | null;
  url: string;
  meta: Record<string, unknown>;
  opened_at: string;
}

/** Kind → what the palette shows for it. The icons match the rail's. */
export const SEARCH_KINDS: { kind: SearchKind; label: string; plural: string; icon: LucideIcon }[] = [
  { kind: 'flow', label: 'Workflow', plural: 'Workflows', icon: GitBranch },
  { kind: 'agent', label: 'Agent', plural: 'Agents', icon: Bot },
  { kind: 'run', label: 'Run', plural: 'Runs', icon: Gauge },
  { kind: 'skill', label: 'Skill', plural: 'Skills', icon: Sparkles },
  { kind: 'knowledge', label: 'Knowledge base', plural: 'Knowledge', icon: BookOpen },
  { kind: 'template', label: 'Template', plural: 'Templates', icon: LayoutTemplate },
  { kind: 'persona', label: 'Persona', plural: 'Personas', icon: Theater },
  { kind: 'model', label: 'Model', plural: 'Models', icon: Cpu },
  { kind: 'model_collection', label: 'Model collection', plural: 'Collections', icon: Boxes },
  { kind: 'credential', label: 'Credential', plural: 'Credentials', icon: KeyRound },
  { kind: 'asset', label: 'Asset', plural: 'Assets', icon: Images },
  { kind: 'eval', label: 'Eval suite', plural: 'Evals', icon: ListChecks },
  { kind: 'policy', label: 'Policy', plural: 'Policies', icon: ShieldCheck },
];

export function kindInfo(kind: SearchKind) {
  return SEARCH_KINDS.find((k) => k.kind === kind) ?? SEARCH_KINDS[0];
}

export function searchAll(
  q: string,
  options: { kinds?: SearchKind[]; limit?: number; offset?: number } = {},
): Promise<SearchResults> {
  const params = new URLSearchParams({ q });
  if (options.kinds?.length) params.set('kinds', options.kinds.join(','));
  if (options.limit) params.set('limit', String(options.limit));
  if (options.offset) params.set('offset', String(options.offset));
  return api<SearchResults>(`/api/search?${params.toString()}`);
}

export async function listRecent(limit = 8): Promise<RecentHit[]> {
  const body = await api<{ items: RecentHit[] }>(`/api/search/recent?limit=${limit}`);
  return body.items;
}

export function recordOpen(kind: SearchKind, id: string): void {
  api<void>('/api/search/recent', { method: 'POST', body: { kind, id } }).catch(() => {
    // A recent is a convenience: never surface a failure to record one.
  });
}

/** Record that this page's record was opened, once per id. */
export function useRecordOpen(kind: SearchKind, id: string | undefined): void {
  useEffect(() => {
    if (id) recordOpen(kind, id);
  }, [kind, id]);
}

/** Typed prefixes and the kind each picks; the kind's own key always works. */
const PREFIXES: Record<string, SearchKind> = {
  workflow: 'flow',
  kb: 'knowledge',
  collection: 'model_collection',
  cred: 'credential',
};

/** `flow:invoice` → kind `flow`, text `invoice`. Unknown prefixes are text. */
export function parseQuery(raw: string): { kind: SearchKind | null; text: string } {
  const match = /^\s*([a-z_]+):\s*(.*)$/i.exec(raw);
  if (!match) return { kind: null, text: raw.trim() };
  const word = match[1].toLowerCase();
  const kind = PREFIXES[word] ?? SEARCH_KINDS.find((k) => k.kind === word)?.kind;
  if (!kind) return { kind: null, text: raw.trim() };
  return { kind, text: match[2].trim() };
}

/** The `⌘↵` move for a hit, when its kind has one. Navigation only: the
 *  palette never starts work (a run page offers no "run again" either). */
export function secondaryAction(hit: {
  kind: SearchKind;
  id: string;
  meta: Record<string, unknown>;
}): { label: string; to: string } | null {
  const flowId = typeof hit.meta.flow_id === 'string' ? hit.meta.flow_id : null;
  switch (hit.kind) {
    case 'flow':
      return { label: 'See runs', to: `/runs?flow=${hit.id}` };
    case 'run':
    case 'eval':
      return flowId ? { label: 'Open workflow', to: `/flows/${flowId}/edit` } : null;
    default:
      return null;
  }
}

/** The window event the shell listens for to open the global palette. */
export const OPEN_GLOBAL_SEARCH = 'tamtree:global-search';

/** Open the global palette with `query` typed in, from anywhere (the editor's
 *  "Search everywhere" row). Dispatched on the next tick so a palette
 *  closing in the same click restores its focus first and the global one
 *  takes focus last. */
export function openGlobalSearch(query: string): void {
  setTimeout(() => window.dispatchEvent(new CustomEvent(OPEN_GLOBAL_SEARCH, { detail: { query } })), 0);
}

/** The `/search` page for a query, optionally on one kind's tab. */
export function searchPageUrl(query: string, kind?: SearchKind | null): string {
  const params = new URLSearchParams({ q: query });
  if (kind) params.set('kind', kind);
  return `/search?${params.toString()}`;
}

/** An absolute link to a hit, for `⌘C`. */
export function hitLink(url: string, origin = window.location.origin): string {
  return new URL(url, origin).toString();
}

const ENTITIES: Record<string, string> = {
  '&amp;': '&',
  '&lt;': '<',
  '&gt;': '>',
  '&quot;': '"',
  '&#x27;': "'",
  '&#39;': "'",
};

function decode(text: string): string {
  return text.replace(/&(amp|lt|gt|quot|#x27|#39);/g, (entity) => ENTITIES[entity] ?? entity);
}

/** A snippet as plain text runs, each marked or not, for React to render as
 *  text nodes and `<mark>` elements. Anything other than `<mark>` stays text. */
export function snippetParts(snippet: string): { text: string; marked: boolean }[] {
  const parts: { text: string; marked: boolean }[] = [];
  const pattern = /<mark>(.*?)<\/mark>/g;
  let last = 0;
  for (let match = pattern.exec(snippet); match; match = pattern.exec(snippet)) {
    if (match.index > last) parts.push({ text: decode(snippet.slice(last, match.index)), marked: false });
    parts.push({ text: decode(match[1]), marked: true });
    last = pattern.lastIndex;
  }
  if (last < snippet.length) parts.push({ text: decode(snippet.slice(last)), marked: false });
  return parts;
}
