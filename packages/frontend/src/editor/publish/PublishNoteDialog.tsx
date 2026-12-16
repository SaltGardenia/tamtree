/**
 * PublishNoteDialog — the last step before a publish, and the one place
 * a publish asks whether the workflow should be on.
 *
 * People published, saw nothing happen, and never learned the workflow was
 * off: the Active switch sat somewhere else and nothing pointed at it. So the
 * dialog that already asks "What changed?" asks this too, once, with the
 * triggers it is about named under it:
 *
 * - **Ticked by default on the first publish** — a workflow published for the
 *   first time is almost always meant to run.
 * - **Afterwards it starts as the flow's current Active state**, so leaving it
 *   alone changes nothing. Changing it switches the workflow after publishing.
 * - **Absent when the version has nothing that fires by itself** (manual or
 *   sub-workflow triggers only): Active has nothing to switch on there.
 *
 * The page does the switching (`activateAfterPublish`): two existing calls one
 * after the other, with no backend flag.
 */

import { useEffect, useState } from 'react';

import { Button, Checkbox, Modal, Textarea } from '../../components/ui';
import type { PublishStatus } from '../../lib/api/flows';
import { joinAnd } from '../live-triggers';

export interface PublishNoteDialogProps {
  isOpen: boolean;
  onClose: () => void;
  note: string;
  onNoteChange: (note: string) => void;
  /** 0 before the first publish. */
  publishedVersion: number;
  isActive: boolean;
  /** Changed steps + connections since the live version; `null` while unknown. */
  changeCount: number | null;
  /** Self-firing triggers in the version being published — the draft's
   *  (`liveTriggerNames`), since it is what will be live. */
  triggerNames: readonly string[];
  /** `activate` is the box's answer, or `null` when it was not shown. */
  onPublish: (activate: boolean | null) => void;
}

/** "Publish 5 changes as v13", "Publish as v1" when there is no count. */
export function publishDialogTitle(nextVersion: number, changeCount: number | null): string {
  if (changeCount === null || changeCount <= 0) return `Publish as v${nextVersion}`;
  return `Publish ${changeCount} ${changeCount === 1 ? 'change' : 'changes'} as v${nextVersion}`;
}

/**
 * What to do with Active once the publish has landed: `true` to activate,
 * `false` to deactivate, `null` to leave it. Only a change from the current
 * state is a call; an unchanged box is no call at all.
 */
export function activateAfterPublish(answer: boolean | null, isActive: boolean): boolean | null {
  if (answer === null || answer === isActive) return null;
  return answer;
}

/**
 * A gated publish holds the answer until the gate settles: the version is
 * not live yet, and switching Active on before then would arm the *old*
 * version's triggers. `published` applies it; anything else drops it, and a
 * dropped activation is `notActivated` so the page can say so.
 */
export function activationOnGateSettled(
  held: boolean | null,
  status: PublishStatus['status'] | undefined,
): { next: boolean | null; notActivated: boolean } {
  if (held === null) return { next: null, notActivated: false };
  if (status === 'published') return { next: held, notActivated: false };
  return { next: null, notActivated: held };
}

export function PublishNoteDialog({
  isOpen,
  onClose,
  note,
  onNoteChange,
  publishedVersion,
  isActive,
  changeCount,
  triggerNames,
  onPublish,
}: PublishNoteDialogProps) {
  const nextVersion = publishedVersion + 1;
  const offerActivate = triggerNames.length > 0;
  const initial = publishedVersion === 0 ? true : isActive;
  const [activate, setActivate] = useState(initial);
  /* Each opening starts from the flow as it is now, not from the last answer:
     the dialog stays mounted, and the flow may have been switched since. */
  useEffect(() => {
    if (isOpen) setActivate(initial);
  }, [isOpen, initial]);

  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title={publishDialogTitle(nextVersion, publishedVersion === 0 ? null : changeCount)}
      description="What changed? Optional. Kept on the new version, so its history says why it exists."
      maxWidth={460}
      footer={
        <>
          <Button variant="ghost" size="sm" onClick={onClose}>
            Cancel
          </Button>
          <Button
            size="sm"
            data-testid="publish-confirm"
            onClick={() => onPublish(offerActivate ? activate : null)}
          >
            Publish v{nextVersion}
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <Textarea
          aria-label="What changed"
          rows={3}
          maxLength={2000}
          value={note}
          onChange={(event) => onNoteChange(event.target.value)}
          placeholder="e.g. Retries the payment step twice before giving up"
        />
        {offerActivate && (
          <Checkbox
            label="Activate after publishing"
            description={
              activate
                ? `${joinAnd(triggerNames)} will run v${nextVersion}.`
                : `${joinAnd(triggerNames)} won’t fire until you activate.`
            }
            checked={activate}
            onChange={(event) => setActivate(event.target.checked)}
          />
        )}
      </div>
    </Modal>
  );
}
