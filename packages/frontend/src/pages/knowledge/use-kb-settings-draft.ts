import { useMutation } from '@tanstack/react-query';
import { useEffect, useState } from 'react';

import { useToast } from '../../components/ui';
import { useLeaveGuard } from '../../layouts/AppShell';
import { type KnowledgeBase, updateKnowledgeBase } from '../../lib/api/knowledge';
import {
  dirtySections,
  draftFromKb,
  draftIsValid,
  patchFromDraft,
  type SettingsDraft,
} from './knowledge-draft';

/** The page's one settings draft, its save, and the guards that stop
 *  unsaved edits being lost on the way out. Moved out of `KnowledgeDetailPage`. */
export function useKbSettingsDraft(kb: KnowledgeBase, invalidate: () => void) {
  const { toast } = useToast();
  // One draft for every setting on the page, replacing six independent
  // cards each with its own Save. Re-seeded whenever the stored record changes
  // — after a save, and after a poll brings back a base someone else edited —
  // but never while there are unsaved edits to lose.
  const [draft, setDraft] = useState<SettingsDraft>(() => draftFromKb(kb));
  const storedSignature = JSON.stringify(draftFromKb(kb));
  const [seededFrom, setSeededFrom] = useState(storedSignature);
  if (storedSignature !== seededFrom && dirtySections(kb, draft).length === 0) {
    setSeededFrom(storedSignature);
    setDraft(draftFromKb(kb));
  }
  const edit = (patch: Partial<SettingsDraft>) => setDraft((prev) => ({ ...prev, ...patch }));

  const draftDirty = dirtySections(kb, draft);
  const dirty = draftDirty.length > 0;
  const valid = draftIsValid(draft);

  const save = useMutation({
    mutationFn: () => updateKnowledgeBase(kb.id, patchFromDraft(kb, draft)),
    onSuccess: () => {
      invalidate();
      toast('Saved.', 'success');
    },
    onError: () => toast('Couldn’t save these settings.', 'error'),
  });

  // The shell reads this at click time; the listener covers reload and close.
  const guardLeave = dirty
    ? () => window.confirm('You have unsaved changes. Leave anyway?')
    : null;

  useLeaveGuard(guardLeave);
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  const discard = () => setDraft(draftFromKb(kb));
  return { draft, edit, discard, draftDirty, dirty, valid, save, guardLeave };
}
