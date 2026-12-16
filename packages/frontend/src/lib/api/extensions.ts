/**
 * `/api/extensions` mirrors — the generic extension inventory and
 * connection probe. Field names match the server's Pydantic models; the JSON is
 * the contract, as in `knowledge.ts`.
 *
 * This is what replaces per-vendor endpoints and per-vendor forms. Anything the
 * UI needs to render a connection form is on `manifest`, so adding a store or a
 * source is a manifest, not a release.
 */

import type { CredentialRequirement, ParamField } from '../../editor/types';
import { api } from './api';

/** URL family names — the entry-point group without its `tamtree.` prefix. */
export const EXTENSION_FAMILIES = [
  'nodes',
  'tools',
  'guardrails',
  'eval_judges',
  'memory_stores',
  'skill_sources',
  'knowledge_sources',
  'vector_stores',
  'embedding_providers',
  'rerankers',
  'credential_providers',
  'credential_types',
  // knowledge-plugins: where a KB's knowledge lives, and its stages.
  'knowledge_providers',
  'document_parsers',
  'chunkers',
  'chunk_enrichers',
  'query_transforms',
] as const;
export type ExtensionFamily = (typeof EXTENSION_FAMILIES)[number];

/** Which authoring tier answered. The UI shows this as provenance and must not
 *  branch on it for anything else — that is the whole point of the two-tier
 *  model. */
export type ExtensionTier = 'declarative' | 'code';

export interface ExtensionManifest {
  name: string;
  display_name: string;
  description: string;
  icon: string | null;
  /** Author-declared; a change without a bump is refused on write. */
  version: number;
  tier: ExtensionTier;
  /** "Built-in" | "Bring your own" — UI sectioning, from the manifest rather
   *  than a hardcoded list of vendors per section. */
  group_label: string | null;
  badges: string[];
  params: ParamField[];
  credentials: CredentialRequirement[];
  supports_probe: boolean;
  docs_url: string | null;
  /** Use-case card ids, a service it needs, and what it costs. */
  use_cases?: string[];
  requires_service?: { docker_profile: string | null; cloud_docs_url: string | null } | null;
  cost_hint?: 'free' | 'llm_per_chunk' | 'llm_per_query' | 'paid_api' | null;
}

export interface Extension {
  name: string;
  family: string;
  tier: ExtensionTier;
  manifest: ExtensionManifest;
  /** False when the manifest was synthesized because the implementation
   *  declares none — "not yet declared", not "declared minimally". */
  declared: boolean;
  capabilities: Record<string, unknown> | null;
  plugin: string | null;
  enabled: boolean;
  /** For a knowledge provider, this workspace's breaker state; else null. */
  health?: 'healthy' | 'degraded' | 'open' | null;
}

export interface ExtensionPage {
  items: Extension[];
}

export interface ProbeRequest {
  config: Record<string, unknown>;
  credential_id?: string | null;
}

export interface ProbeResult {
  ok: boolean;
  detail: string;
  capabilities: Record<string, unknown> | null;
  /** Declarative tier only — a code-tier probe runs the extension's own
   *  check and has no response to show, so these are null there. Seeing the
   *  records is the point: it is the only way an author can tell a right
   *  `record_path` from a wrong one before the spec ships. */
  status: number | null;
  sample_records: unknown[] | null;
  record_count_on_page: number | null;
}

export interface ExtensionOption {
  value: string;
  label: string;
}

export interface OptionsResult {
  options: ExtensionOption[];
  /** Records the vendor returned without the spec's `value_key`/`label_key`.
   *  Surfaced rather than swallowed — a silently short list sends an author
   *  looking in the wrong place. */
  skipped: number;
  truncated: boolean;
}

/** Populate one param's dropdown by calling the vendor's API.
 *
 *  `values` is the form's current state, so an operation may reference other
 *  declared params: pick a project, then list that project's boards. */
export function loadParamOptions(
  family: string,
  name: string,
  param: string,
  body: { values: Record<string, unknown>; credential_id?: string | null },
): Promise<OptionsResult> {
  return api<OptionsResult>(
    `/api/extensions/${encodeURIComponent(family)}/${encodeURIComponent(name)}` +
      `/options/${encodeURIComponent(param)}`,
    { method: 'POST', body },
  );
}

/** `family` omitted returns the union across every addressable family
 *  (an inventory view) — the per-family shape is unchanged either way. */
export function listExtensions(family?: ExtensionFamily | string): Promise<ExtensionPage> {
  return api<ExtensionPage>(
    family === undefined ? '/api/extensions' : `/api/extensions?family=${encodeURIComponent(family)}`,
  );
}

/** Validate a candidate connection before it is saved. Only offered when the
 *  manifest declares `supports_probe`; anything else is a 404 rather than a
 *  green tick nobody earned. */
export function probeExtension(
  family: string,
  name: string,
  body: ProbeRequest,
): Promise<ProbeResult> {
  return api<ProbeResult>(
    `/api/extensions/${encodeURIComponent(family)}/${encodeURIComponent(name)}/probe`,
    { method: 'POST', body },
  );
}
