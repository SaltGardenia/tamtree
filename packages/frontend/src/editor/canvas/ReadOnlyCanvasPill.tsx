/**
 * The read-only canvas, said on the canvas.
 *
 * A viewed run or a published version takes the edit cluster away (Add step,
 * Undo, Redo), and this pill sits where the cluster was: the place an author
 * reaches for an edit is the place that says why there is none.
 *
 * At rest it is one word and a lock. When an edit is refused (a keystroke into
 * a step panel field, a control the read-only guard holds, Delete or ⌘Z on the
 * canvas, or dragging a step), it swells once and opens to the reason and the
 * way forward. A refused edit used to do nothing at all, and nothing is the
 * worst answer a mode can give: the person tries again, harder.
 *
 * Refusals reach it as `READ_ONLY_REFUSED` window events (`announceReadOnlyRefusal`,
 * steppanel/read-only.tsx) plus its own canvas listeners. It is mounted only
 * on a read-only view, so the same guard during a Composer turn stays quiet.
 */
import { Lock, Pencil } from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';

import { cn } from '../../lib/ui/utils';
import { isEditableTarget } from './keyboard';
import { READ_ONLY_REFUSED } from '../steppanel/read-only';

export interface ReadOnlyPillContent {
  /** Why edits are off, shown once one is refused. */
  reason: string;
  /** The way to an editable canvas, when there is one. */
  action?: { label: string; onSelect: () => void };
}

/** Keys that edit the canvas when nothing editable has focus. */
function isCanvasEditKey(event: KeyboardEvent): boolean {
  if (event.key === 'Backspace' || event.key === 'Delete' || event.key === '/') return true;
  const mod = event.metaKey || event.ctrlKey;
  return mod && ['z', 'y', 'v', 'x'].includes(event.key.toLowerCase());
}

/** A drag starting on a step, past this many px, is an attempt to move it. */
const DRAG_PX = 8;
/** One refused click fires pointerdown, mousedown and click; count it once. */
const SETTLE_MS = 400;

export function ReadOnlyCanvasPill({ content, className }: { content: ReadOnlyPillContent; className?: string }) {
  const [open, setOpen] = useState(false);
  const [nudge, setNudge] = useState(0);
  const last = useRef(0);

  const refused = useCallback(() => {
    const now = Date.now();
    if (now - last.current < SETTLE_MS) return;
    last.current = now;
    setOpen(true);
    setNudge((n) => n + 1);
  }, []);

  useEffect(() => {
    const onRefused = () => refused();
    const onKey = (event: KeyboardEvent) => {
      if (event.defaultPrevented || isEditableTarget(event.target)) return;
      if (isCanvasEditKey(event)) refused();
    };
    let down: { x: number; y: number } | null = null;
    const onDown = (event: PointerEvent) => {
      down =
        event.target instanceof Element && event.target.closest('.react-flow__node')
          ? { x: event.clientX, y: event.clientY }
          : null;
    };
    const onMove = (event: PointerEvent) => {
      if (!down || !event.buttons) return;
      if (Math.hypot(event.clientX - down.x, event.clientY - down.y) > DRAG_PX) {
        down = null;
        refused();
      }
    };
    const onUp = () => {
      down = null;
    };
    window.addEventListener(READ_ONLY_REFUSED, onRefused);
    window.addEventListener('keydown', onKey);
    window.addEventListener('pointerdown', onDown, true);
    window.addEventListener('pointermove', onMove, true);
    window.addEventListener('pointerup', onUp, true);
    return () => {
      window.removeEventListener(READ_ONLY_REFUSED, onRefused);
      window.removeEventListener('keydown', onKey);
      window.removeEventListener('pointerdown', onDown, true);
      window.removeEventListener('pointermove', onMove, true);
      window.removeEventListener('pointerup', onUp, true);
    };
  }, [refused]);

  return (
    <div
      /* Re-keyed per refusal so the swell replays on every one. */
      key={nudge}
      role="status"
      aria-live="polite"
      data-testid="read-only-pill"
      data-open={open || undefined}
      className={cn(
        'absolute z-10 flex max-w-[calc(100%-1.5rem)] items-center gap-2 rounded-full bg-mode-run py-1 text-sm font-semibold text-mode-run-on shadow-pop',
        open ? 'pl-3 pr-1' : 'px-3',
        nudge > 0 && 'tamtree-read-only-nudge',
        className,
      )}
    >
      <Lock size={14} aria-hidden className="shrink-0" />
      <span className="shrink-0">Read-only</span>
      {open && (
        <>
          <span className="min-w-0 truncate font-medium opacity-90">· {content.reason}</span>
          {content.action && (
            <button
              type="button"
              onClick={content.action.onSelect}
              className="touch-target inline-flex h-7 shrink-0 items-center gap-1 rounded-full bg-white px-2.5 text-xs font-[650] text-mode-run-accent hover:bg-white/90"
            >
              <Pencil size={12} aria-hidden />
              {content.action.label}
            </button>
          )}
          <button
            type="button"
            aria-label="Close"
            onClick={() => setOpen(false)}
            className="touch-target inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-mode-run-on/85 hover:bg-white/15"
          >
            ×
          </button>
        </>
      )}
    </div>
  );
}
