import type { LucideIcon } from 'lucide-react';

import { cn } from '../../lib/ui/utils';

/**
 * The rounded icon wash every rule/check/log row now uses (mockup
 * `.ico` — brand-soft background, brand ink, never grey). `tone="off"`
 * mirrors the mockup's `.row.off .ico` for a disabled or errored check.
 *
 *  widened the tone set to the status vocabulary, because row
 * lists want a leading glyph that reflects *state* — a suspended tool, a
 * quarantined skill.
 *
 * **There is deliberately no arbitrary colour prop**. The mock paints
 * eight ad-hoc hues per tool as decoration; in this system status colours are
 * reserved for state, so a red "Issue a refund" beside a red "Suspended" badge
 * would teach the wrong thing. Tone must derive from something true about the
 * item.
 */
export type IconChipTone =
  | 'brand'
  | 'good'
  | 'warn'
  | 'danger'
  | 'neutral'
  | 'running'
  | 'off';

const TONE_CLASSES: Record<IconChipTone, string> = {
  brand: 'bg-brand-soft text-brand-ink',
  good: 'bg-good-soft text-good-ink',
  warn: 'bg-warn-soft text-warn-ink',
  danger: 'bg-danger-soft text-danger-ink',
  neutral: 'bg-neutral-soft text-ink-2',
  running: 'bg-running-soft text-running-ink',
  // Retained as its own name (not an alias of `critical`) because callers say
  // "this check is off", not "this check is critical".
  off: 'bg-danger-soft text-danger-ink',
};

export interface IconChipProps {
  icon: LucideIcon;
  tone?: IconChipTone;
  size?: number;
  className?: string;
}

export function IconChip({ icon: Icon, tone = 'brand', size = 34, className }: IconChipProps) {
  return (
    <span
      aria-hidden
      className={cn(
        'grid shrink-0 place-items-center rounded-md',
        TONE_CLASSES[tone],
        className,
      )}
      style={{ width: size, height: size }}
    >
      <Icon size={Math.round(size * 0.5)} strokeWidth={2} />
    </span>
  );
}
