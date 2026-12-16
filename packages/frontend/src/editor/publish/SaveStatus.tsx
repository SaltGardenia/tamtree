/**
 * The toolbar's save slot (phase-4).
 *
 * `AUTOSAVE_ENABLED = true`: the canvas persists itself on a debounce after
 * every edit (`FlowEditorPage`'s `onDefinitionChange`), and this label is what
 * tells the author it actually happened — "Saving…" while the debounced PUT is
 * in flight, then "Saved · Ns ago", ageing as `agoLabel` describes.
 *
 * **One slot, not a label beside a button.** The Save button stood next to
 * this label for a while as "an explicit flush", but nothing needed one:
 * Publish persists the draft before it publishes, and a test run sends the
 * draft as it is. Two controls for one fact read as two different saves. So
 * the slot is the receipt, and grows a button only when a press is the only
 * way the work gets saved (`needsPress`): a code-managed flow, which never
 * autosaves (its override is a confirmed, deliberate act), and child
 * workflows edited in this canvas, which autosave does not write. A
 * failed save offers Retry. `⌘S` saves from anywhere, for the habit.
 *
 * The label is deliberately *not* hidden in focus mode: "Saving…" /
 * "Saved" is the trust autosave trades on, and chrome you have to summon
 * cannot carry it. The analysis called this out as the main cost of a
 * canvas-only default; floating the cluster rather than hiding it is the
 * answer.
 *
 * The label is a pure function of state + two timestamps so the wording is
 * testable without a clock or a mounted component.
 *
 * **The receipt opens Draft history** (`onOpenHistory`). "Saved · 2m ago" is
 * where an author looks after an autosave they did not want, so it is where
 * the way back starts: every saved state is kept server-side, and the receipt
 * is one click from them.
 */

import { CircleCheck, CircleX, CloudCheck, Loader2, RotateCcw, Save } from 'lucide-react';
import { createContext, useContext, useEffect, useState } from 'react';

import { Button, Tooltip } from '../../components/ui';

/** The editor saves on its own now, on a debounce after each edit
 *  (`FlowEditorPage`'s `onDefinitionChange`). Save stays on screen as an
 *  explicit flush — this label is what tells the author the debounce
 *  actually landed. */
export const AUTOSAVE_ENABLED = true;

/** How long the canvas sits quiet before an edit autosaves. Short enough
 *  that a reload seconds after typing rarely loses anything, long enough
 *  that a burst of drags/param edits coalesces into one PUT. */
export const AUTOSAVE_DEBOUNCE_MS = 1200;

export type SaveState = 'idle' | 'saving' | 'saved' | 'error';

/** How often the "· 2s ago" tail is recomputed while a page sits open. Ten
 *  seconds: fine enough that the tail is never visibly wrong, coarse enough
 *  that an idle editor is not re-rendering every second forever. */
const TICK_MS = 10_000;

/**
 * How long ago, in the editor's voice. Seconds up to a minute, then minutes,
 * then the clock stops being interesting — an author who has been away an hour
 * wants "saved", not an age.
 */
export function agoLabel(savedAt: number, now: number): string {
  const seconds = Math.max(0, Math.round((now - savedAt) / 1000));
  if (seconds < 5) return 'just now';
  if (seconds < 60) return `${seconds}s ago`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  return 'a while ago';
}

/** The whole slot's copy, or `null` when the slot should render nothing. */
export function saveStatusLabel(
  state: SaveState,
  savedAt: number | null,
  now: number,
  autosave = AUTOSAVE_ENABLED,
  /** How many *child* workflows are also waiting to be saved. Zero on any
   *  canvas where no sub-workflow frame has been edited, which is the ordinary
   *  case and the reason this reads as an addition rather than a rewrite. */
  pendingChildren = 0,
): string | null {
  if (state === 'saving') return 'Saving…';
  if (state === 'error') return 'Not saved';
  /* Said before the press, not after: the whole point is that Save is about to
     write somewhere the author cannot see. Once nothing is dirty this vanishes,
     so it never becomes chrome. */
  if (pendingChildren > 0) {
    return pendingChildren === 1
      ? '1 sub-workflow to save'
      : `${pendingChildren} sub-workflows to save`;
  }
  // Pre-autosave the author pressed Save themselves and watched it happen;
  // a persistent "Saved" beside the button they just clicked is noise. Once
  // autosave is doing it unprompted, the same words are the only receipt.
  if (state === 'saved' && savedAt !== null) {
    if (!autosave) return null;
    return `Saved · ${agoLabel(savedAt, now)}`;
  }
  return autosave ? 'Saved' : null;
}

export interface SaveStatusProps {
  state: SaveState;
  /** Save now — the Save or Retry button, when the slot shows one. */
  onSave?: () => void;
  /** Only a press saves this work: a code-managed flow, or unsaved children. */
  needsPress?: boolean;
  /** When the last successful save landed (`Date.now()`), or null if none has. */
  savedAt: number | null;
  autosave?: boolean;
  /** Child workflows edited in this canvas and not yet saved. */
  pendingChildren?: number;
  /** Draft history: clicking the receipt opens it. */
  onOpenHistory?: () => void;
}

