/**
 * ViewToggle — a segmented Cards/Table (or similar) switch, for a listing
 * toolbar's `trailing` slot or a `PageActions` cluster.
 * `role="radiogroup"` + `aria-checked`, not a plain button row — it's a choice
 * of one, not a set of independent actions.
 *
 * `withLabels` writes the label beside the icon instead of hiding it in an
 * `aria-label`. Use it wherever the toggle sits beside other *labelled* controls
 * — a "Filters" button, a "Sort: …" chip — because two bare glyphs in a bordered
 * box read as two more icon buttons, and nothing says they are one exclusive
 * choice. It is sized to that company: 28px, the height of a `size="sm"` button
 * and of a `FilterChip`. Toolbars that already read as a row of icon buttons
 * keep the icon-only default.
 */

import { LayoutGrid, Table2, type LucideIcon } from 'lucide-react';

import { cn } from '../../lib/ui/utils';

export interface ViewToggleOption<T extends string> {
  value: T;
  label: string;
  icon: LucideIcon;
}

export interface ViewToggleProps<T extends string> {
  value: T;
  onChange: (value: T) => void;
  options: ViewToggleOption<T>[];
  /** Show each option's label next to its icon. Off by default: the toolbar
   *  call sites are icon-only and stay that way. */
  withLabels?: boolean;
  'aria-label'?: string;
  className?: string;
}

export function ViewToggle<T extends string>({
  value,
  onChange,
  options,
  withLabels = false,
  'aria-label': ariaLabel = 'View',
  className,
}: ViewToggleProps<T>) {
  return (
    <div
      role="radiogroup"
      aria-label={ariaLabel}
      className={cn(
        'inline-flex overflow-hidden border',
        // In a cluster of buttons the group takes the button radius and the
        // 3:1 control border, so it reads as one of them. The icon-only
        // toolbar variant is unchanged.
        withLabels ? 'rounded-btn border-line-2' : 'rounded-md border-line',
        className,
      )}
    >
      {options.map((option) => {
        const Icon = option.icon;
        const active = option.value === value;
        return (
          <button
            key={option.value}
            type="button"
            role="radio"
            aria-checked={active}
            // With the label written out, the text *is* the accessible name;
            // an aria-label repeating it would only be a second place to
            // forget to translate.
            aria-label={withLabels ? undefined : option.label}
            onClick={() => onChange(option.value)}
            className={cn(
              'inline-flex items-center justify-center gap-1.5 transition-colors',
              // 28px to match the sm buttons and chips it shares the toolbar
              // with; 30px square for the icon-only variant.
              withLabels ? 'h-7 px-2.5 text-sm font-[520]' : 'h-[30px] w-[34px]',
              // A selected segment, not an accent: neutral fill and full
              // ink. `aria-checked` carries the state for assistive tech.
              active ? 'bg-surface-2 text-ink' : 'text-ink-3 hover:text-ink-2',
            )}
          >
            <Icon size={15} strokeWidth={2} aria-hidden />
            {withLabels && option.label}
          </button>
        );
      })}
    </div>
  );
}

/** The cards/table pair every record listing toggles between. Five listing
 *  pages each declared this identically; the toggle is the same choice on all
 *  of them, so the options are too. */
export const CARD_TABLE_VIEW_OPTIONS: ViewToggleOption<'cards' | 'table'>[] = [
  { value: 'cards', label: 'Cards', icon: LayoutGrid },
  { value: 'table', label: 'Table', icon: Table2 },
];
