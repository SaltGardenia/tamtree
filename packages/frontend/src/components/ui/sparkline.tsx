/**
 * Sparkline — a minimal inline trend glyph. Not a mode of
 * `InsightsBarChart` (that's a 560×200 axed, gridlined, stackable chart) —
 * this is a different, much smaller component: no axes, no gridlines, just
 * bars in a fixed-height slot.
 *
 * It sizes itself. It used to be `w-full` with `preserveAspectRatio="none"`,
 * which in a flex row is a decoration that claims the whole line: on a card
 * footer at the grid's narrowest column, the sparkline kept its width and the
 * model chip beside it truncated to `AN claud…`. The model is the single most
 * useful fact on that card and the sparkline is the least, so the wrong one
 * was yielding.
 *
 * The tell was that the listing benchmark had already worked around it by
 * hand — `AgentsPage` wraps every sparkline in a `w-14 shrink-0` div. A
 * primitive that every caller has to wrap is a primitive missing a default.
 * Pass `className="w-full"` where stretching is actually wanted (a rail
 * widget, where it is the only thing on its line).
 */

import { cn } from '../../lib/ui/utils';

const HEIGHT = 14;
const BAR_W = 6;
const GAP = 2;

/** Rounded-top bar path (flat bottom) — same shape as InsightsBarChart's. */
function roundedTopBar(x: number, w: number, h: number): string {
  if (h <= 0) return '';
  const r = Math.min(2, w / 2, h);
  return (
    `M${x} ${HEIGHT}` +
    `v${-(h - r)}` +
    `q0 ${-r} ${r} ${-r}` +
    `h${w - 2 * r}` +
    `q${r} 0 ${r} ${r}` +
    `v${h - r}z`
  );
}

export interface SparklineProps {
  values: number[];
  ariaLabel: string;
  formatValue?: (value: number) => string;
  /** Overrides the intrinsic width — `w-full` to stretch. */
  className?: string;
}

export function Sparkline({
  values,
  ariaLabel,
  formatValue = String,
  className,
}: SparklineProps) {
  if (values.length === 0 || values.every((v) => v === 0)) return null;

  const max = Math.max(...values);
  const width = values.length * BAR_W + (values.length - 1) * GAP;
  const lastIndex = values.length - 1;

  return (
    <svg
      viewBox={`0 0 ${width} ${HEIGHT}`}
      className={cn('h-[14px] w-14 shrink-0', className)}
      role="img"
      aria-label={ariaLabel}
      preserveAspectRatio="none"
    >
      {values.map((v, i) => {
        const x = i * (BAR_W + GAP);
        const h = (v / max) * HEIGHT;
        return (
          <path
            key={i}
            d={roundedTopBar(x, BAR_W, h)}
            fill="var(--brand)"
            opacity={i === lastIndex ? 1 : 0.45}
          >
            <title>{formatValue(v)}</title>
          </path>
        );
      })}
    </svg>
  );
}
