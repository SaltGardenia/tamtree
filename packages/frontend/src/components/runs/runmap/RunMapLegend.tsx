/**
 * The legend — what the colours on the map mean, and what the number on an
 * arrow is.
 *
 * **Only the states actually on this map.** A fixed legend of seven entries
 * teaches a reader six things they cannot see; a finished run that went
 * straight through says `Done` and nothing else, which is the honest amount of
 * explaining that run needs.
 *
 * The sentence on the right is the other half, and it is the one thing on the
 * map with no glyph to explain it: the connector labels are the map's own
 * invention (the canvas has never printed one), so a reader has nothing to
 * transfer from the editor.
 *
 * It renders **inside the panel**, along its bottom edge — the design's
 * `.legend`, which is a strip with a `border-top` under the map's dotted field
 * and inside the same box (`.panel > #mapbody + .legend`). It had been the
 * `Section`'s `footnote`, floating under the frame as page small print, which
 * read as a sentence about the section rather than as a key to the picture
 * directly above it. `RunMapFoot` is that strip, and the timing view fills it
 * with its own sentence so the two views end the same way.
 */

import type { ReactNode } from 'react';

import { RunStatusMark } from '../run-status-mark';
import { cn } from '../../../lib/ui/utils';
import { cardStateWord, type RunMapCard } from './run-map';

/** A card's state under the name the status vocabulary knows it by. **No words
 *  and no colours here** — `cardStateWord` owns the words, `run-status.ts` owns
 *  the paint. A second table of either is how a legend comes to read *Didn't
 *  run* under a tile whose own tooltip says *Skipped*. Found in the browser, on
 *  the first run this legend was pointed at. */
const AS_STATUS: Record<RunMapCard['state'], string> = {
  succeeded: 'succeeded',
  failed: 'failed',
  running: 'running',
  waiting: 'awaiting_human',
  skipped: 'skipped',
  queued: 'queued',
  idle: 'idle',
};

/**
 * The strip along the bottom of the map panel — the design's `.legend`.
 *
 * Shared by both views rather than owned by the legend, because the timing view
 * has small print of its own (*"Gaps are time nobody spent working"*) and a
 * panel whose two states end differently — one with a bordered strip, one with
 * a line of page text below the frame — reads as two components.
 */
export function RunMapFoot({ className, children }: { className?: string; children: ReactNode }) {
  return (
    <div
      className={cn(
        'flex flex-wrap items-center gap-x-3.5 gap-y-1.5 border-t border-line bg-surface px-4.5 py-[9px] text-sm text-ink-3',
        className,
      )}
    >
      {children}
    </div>
  );
}

export interface RunMapLegendProps {
  states: readonly RunMapCard['state'][];
  /** What `cardStateWord` needs to tell *Queued* from *Didn't run* — the same
   *  absence read at two different times. */
  runFinished: boolean;
  /** A crew's map. Its only idle tiles are members the lead did not ask,
   *  and its lines carry how often the lead asked, not items. */
  crew?: boolean;
}

export function RunMapLegend({ states, runFinished, crew = false }: RunMapLegendProps) {
  const seen = new Map<string, string>();
  for (const state of states) {
    // Keyed on the **word**, so `idle` and `skipped` on a finished run — which
    // resolve to the same sentence — never both appear.
    const word =
      crew && (state === 'idle' || state === 'queued')
        ? 'Not asked'
        : cardStateWord(state, runFinished);
    if (!seen.has(word)) seen.set(word, AS_STATUS[state]);
  }
  if (seen.size === 0) return null;

  /* A fragment, not a row of its own: the row is `RunMapFoot`'s, and a second
     flex container inside it would take the `ml-auto` sentence below with it
     rather than pushing it to the panel's right edge. */
  return (
    <>
      {[...seen.entries()].map(([word, status]) => (
        <span key={word} className="flex items-center gap-1.5">
          {/* `glyph="text"` — the **tile's** register, not the tree's. This is a
              key to the marks in the picture directly above it, and those are
              `badgeFor`'s `✓`/`!`/`⏸`. Drawing a lucide `Check` here made the
              legend disagree with the thing it was explaining. */}
          <RunStatusMark status={status} size={16} glyph="text" />
          {word}
        </span>
      ))}
      <span className="ml-auto">
        {crew
          ? 'A line to a member says how many times the lead asked it.'
          : 'The number on an arrow is how many items moved to the next step.'}
      </span>
    </>
  );
}
