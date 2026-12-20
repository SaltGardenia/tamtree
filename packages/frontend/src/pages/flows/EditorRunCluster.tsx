import { Button } from '../../components/ui';
import { RunChip, type RunChipProps } from '../../editor/run/RunChip';

/** What the editor toolbar hands its run cluster. */
export interface EditorRunClusterProps {
  /** The canvas mode shows a run chip, and there is a run (or a failed start) to show. */
  chipVisible: boolean;
  chip: Pick<
    RunChipProps,
    'progress' | 'sending' | 'run' | 'isLatest' | 'onClear' | 'onSaveAsCase' | 'onRerun' | 'triggerError'
  >;
  /** A run this editor can stop is in flight. */
  stopVisible: boolean;
  stopping: boolean;
  /** Asks first; never stops on the click. */
  onStop: () => void;
}

/** The toolbar's run cluster: the run chip and the Stop button. */
export function EditorRunCluster({ chipVisible, chip, stopVisible, stopping, onStop }: EditorRunClusterProps) {
  return (
    <>
      {chipVisible && <RunChip {...chip} />}
      {stopVisible && (
        <Button
          variant="ghost"
          size="sm"
          disabled={stopping}
          /* Confirmed, not fired on the click. A bare ghost button is
             defensible for a run you started ten seconds ago and is not for
             one a schedule or a teammate started — and this control now
             reaches both. The copy is the run detail page's, which already
             spells out the Temporal semantics. */
          onClick={onStop}
        >
          {stopping ? 'Stopping…' : 'Stop'}
        </Button>
      )}
    </>
  );
}
