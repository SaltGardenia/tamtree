import { Button, Modal } from '../../components/ui';

/** What the editor page hands its confirm dialogs. Each is open while its
 *  value is set; `onCancel` closes it, `onConfirm` closes it and goes ahead. */
export interface EditorConfirmDialogsProps {
  /** Saving a hand-edit to a code-managed flow. */
  overrideSave: { open: boolean; onCancel: () => void; onConfirm: () => void };
  /** Turning off a flow whose digests hold items. */
  deactivate: {
    waiting: { items: number; digests: string[] } | null;
    onCancel: () => void;
    onConfirm: () => void;
  };
  /** Publishing steps that were only ever dry-run in this session. */
  dryRun: { open: boolean; steps: readonly string[]; onCancel: () => void; onConfirm: () => void };
  /** Publishing while mandatory policies depend on an unusable AI reviewer. */
  noReviewer: { open: boolean; profileName: string | null; onCancel: () => void; onConfirm: () => void };
}

function ConfirmFooter({ label, onCancel, onConfirm }: { label: string; onCancel: () => void; onConfirm: () => void }) {
  return (
    <>
      <Button variant="ghost" size="sm" onClick={onCancel}>
        Cancel
      </Button>
      <Button size="sm" onClick={onConfirm}>
        {label}
      </Button>
    </>
  );
}

/** The editor's "are you sure" questions before a save, a publish or turning
 *  a workflow off. */
export function EditorConfirmDialogs({ overrideSave, deactivate, dryRun, noReviewer }: EditorConfirmDialogsProps) {
  const { waiting } = deactivate;
  const steps = dryRun.steps;
  return (
    <>
      <Modal
        isOpen={overrideSave.open}
        onClose={overrideSave.onCancel}
        title="Override code-managed workflow?"
        description="This workflow is compiled from a code project — the repository is its source of truth. Saving your hand-edit here will be overwritten the next time someone runs tamtree push."
        maxWidth={460}
        footer={<ConfirmFooter label="Override and save" onCancel={overrideSave.onCancel} onConfirm={overrideSave.onConfirm} />}
      />
      <Modal
        isOpen={waiting !== null}
        onClose={deactivate.onCancel}
        title="Turn off this workflow?"
        description={
          waiting
            ? `${waiting.items} item${waiting.items === 1 ? ' is' : 's are'} waiting in digest ${waiting.digests.join(', ')}. They will be released when you turn this workflow back on.`
            : undefined
        }
        maxWidth={460}
        footer={<ConfirmFooter label="Turn off" onCancel={deactivate.onCancel} onConfirm={deactivate.onConfirm} />}
      />
      <Modal
        isOpen={dryRun.open}
        onClose={dryRun.onCancel}
        title="Publish steps that were only ever dry-run?"
        description={`${steps.join(', ')} ${steps.length === 1 ? 'sends' : 'send'}, charges or writes, and in this session ${steps.length === 1 ? 'it was' : 'they were'} only ever tested as a dry run. Once published, ${steps.length === 1 ? 'it runs' : 'they run'} for real.`}
        maxWidth={460}
        footer={<ConfirmFooter label="Publish anyway" onCancel={dryRun.onCancel} onConfirm={dryRun.onConfirm} />}
      />
      <Modal
        isOpen={noReviewer.open}
        onClose={noReviewer.onCancel}
        title="Publish without a working AI reviewer?"
        description={`This workspace has mandatory policies, but the AI reviewer${noReviewer.profileName ? ` ("${noReviewer.profileName}")` : ''} can't produce real verdicts right now — those checks will report errors instead of catching anything. Fix this on the Trust page, or publish anyway.`}
        maxWidth={460}
        footer={<ConfirmFooter label="Publish anyway" onCancel={noReviewer.onCancel} onConfirm={noReviewer.onConfirm} />}
      />
    </>
  );
}
