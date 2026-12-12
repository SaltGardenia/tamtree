/**
 * Knowledge indexing 5.7: "Choose where this knowledge lives", right after a
 * template installs.
 *
 * A template's knowledge base arrives with no storage, on purpose: a package
 * never decides where a customer's data goes (ADR D1). Until it has a home it
 * refuses documents and searches, so the workflow that came with it cannot
 * run. Rather than leave that to be discovered on the knowledge base's
 * Settings tab, the install's finish screen asks, once per base that still
 * needs it. Choosing is optional here; the same choice stays on the base's
 * own page.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { Link } from 'react-router';

import { ApiError } from '../../lib/api';
import {
  type KnowledgeBase,
  kbReadiness,
  listKnowledgeBases,
  updateKnowledgeBase,
} from '../../lib/knowledge';
import { StoragePicker, type StorageChoice } from '../knowledge/StoragePicker';
import { Button } from '../ui';

function StorageRow({ kb }: { kb: KnowledgeBase }) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [choice, setChoice] = useState<StorageChoice>({
    vector_store: '',
    vector_store_connection_id: null,
  });
  const save = useMutation({
    mutationFn: () =>
      updateKnowledgeBase(kb.id, {
        backing: 'vector_store',
        vector_store_connection_id: choice.vector_store_connection_id,
      }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ['knowledge-bases'] }),
  });

  if (save.isSuccess) {
    return (
      <li className="text-sm text-ink-2">
        “{kb.name}” has a home.{' '}
        <Link className="text-brand-ink hover:underline" to={`/knowledge/${kb.id}`}>
          Add documents
        </Link>
      </li>
    );
  }
  return (
    <li className="flex flex-col gap-2 rounded border border-line-2 p-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="flex-1 text-sm text-ink">
          Choose where “{kb.name}” lives
          <span className="block text-xs text-ink-3">
            It has no storage yet, so it can’t take documents or answer searches.
          </span>
        </span>
        {!open && (
          <Button size="sm" variant="secondary" onClick={() => setOpen(true)}>
            Choose storage
          </Button>
        )}
      </div>
      {open && (
        <>
          <StoragePicker value={choice} onChange={setChoice} idPrefix={`install-${kb.id}`} />
          {save.isError && (
            <p className="text-sm text-danger-ink" role="alert">
              {save.error instanceof ApiError ? save.error.message : 'Couldn’t save that choice.'}
            </p>
          )}
          <div className="flex justify-end gap-2">
            <Button size="sm" variant="ghost" onClick={() => setOpen(false)}>
              Later
            </Button>
            <Button
              size="sm"
              disabled={!choice.vector_store_connection_id || save.isPending}
              onClick={() => save.mutate()}
            >
              Save
            </Button>
          </div>
        </>
      )}
    </li>
  );
}

/** One row per installed knowledge base that still needs storage. Renders
 *  nothing when every one already has a home (or none was installed). */
export function ChooseKnowledgeStorage({ kbIds }: { kbIds: string[] }) {
  const bases = useQuery({
    queryKey: ['knowledge-bases'],
    queryFn: listKnowledgeBases,
    enabled: kbIds.length > 0,
  });
  // Kept from the first answer, so a row that was just saved stays in place
  // (saying it has a home) rather than vanishing when the list refetches.
  const [needing, setNeeding] = useState<KnowledgeBase[] | null>(null);
  if (needing === null && bases.data) {
    setNeeding(
      bases.data.items.filter(
        (kb) => kbIds.includes(kb.id) && kbReadiness(kb).state === 'unbound',
      ),
    );
  }
  if (!needing || needing.length === 0) return null;
  return (
    <section className="space-y-2" aria-label="Choose where knowledge lives">
      <p className="text-sm font-semibold text-ink">Choose where this knowledge lives</p>
      <ul className="space-y-2">
        {needing.map((kb) => (
          <StorageRow key={kb.id} kb={kb} />
        ))}
      </ul>
    </section>
  );
}
