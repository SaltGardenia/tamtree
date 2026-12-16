/**
 * Derived facts for a knowledge-base card or table row — pure, so
 * zero-suppression, pluralisation and attention tone are unit-testable without
 * mounting anything (the listing benchmark's `lib/{kind}-card.ts` rule).
 *
 * The one judgement encoded here is **activity leads, errors follow**: a base
 * that is both indexing and holding a past failure is best described by what it
 * is doing now, and the failure is still there to read once it settles. That
 * rule predates this file — it was a comment on the old card — and it is worth
 * keeping in one tested place rather than two rendered ones.
 */

import type { KnowledgeBase } from '../api/knowledge';

export type AttentionTone = 'neutral' | 'warn';

/** A base earns a warning border only for something *true and actionable*: a
 *  document that failed to index. "Empty" is not a problem — it is a base
 *  someone made a minute ago. */
export function kbAttentionTone(kb: Pick<KnowledgeBase, 'error_document_count'>): AttentionTone {
  return kb.error_document_count > 0 ? 'warn' : 'neutral';
}

export interface CountChipSpec {
  count: number;
  label: string;
}

/**
 * The card's count chips, zero-suppressed.
 *
 * A `0 documents` chip is worse than no chip: it takes a row of space to say
 * the empty state already says. Pluralisation is decided here rather than by a
 * heuristic in the chip, per the benchmark.
 */
export function kbCountChips(
  kb: Pick<KnowledgeBase, 'document_count' | 'chunk_count'>,
): CountChipSpec[] {
  const chips: CountChipSpec[] = [];
  if (kb.document_count > 0) {
    chips.push({
      count: kb.document_count,
      label: kb.document_count === 1 ? 'document' : 'documents',
    });
  }
  if (kb.chunk_count > 0) {
    chips.push({ count: kb.chunk_count, label: kb.chunk_count === 1 ? 'passage' : 'passages' });
  }
  return chips;
}

export type KbActivity =
  | { kind: 'idle' }
  | { kind: 'working'; label: string }
  | { kind: 'failing'; label: string };

/** What this base is doing, in the words a person would use. Activity leads. */
export function kbActivity(
  kb: Pick<KnowledgeBase, 'active_document_count' | 'error_document_count'>,
): KbActivity {
  if (kb.active_document_count > 0) return { kind: 'working', label: 'Updating' };
  if (kb.error_document_count > 0) {
    return {
      kind: 'failing',
      label: `${kb.error_document_count} need${kb.error_document_count === 1 ? 's' : ''} attention`,
    };
  }
  return { kind: 'idle' };
}

/**
 * The embedding model a base's vectors were actually produced with, or `null`.
 *
 * `embed_model` is the provenance — `provider/model`, recorded on the first
 * successful ingest — and it is empty on a base nobody has indexed yet. That is
 * "not established", not "default", so it renders as an em dash rather than as
 * the configured `embed_profile`, which would claim a fact no ingest has proved.
 */
export function kbEmbeddingLabel(
  kb: Pick<KnowledgeBase, 'embed_model' | 'embed_profile'>,
): string | null {
  if (kb.embed_model) return kb.embed_model;
  return kb.embed_profile || null;
}

/** Milliseconds since the sweep last ran, or `null` for a base it never has. */
export function kbSyncAgeMs(
  kb: Pick<KnowledgeBase, 'last_synced_at'>,
  now: number = Date.now(),
): number | null {
  if (!kb.last_synced_at) return null;
  const at = Date.parse(kb.last_synced_at);
  return Number.isNaN(at) ? null : now - at;
}

const THIRTY_DAYS_MS = 30 * 24 * 60 * 60 * 1000;

/**
 * Whether this base has gone a month without a sync.
 *
 * A base whose sources are all uploads is **not** stale — nothing re-reads an
 * upload, so "never synced" is its permanent and correct state, and flagging it
 * would train people to ignore the tab. Only a base configured to sync on a
 * schedule can be overdue.
 */
export function kbIsStale(
  kb: Pick<KnowledgeBase, 'last_synced_at' | 'sync_frequency'>,
  now: number = Date.now(),
): boolean {
  if (kb.sync_frequency === 'manual') return false;
  const age = kbSyncAgeMs(kb, now);
  return age === null || age > THIRTY_DAYS_MS;
}

/** Case-folded substring over name and description — the benchmark's rule, and
 *  never a network round-trip. */
export function kbMatchesSearch(
  kb: Pick<KnowledgeBase, 'name' | 'description'>,
  needle: string,
): boolean {
  const trimmed = needle.trim().toLowerCase();
  if (!trimmed) return true;
  return (
    kb.name.toLowerCase().includes(trimmed) ||
    (kb.description ?? '').toLowerCase().includes(trimmed)
  );
}

/** Where a knowledge base opens — a draft back into its setup wizard, where
 *  it was left; anything else to its own page. */
export function kbHref(kb: Pick<KnowledgeBase, 'id' | 'status'>): string {
  return kb.status === 'draft' ? `/knowledge/new?draft=${kb.id}` : `/knowledge/${kb.id}`;
}

/** A draft's card line in place of its description: how far it got, and
 *  that nothing can use it yet. Steps are the wizard's five. */
export function kbDraftSummary(kb: Pick<KnowledgeBase, 'draft'>): string {
  const step = Math.min(Math.max(kb.draft?.step ?? 1, 1), 5);
  return `Setup ${step} of 5 steps done. Agents and workflows can’t use it until it’s finished.`;
}
