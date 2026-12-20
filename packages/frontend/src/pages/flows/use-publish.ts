import { useRef, useState, type Dispatch, type MutableRefObject, type SetStateAction } from 'react';
import { useMutation, type UseQueryResult } from '@tanstack/react-query';

import { activateAfterPublish, activationOnGateSettled } from '../../editor/publish/PublishNoteDialog';
import type { FlowDefinition } from '../../editor/types';
import {
  activateFlow,
  deactivateFlow,
  publishFlow,
  updateFlow,
  waitingDigestItems,
  type PublishStatus,
  type StudioFlow,
} from '../../lib/api/flows';

/** What the editor page hands its publish. */
export interface PublishInput {
  flowId: string;
  /** The canvas's latest definition, saved before the publish. */
  draft: MutableRefObject<FlowDefinition | null>;
  flowQuery: Pick<UseQueryResult<StudioFlow>, 'data'>;
  baseFor: () => { base_revision_id?: string | null };
  adoptBase: (flow: StudioFlow) => void;
  saveChildren: () => Promise<string[]>;
  markPersisted: (sent: FlowDefinition | null) => void;
  onFlowChanged: (flow: StudioFlow) => void;
  onGateSettled: () => void;
  setRefusal: Dispatch<SetStateAction<unknown>>;
  onWriteError: (error: unknown) => void;
  toast: (message: string, kind: 'error') => void;
}

/** The editor's publish and its Active switch: the "What changed?" note,
 *  publishing the draft (children saved, never published), switching Active as
 *  the note dialog asked (after a promotion gate's verdict when there is one),
 *  and asking first before turning off a flow whose digests hold items. */
export function usePublish({
  flowId,
  draft,
  flowQuery,
  baseFor,
  adoptBase,
  saveChildren,
  markPersisted,
  onFlowChanged,
  onGateSettled,
  setRefusal,
  onWriteError,
  toast,
}: PublishInput) {
  /* Publish asks "What changed?" last, after any warning has been
     answered; the answer rides on a ref so every path into `publish` sends it. */
  const [noteOpen, setNoteOpen] = useState(false);
  const [publishNote, setPublishNote] = useState('');
  const publishNoteRef = useRef('');
  /* The dialog's Activate answer, held while a promotion gate decides
     whether the version goes live at all — `activateAfterPublish`'s
     verdict, applied when the gate reports `published`. */
  const activateOnGate = useRef<boolean | null>(null);
  /* Digest: turning off a flow whose digests hold items keeps them —
     they go out on the next activation — and that is worth saying first. */
  const [confirmDeactivate, setConfirmDeactivate] = useState<{
    items: number;
    digests: string[];
  } | null>(null);

  /* The variable is the dialog's Activate answer; only `onSuccess` reads it. */
  const publish = useMutation<
    { flow: StudioFlow; definitionAtPublish: FlowDefinition | null },
    unknown,
    boolean | null | void
  >({
    mutationFn: async () => {
      // Publish what's on the canvas: persist the draft first. A deliberate
      // publish of a code-managed flow overrides the guard (the banner is shown).
      const definitionAtPublish = draft.current;
      if (definitionAtPublish) {
        adoptBase(
          await updateFlow(flowId, {
            definition: definitionAtPublish,
            override_managed: flowQuery.data?.managed_by === 'code',
            ...baseFor(),
          }),
        );
      }
      /* Children are persisted too, but **publishing stays the parent's own
         action** — a child is published from its own editor. That is a real
         semantic and not an omission: the frame previews the child's *draft*
         while the engine runs its *published* version, which is what the frame
         header's `Draft` chip is there to say. */
      await saveChildren();
      return { flow: await publishFlow(flowId, publishNoteRef.current), definitionAtPublish };
    },
    onSuccess: ({ flow, definitionAtPublish }, activate) => {
      setRefusal(null);
      setPublishNote('');
      publishNoteRef.current = '';
      markPersisted(definitionAtPublish);
      onFlowChanged(flow);
      const next = activateAfterPublish(activate ?? null, flow.is_active);
      if (next === null) return;
      /* A gated version isn't live yet — switching it on now would arm the
         old version's triggers. Wait for the gate's verdict. */
      if (flow.publish_status === 'pending_gate') activateOnGate.current = next;
      else void onToggleActive(next);
    },
    onError: onWriteError,
  });

  /** The note dialog's Publish: sends the note as written and the Activate answer. */
  const publishWithNote = (activate: boolean | null) => {
    setNoteOpen(false);
    publishNoteRef.current = publishNote;
    publish.mutate(activate);
  };

  const toggleActive = useMutation({
    mutationFn: (next: boolean) => (next ? activateFlow(flowId) : deactivateFlow(flowId)),
    onSuccess: onFlowChanged,
  });

  /** Turning off asks first only when a digest is holding items; a failed
   *  look-up never blocks the switch, it just skips the question. */
  const onToggleActive = async (next: boolean) => {
    if (!next) {
      const waiting = await waitingDigestItems(flowId).catch(() => null);
      if (waiting && waiting.items > 0) {
        setConfirmDeactivate(waiting);
        return;
      }
    }
    toggleActive.mutate(next);
  };

  /** The gate settled: switch Active as the publish dialog asked, but only if
   *  the version went live — a blocked one is not activated, and says so. */
  const onPublishGateSettled = (status: PublishStatus['status'] | undefined) => {
    onGateSettled();
    const { next, notActivated } = activationOnGateSettled(activateOnGate.current, status);
    activateOnGate.current = null;
    if (next !== null) void onToggleActive(next);
    if (notActivated)
      toast('The promotion gate blocked this version, so the workflow was not activated.', 'error');
  };

  return {
    publish,
    publishWithNote,
    noteOpen,
    setNoteOpen,
    publishNote,
    setPublishNote,
    toggleActive,
    onToggleActive,
    onPublishGateSettled,
    confirmDeactivate,
    setConfirmDeactivate,
  };
}
