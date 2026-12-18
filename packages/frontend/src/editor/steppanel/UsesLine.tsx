/**
 * `Uses` (design spec) — the status bar's answer to "what does this
 * step's code depend on", which today requires reading the code. Computed
 * from the same matches `reference-chips.ts` chips the editor with
 * (`computeUses`), so the two can never disagree about which steps are named.
 *
 * Colour is a grouping cue here, never an identifier — two steps of
 * the same category share a dot, so the name beside it is what disambiguates,
 * never the colour alone.
 */

import type { ChipStepRef } from './reference-chips';
import { tileFor } from '../canvas/tiles';
import { KIND_TILE } from '../canvas/tiles';

export interface UsesLineProps {
  steps: readonly ChipStepRef[];
  /** Selects the step on the canvas — the panel nav already knows how
   *  (`onSelectStep`). Omitted, the names render as plain text rather than
   *  dead buttons. */
  onSelectStep?: (id: string) => void;
  className?: string;
}

export function UsesLine({ steps, onSelectStep, className }: UsesLineProps) {
  if (steps.length === 0) {
    return <span className={className}>no external data yet</span>;
  }
  return (
    <span className={className}>
      Uses{' '}
      {steps.map((step, index) => {
        const tile = step.manifest ? tileFor(step.manifest) : KIND_TILE.action;
        const row = (
          <span className="inline-flex items-center gap-1">
            <span
              className="size-1.5 shrink-0 rounded-full"
              style={{ background: tile.ink }}
              aria-hidden
            />
            {step.name}
          </span>
        );
        return (
          <span key={step.id}>
            {index > 0 && ' '}
            {onSelectStep ? (
              <button
                type="button"
                onClick={() => onSelectStep(step.id)}
                title={`Select ${step.name} on the canvas`}
                className="touch-target rounded-sm px-0.5 hover:bg-hover hover:text-ink-2"
              >
                {row}
              </button>
            ) : (
              row
            )}
          </span>
        );
      })}
    </span>
  );
}
