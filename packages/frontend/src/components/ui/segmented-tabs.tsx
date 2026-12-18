/**
 * SegmentedTabs — a **tray of options with one lifted out of it**.
 *
 * The design draws this control twice under two names and one identical block
 * of CSS (`tamtreerundetail.html`, `.viewtabs` and `.tabs`):
 *
 * ```css
 * .tabs{display:flex;gap:2px;padding:2px;border-radius:var(--r-btn);background:var(--surface-2)}
 * .tab{padding:4px 11px;border-radius:var(--r-sm);font-size:13px;font-weight:600;color:var(--ink-3)}
 * .tab[aria-selected=true]{background:var(--surface);color:var(--ink);box-shadow:0 1px 2px rgba(15,23,42,.06)}
 * ```
 *
 * The tinted tray is the whole point, and it is what shipped without: a row of
 * bare buttons with the chosen one boxed reads as *one control that is on*
 * beside *some text*, and nothing says the two are alternatives. The tray says
 * "these belong together and exactly one of them is showing" before a word of
 * it is read.
 *
 * **Not `ViewToggle`.** That one is a bordered icon pair for a listing toolbar
 * (`role="radiogroup"`, brand-tinted when on, an icon per option required).
 * This is a label-only strip inside a panel header. Merging them would mean one
 * component with two mutually exclusive halves.
 *
 * `role="group"` + `aria-pressed` rather than `aria-selected`: `aria-selected`
 * is only meaningful on a `tab`/`option`/`row`, and a real `tablist` promises
 * tab panels and arrow-key navigation that these call sites do not have. The
 * pressed state says the same thing where a button may say it.
 */

import type { ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';

export interface SegmentedTabOption<T extends string> {
  value: T;
  label: ReactNode;
  /** `brand` fills the segment when it is the one showing — for the option
   *  that departs from a default and must be seen from across the panel
   *  (e.g. *Override*). Omit for the usual lifted-white segment. */
  tone?: 'brand';
}

export interface SegmentedTabsProps<T extends string> {
  value: T;
  onChange: (value: T) => void;
  options: readonly SegmentedTabOption<T>[];
  /**
   * `md` is the design's own measure, for a section header with room.
   *
   * `sm` is for the run detail pane, where five tabs and a pin control share a
   * 334px drawer column — the size that cluster already ran at, kept so that
   * adopting the tray does not cost a tab to clipping.
   */
  size?: 'sm' | 'md';
  /** Names the group to assistive tech. Required: a strip of two words with no
   *  name is a puzzle to anyone who cannot see which panel it sits on. */
  'aria-label': string;
  className?: string;
}

export function SegmentedTabs<T extends string>({
  value,
  onChange,
  options,
  size = 'md',
  'aria-label': ariaLabel,
  className,
}: SegmentedTabsProps<T>) {
  return (
    <div
      role="group"
      aria-label={ariaLabel}
      className={cn(
        'inline-flex shrink-0 items-center gap-0.5 rounded-btn bg-surface-2 p-0.5',
        className,
      )}
    >
      {options.map((option) => {
        const active = option.value === value;
        return (
          <button
            key={option.value}
            type="button"
            aria-pressed={active}
            onClick={() => onChange(option.value)}
            className={cn(
              'rounded-sm font-semibold transition-colors',
              size === 'sm' ? 'px-2 py-0.5 text-xs' : 'px-2.5 py-1 text-sm',
              active
                ? option.tone === 'brand'
                  ? 'bg-brand-solid text-ink-inv shadow-[0_1px_2px_rgba(154,52,18,0.25)]'
                  : 'bg-surface text-ink shadow-[0_1px_2px_rgba(15,23,42,0.06)]'
                : 'text-ink-3 hover:text-ink-2',
            )}
          >
            {option.label}
          </button>
        );
      })}
    </div>
  );
}
