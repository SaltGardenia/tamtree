import { ConfirmDialog } from '../../components/ui';

/** A version waiting on its confirm before it replaces the draft — the live
 *  one (Discard draft), the one a run used (Start from vN), or the one viewed. */
export interface RestoreAsk {
  version: number;
  kind: 'discard' | 'run' | 'view';
}

/** What the editor page hands its restore confirm. */
export interface RestoreVersionConfirmProps {
  ask: RestoreAsk | null;
  /** The flow has child workflows, which keep their own drafts. */
  hasChildren: boolean;
  isConfirming: boolean;
  failed: boolean;
  onClose: () => void;
  onConfirm: (ask: RestoreAsk) => void;
}

/** One confirm for both ways a version replaces the draft from outside the
 *  history dialog. Nothing is published either way. */
export function RestoreVersionConfirm({
  ask,
  hasChildren,
  isConfirming,
  failed,
  onClose,
  onConfirm,
}: RestoreVersionConfirmProps) {
  return (
    <ConfirmDialog
      isOpen={ask !== null}
      onClose={onClose}
      onConfirm={() => ask && onConfirm(ask)}
      title={
        ask?.kind === 'discard'
          ? 'Discard the draft’s changes?'
          : ask?.kind === 'view'
            ? `Restore v${ask.version} to the draft?`
            : `Start from v${ask?.version ?? ''} instead?`
      }
      description={
        <>
          The draft is replaced with v{ask?.version}
          {ask?.kind === 'discard' ? ', the live version' : ask?.kind === 'view' ? '' : ', the version this run used'}
          .
          Nothing is published. Your current draft is kept in Draft history
          {hasChildren ? '; child workflows keep their own drafts' : ''}.
        </>
      }
      confirmLabel={
        ask?.kind === 'discard'
          ? 'Discard changes'
          : ask?.kind === 'view'
            ? 'Restore to draft'
            : `Start from v${ask?.version ?? ''}`
      }
      isConfirming={isConfirming}
      error={failed ? 'Couldn’t restore that version into the draft — try again.' : null}
    />
  );
}
