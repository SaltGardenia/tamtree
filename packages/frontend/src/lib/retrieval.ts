/**
 * Knowledge indexing 5.6: the retrieval digest a knowledge search's `observe`
 * event carries, read from the wire. No runtime imports, so the run reducer
 * (`editor/run.ts`) can use it.
 */

import type { SearchUsedConfig } from './knowledge';

/** 5.6: one passage an agent's search returned, as the run trace lists it:
 *  its citation number, where it came from and its score. Never its text. */
export interface RetrievalHit {
  n?: number;
  chunk_id?: string;
  document_id?: string;
  kb_id?: string;
  title?: string;
  page?: number;
  score?: number;
  is_context?: boolean;
}

/** 5.6: one knowledge search an agent ran, as its `observe` event carries it. */
export interface RetrievalDigest {
  query: string;
  kbs: { id: string; name: string }[];
  used: SearchUsedConfig;
  hits: RetrievalHit[];
}

/** The retrieval digest on a trace event's payload, or `null` for any other
 *  tool's result (and for a worker that predates 5.6). */
export function retrievalOf(payload: Record<string, unknown> | null | undefined): RetrievalDigest | null {
  const value = payload?.retrieval;
  if (!value || typeof value !== 'object') return null;
  const digest = value as Partial<RetrievalDigest>;
  if (typeof digest.query !== 'string' || !digest.used || typeof digest.used !== 'object') return null;
  return {
    query: digest.query,
    kbs: Array.isArray(digest.kbs) ? digest.kbs : [],
    used: digest.used,
    hits: Array.isArray(digest.hits) ? digest.hits : [],
  };
}

/** "Searched Support docs for “refunds”": the line a search reads as. */
export function retrievalHeadline(digest: RetrievalDigest): string {
  const names = digest.kbs.map((kb) => kb.name).filter(Boolean);
  const where =
    names.length > 0
      ? names.join(', ')
      : digest.kbs.length > 1
        ? `${digest.kbs.length} knowledge bases`
        : 'a knowledge base';
  return `Searched ${where} for “${digest.query}”`;
}
