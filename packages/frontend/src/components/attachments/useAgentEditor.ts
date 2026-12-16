/**
 * useAgentEditor — load one agent, hold its edit form, save it back. Lifted from
 * `AgentDetailPage` so that page and the canvas config drawer share a
 * single form implementation and a single set of cache invalidations.
 *
 * The invalidations are load-bearing beyond this hook: `['agent', id]` is the key
 * the canvas read-through strip fetches on, so a save anywhere refreshes the
 * canvas tiles for free — do not "tidy" them into a setQueryData.
 *
 * Note (step 5): a PATCH here activates immediately — agents have no
 * draft/publish gate today (the pre-existing server behavior). Both the page
 * and the drawer inherit that identically; if a gated flow lands, both get it
 * from this one place.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useState } from 'react';

import { getAgent, type AgentUpdate, updateAgent } from '../../lib/api/agents';
import type { PickerOption } from './PickerDialog';
import type { AttachmentItem } from './attachment-items';
import {
  type AgentFormListKey,
  type AgentFormState,
  isAgentFormDirty,
  toForm,
  toggleFormId,
  toUpdate,
} from './agent-form';

export interface AgentEditor {
  /** null until the agent has loaded. */
  form: AgentFormState | null;
  set: <K extends keyof AgentFormState>(key: K, value: AgentFormState[K]) => void;
  /** Curried for the pickers: `onToggle={toggle('tool_ids')}`. */
  toggle: (key: AgentFormListKey) => (value: string) => void;
  /**
   * Commit a picker's staged options into form state. Takes whole
   * options, not ids, so the new row can be named right away — the server
   * summaries that name the rest only arrive with the next load.
   */
  attach: (key: AgentFormListKey, picked: PickerOption[]) => void;
  /**
   * Names for attachments this session's pickers introduced, keyed by id. Merged
   * over the loaded agent's summaries when building rows.
   */
  picked: ReadonlyMap<string, AttachmentItem>;
  /** Throw the edits away and go back to the loaded agent (the Discard button). */
  discard: () => void;
  save: ReturnType<typeof useMutation<Awaited<ReturnType<typeof updateAgent>>, Error, void>>;
  /**
   * Restore — a separate mutation over the *same* `updateAgent`
   * PATCH `save` uses (one write path), not a bespoke restore endpoint.
   * Split from `save` rather than given an optional override parameter: a
   * `set(...)` call followed synchronously by `save.mutate()` would still
   * close over the *previous* render's `form` (React batches the state
   * update), so restoring through `save` would race and PATCH stale data.
   * `restore.mutate(update)` sidesteps that entirely — no form state is
   * involved, `useAgentEditor`'s existing effect re-syncs `form` from the
   * refetched agent once the invalidation lands.
   */
  restore: ReturnType<
    typeof useMutation<Awaited<ReturnType<typeof updateAgent>>, Error, AgentUpdate>
  >;
  agentQuery: ReturnType<typeof useQuery<Awaited<ReturnType<typeof getAgent>>, Error>>;
  /** The form differs from the loaded agent (drives the drawer's close guard). */
  dirty: boolean;
}

/**
 * The form half of `useAgentEditor`, without the record: `form` state plus the
 * three editors that write to it.
 *
 * Split out for `/agents/new`, which has every field and no `agentId` to load,
 * save or diff against. Both callers going through one implementation is the
 * point — `attach`'s two-step (name the row in `picked`, then append the id to
 * the list) is subtle enough that a second copy would drift, and the create
 * page needs it for exactly the same reason the detail page does: a
 * just-picked tool has no server summary to be named by yet.
 */
export function useAgentFormState(initial: AgentFormState | null = null) {
  const [form, setForm] = useState<AgentFormState | null>(initial);
  const [picked, setPicked] = useState<Map<string, AttachmentItem>>(new Map());

  const { set, toggle, attach } = useMemo(
    () => ({
      set: <K extends keyof AgentFormState>(key: K, value: AgentFormState[K]) =>
        setForm((prev) => (prev ? { ...prev, [key]: value } : prev)),
      toggle: (key: AgentFormListKey) => (value: string) =>
        setForm((prev) => (prev ? toggleFormId(prev, key, value) : prev)),
      attach: (key: AgentFormListKey, options: PickerOption[]) => {
        setPicked((prev) => {
          const next = new Map(prev);
          for (const option of options) {
            next.set(option.id, {
              id: option.id,
              name: option.name,
              detail: option.detail,
              badge: option.badge,
              // Carry the picker's grouping through: dropping it put every
              // just-picked tool in `AttachmentSection`'s nameless bucket
              // ("Other") until a reload re-read the agent's saved summaries.
              groupId: option.groupId,
              groupLabel: option.groupLabel,
            });
          }
          return next;
        });
        setForm((prev) => {
          if (!prev) return prev;
          const fresh = options.map((option) => option.id).filter((id) => !prev[key].includes(id));
          return fresh.length === 0 ? prev : { ...prev, [key]: [...prev[key], ...fresh] };
        });
      },
    }),
    [],
  );

  return { form, setForm, picked, set, toggle, attach };
}

export function useAgentEditor(agentId: string, enabled = true): AgentEditor {
  const queryClient = useQueryClient();
  const agentQuery = useQuery({
    queryKey: ['agent', agentId],
    queryFn: () => getAgent(agentId),
    enabled: enabled && Boolean(agentId),
  });

  const { form, setForm, picked, set, toggle, attach } = useAgentFormState();
  useEffect(() => {
    if (agentQuery.data) setForm(toForm(agentQuery.data));
  }, [agentQuery.data, setForm]);

  const invalidateAgent = () => {
    void queryClient.invalidateQueries({ queryKey: ['agent', agentId] });
    void queryClient.invalidateQueries({ queryKey: ['agents'] });
    // A save is a new agent version, which published flows now lag.
    void queryClient.invalidateQueries({ queryKey: ['agent-drift'] });
  };

  const save = useMutation({
    // `expected_version`: a save built from a form loaded at version N must
    // not land on top of N+1 written meanwhile (another tab, a teammate, an
    // import); the server answers 409 and the editor shows why.
    mutationFn: () =>
      updateAgent(agentId, {
        ...(form ? toUpdate(form) : {}),
        expected_version: agentQuery.data?.version,
      }),
    onSuccess: invalidateAgent,
  });

  const restore = useMutation({
    mutationFn: (update: AgentUpdate) => updateAgent(agentId, update),
    onSuccess: invalidateAgent,
  });

  const discard = () => {
    if (agentQuery.data) setForm(toForm(agentQuery.data));
  };

  const dirty = Boolean(form && agentQuery.data && isAgentFormDirty(form, agentQuery.data));

  return { form, set, toggle, attach, picked, discard, save, restore, agentQuery, dirty };
}