export function SaveStatus({
  state,
  onSave,
  needsPress = false,
  savedAt,
  autosave = AUTOSAVE_ENABLED,
  pendingChildren = 0,
  onOpenHistory,
}: SaveStatusProps) {
  const [now, setNow] = useState(() => Date.now());
  // Only the "Saved · N ago" wording ages, so only that case pays for a timer.
  const ticking = autosave && state === 'saved' && savedAt !== null;
  useEffect(() => {
    if (!ticking) return;
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), TICK_MS);
    return () => clearInterval(timer);
  }, [ticking, savedAt]);

  /* A code-managed flow has no autosave for "Saved" to vouch for: its slot is
     the button alone, unless a press is in flight or failed. */
  const label =
    needsPress && pendingChildren === 0 && (state === 'idle' || state === 'saved')
      ? null
      : saveStatusLabel(state, savedAt, now, autosave, pendingChildren);
  const button =
    !onSave || state === 'saving' ? null : state === 'error' ? (
      <Button variant="ghost" size="sm" onClick={onSave} icon={<RotateCcw className="h-4 w-4" aria-hidden />}>
        Retry
      </Button>
    ) : needsPress ? (
      <Button variant="ghost" size="sm" onClick={onSave} icon={<Save className="h-4 w-4" aria-hidden />}>
        Save
      </Button>
    ) : null;
  if (!label && !button) return null;
  return (
    <>
      {label && (
        <StatusLabel
          state={state}
          label={label}
          /* The routine receipts — "Saving…", "Saved · 12s ago" — are an
             icon and their first word; the age is in the tooltip. They were
             once the bare icon (the toolbar diet), and a cloud alone was read
             as decoration, not as "your work is safe".
             What asks for attention (a failure, sub-workflows still to save)
             stays in full words. */
          compact={pendingChildren === 0 && state !== 'error'}
          onClick={state === 'error' ? undefined : onOpenHistory}
        />
      )}
      {button}
    </>
  );
}

function StatusLabel({
  state,
  label,
  compact,
  onClick,
}: {
  state: SaveState;
  label: string;
  compact: boolean;
  onClick?: () => void;
}) {
  /* "Saved · 12s ago" shows as "Saved": the word is the receipt, the age is
     detail. The tail stays for a screen reader, so the text is the label. */
  const [word, ...rest] = label.split(' · ');
  const tail = rest.length > 0 ? ` · ${rest.join(' · ')}` : '';
  const content = compact ? (
    <>
      {state === 'saving' ? (
        <Loader2 className="size-4 animate-spin" aria-hidden />
      ) : (
        <CloudCheck className="size-4 text-good-ink" aria-hidden />
      )}
      <span className="whitespace-nowrap">{word}</span>
      {tail && <span className="sr-only">{tail}</span>}
    </>
  ) : (
    label
  );
  if (onClick) {
    return (
      <Tooltip content={compact ? `${label} — open draft history` : 'Draft history — every saved draft, ready to restore'}>
        <button
          type="button"
          data-testid="save-status"
          data-state={state}
          aria-live="polite"
          onClick={onClick}
          className={
            compact
              ? 'touch-target inline-flex h-7 shrink-0 items-center gap-1 rounded-btn px-1.5 text-sm text-ink-3 hover:bg-hover hover:text-ink'
              : 'shrink-0 rounded-sm text-sm text-ink-3 hover:text-ink hover:underline'
          }
        >
          {content}
        </button>
      </Tooltip>
    );
  }
  const status = (
    <span
      data-testid="save-status"
      data-state={state}
      /* `aria-live="polite"`: an autosave the author never asked for has to
         announce itself, and a failure has to be the thing that interrupts. */
      aria-live="polite"
      className={
        state === 'error'
          ? 'shrink-0 text-sm font-medium text-danger-ink'
          : compact
            ? 'inline-flex h-7 shrink-0 items-center gap-1 text-sm text-ink-3'
            : 'shrink-0 text-sm text-ink-3'
      }
    >
      {content}
    </span>
  );
  return compact ? <Tooltip content={label}>{status}</Tooltip> : status;
}

/** Workbench redesign: the draft's save state, for the step drawer's
 *  footer. Provided by the editor page around the canvas, so the drawer
 *  reads the same state the toolbar's `SaveStatus` does without threading it
 *  through every layer between them. Absent (null), the footer says nothing. */
export interface DraftSaveState {
  state: SaveState;
  /** Edited since the last save, with autosave about to run. */
  dirty: boolean;
  onRetry?: () => void;
  /** A code-managed flow (or unsaved children) saves only on a press; the
   *  toolbar owns that, and the footer stays out of it. */
  needsPress: boolean;
}

export const DraftSaveContext = createContext<DraftSaveState | null>(null);

/** "✓ Changes saved" / "Saving…" / "Couldn't save · Retry", in the
 *  footer of the step you are editing — the receipt for the edit you just
 *  made, where you made it. */
export function DraftSaveLine() {
  const save = useContext(DraftSaveContext);
  if (!save || save.needsPress) return null;
  if (save.state === 'error') {
    return (
      <span className="inline-flex shrink-0 items-center gap-1 text-sm text-danger-ink" role="status" data-testid="draft-save">
        <CircleX className="size-4" aria-hidden />
        Couldn’t save
        {save.onRetry && (
          <button type="button" onClick={save.onRetry} className="font-semibold underline">
            Retry
          </button>
        )}
      </span>
    );
  }
  if (save.state === 'saving' || save.dirty) {
    return (
      <span className="inline-flex shrink-0 items-center gap-1 text-sm text-ink-3" role="status" data-testid="draft-save">
        <Loader2 className="size-4 animate-spin" aria-hidden />
        Saving…
      </span>
    );
  }
  return (
    <span className="inline-flex shrink-0 items-center gap-1 text-sm text-ink-3" role="status" data-testid="draft-save">
      <CircleCheck className="size-4 text-good-ink" aria-hidden />
      Changes saved
    </span>
  );
}
