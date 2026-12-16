/**
 * Derived facts about a model collection, for the cards and the table.
 *
 * Pure and JSX-free so zero-suppression, pluralisation and attention tone are
 * unit-testable without mounting anything — and so the card view and the table
 * view cannot disagree about what a collection *is*.
 */

import type { ModelCollection } from '../api/model-collections';
import { modalityLabel } from '../api/models';

export type CollectionTone = 'warn' | undefined;

/**
 * An empty collection is the one state worth flagging.
 *
 * It is selectable nowhere and, where something already names it, the run
 * quietly falls back to the workspace default — so the configuration says one
 * thing and the run does another. That is a problem about the record, which is
 * what `tone` is for; "has one model and no spare" is a choice, not a defect.
 */
export function collectionTone(collection: ModelCollection): CollectionTone {
  return collection.members.length === 0 ? 'warn' : undefined;
}

export interface CollectionChip {
  label: string;
  count: number | string;
  tone?: 'warn';
}

/**
 * The card's chip row. Zero counts are omitted rather than rendered as
 * `0 models` — except the one that *is* the finding, which says so in words.
 */
export function collectionChips(collection: ModelCollection): CollectionChip[] {
  const chips: CollectionChip[] = [];
  const models = collection.members.length;
  // "0 no models" said it twice; the warn chip's count is a mark, not a figure.
  if (models === 0) return [{ label: 'no models yet', count: '!', tone: 'warn' }];
  chips.push({ label: models === 1 ? 'model' : 'models', count: models });
  // Failover only exists where the collection cascades — counting spares
  // on an embedding collection would advertise a behaviour it does not have.
  const spares = models - 1;
  if (collection.modality === 'chat' && spares > 0) {
    chips.push({ label: spares === 1 ? 'backup' : 'backups', count: spares });
  }
  if (collection.used_by_agents > 0) {
    chips.push({
      label: collection.used_by_agents === 1 ? 'agent' : 'agents',
      count: collection.used_by_agents,
    });
  }
  return chips;
}

/** The head of the list — the model this collection resolves to. */
export function collectionDefaultName(collection: ModelCollection): string | null {
  return collection.members[0]?.name ?? null;
}

/** What the card's footer says about the collection's resting answer. */
export function collectionFooter(collection: ModelCollection): string {
  const head = collectionDefaultName(collection);
  if (head === null) return 'Falls back to the workspace default';
  return collection.modality === 'chat'
    ? `Starts with ${head}`
    : `Uses ${head} — ${modalityLabel(collection.modality).toLowerCase()} never fails over`;
}

export function collectionMatchesSearch(collection: ModelCollection, search: string): boolean {
  const needle = search.trim().toLowerCase();
  if (needle === '') return true;
  return (
    collection.name.toLowerCase().includes(needle) ||
    collection.slug.toLowerCase().includes(needle) ||
    collection.description.toLowerCase().includes(needle) ||
    // The member names too: "which collection has gpt-4o in it" is the question
    // this page is most often opened to answer.
    collection.members.some((member) => member.name.toLowerCase().includes(needle))
  );
}
