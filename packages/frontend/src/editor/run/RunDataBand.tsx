/**
 * The row on the step panel while the draft is edited on a past run's data
 * (`?run=<id>&mode=edit`).
 *
 * The canvas strip already says "Editing the draft", but the strip is not
 * where anyone is looking while they fill in a field. Opened from a run, a
 * step's settings read as *that run's* settings — and an author who believes
 * that will hard-code values into the draft to make an execution that already
 * happened "work". So the panel says it too, above the fields: these are the
 * draft's settings, the run stays as it was, and how to try a change on its
 * data instead.
 *
 * Hidden per run for the tab, like `CaseScopeBand`: once read, it should not
 * sit over every step of the same run.
 */

import { TriangleAlert, X } from 'lucide-react';
import { useState } from 'react';

import { noticeBox, noticeInk } from '../../components/ui';
import { cn } from '../../lib/ui/utils';
import { shortRunId } from './use-editor-run';

export interface RunDataBandProps {
  runId: string;
  /** Back to the run as it ran, read-only. */
  onViewAsRan?: () => void;
}

const hiddenKey = (runId: string) => `tamtree.run-data-band.hidden.${runId}`;

function readHidden(runId: string): boolean {
  try {
    return sessionStorage.getItem(hiddenKey(runId)) === '1';
  } catch {
    return false;
  }
}

export function RunDataBand({ runId, onViewAsRan }: RunDataBandProps) {
  const [hidden, setHidden] = useState(() => readHidden(runId));
  if (hidden) return null;
  const hide = () => {
    try {
      sessionStorage.setItem(hiddenKey(runId), '1');
    } catch {
      // storage unavailable: hidden until the panel remounts
    }
    setHidden(true);
  };
  const label = `Run #${shortRunId(runId)}`;
  return (
    <div
      // Warn on the `Notice` scale: nothing is broken, but a wrong belief here
      // costs the author a draft full of values meant for one old run.
      className={cn('flex flex-col gap-1.5 rounded border px-3 py-2 text-sm', noticeBox('warn'))}
      role="note"
      data-testid="run-data-band"
    >
      <p className={cn('flex items-center gap-2 font-semibold', noticeInk('warn'))}>
        <TriangleAlert size={14} aria-hidden className="shrink-0" />
        <span className="min-w-0 flex-1">You’re editing the draft, not {label}</span>
        <button
          type="button"
          onClick={hide}
          aria-label="Hide this"
          title="Hide for this run"
          className="flex size-6 shrink-0 items-center justify-center rounded-btn text-ink-3 hover:bg-surface hover:text-ink"
        >
          <X className="size-3.5" aria-hidden />
        </button>
      </p>
      <p className="text-xs text-ink-2">
        {label} already ran and stays as it was. Changes here are saved to the draft and used by the
        runs that come after it.
      </p>
      <p className="text-xs text-ink-2">
        To try a change on this run’s data, use Test step or Continue from here.
        {onViewAsRan && (
          <>
            {' '}
            <button
              type="button"
              onClick={onViewAsRan}
              className={cn('font-medium underline-offset-2 hover:underline', noticeInk('warn'))}
            >
              View as it ran
            </button>
          </>
        )}
      </p>
    </div>
  );
}
