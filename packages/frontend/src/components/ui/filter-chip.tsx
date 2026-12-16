/**
 * FilterChip / FilterChipGroup — the pill filters a listing toolbar uses.
 * Two shapes on one pill class:
 *
 * - A plain toggle chip (`FilterChip` with no `options`) — one member of an
 *   exclusive row, e.g. "Any risk" / "Read-only" / "Needs approval".
 * - A dropdown chip (`FilterChip` with `options`) — e.g. "Model ▾" — opens
 *   the existing `Menu` to pick one value. No new popover implementation.
 *
 * `FilterChipGroup` renders a row of plain toggle chips sharing one selected
 * value — the common case (`ToolsPage`'s risk filter is the first consumer).
 */

import { ArrowDown, ArrowUp, ChevronDown } from 'lucide-react';

import type { SortDirection, SortState } from '../../lib/ui/compare';
import { cn } from '../../lib/ui/utils';
import { Menu, MenuContent, MenuItem, MenuTrigger } from './menu';

/* `rounded-sm`, the search `Input`'s radius, not `rounded-full`:
   the toolbar reads as one family of controls, and pills read as consumer.
   (`rounded` is 14px in this theme, which on a 28px chip is still a pill.) */
const CHIP_BASE =
  'inline-flex shrink-0 items-center whitespace-nowrap rounded-sm border transition-[background-color,border-color,color]';

/** Page scale, and the run drawer's — see `Table`'s density note. */
const CHIP_SIZE = {
  default: 'h-7 gap-1.5 px-2.5 text-sm font-[520]',
  dense: 'h-[22px] gap-1 px-2 text-xs font-semibold',
} as const;

function chipTone(active: boolean) {
  return active
    ? 'border-brand bg-brand-soft text-brand-ink'
    // --line-2, not --line: a chip is a control you press, which 1.4.11 holds
    // to 3:1 against the surface behind it.
    : 'border-line-2 bg-surface text-ink-2 hover:border-line-strong hover:text-ink';
}

export interface FilterChipOption {
  value: string;
  label: string;
}

export interface FilterChipProps {
  label: string;
  /** Plain toggle chip: whether it's the active member of its group. */
  active?: boolean;
  /** Plain toggle chip: how many records picking it would show (a facet
   *  count). Rendered after the label at a lower weight, so "Video 12" reads
   *  as a name and a figure rather than one word. */
  count?: number;
  onClick?: () => void;
  /** Dropdown chip: choices shown in a `Menu`. */
  options?: FilterChipOption[];
  /** Dropdown chip: the currently selected option's value, if any. */
  selected?: string;
  /**
   * The value that counts as *not filtered*.
   *
   * A dropdown chip lit brand means "you changed this". That reading breaks on
   * a control with no neutral position: Sort always has a value, so the Sort
   * chip was permanently `bg-brand-soft` — the loudest element in the toolbar,
   * sitting next to genuinely inactive filters, styled as though it were the
   * one thing you had touched. Naming the resting value fixes the reading
   * without inventing a "no sort" option nobody wants.
   */
  defaultValue?: string;
  onSelect?: (value: string) => void;
  /** The run drawer's scale — match the `FilterBar` this sits in. */
  dense?: boolean;
  className?: string;
}

export function FilterChip({
  label,
  active = false,
  count,
  onClick,
  options,
  selected,
  defaultValue,
  onSelect,
  dense,
  className,
}: FilterChipProps) {
  const size = dense ? CHIP_SIZE.dense : CHIP_SIZE.default;
  if (options) {
    const isActive = selected !== undefined && selected !== defaultValue;
    return (
      <Menu>
        <MenuTrigger asChild>
          <button type="button" className={cn(CHIP_BASE, size, chipTone(isActive), className)}>
            {label}
            <ChevronDown size={dense ? 12 : 13} strokeWidth={2.5} aria-hidden />
          </button>
        </MenuTrigger>
        <MenuContent align="start">
          {options.map((option) => (
            <MenuItem key={option.value} onSelect={() => onSelect?.(option.value)}>
              {option.label}
            </MenuItem>
          ))}
        </MenuContent>
      </Menu>
    );
  }
  return (
    <button
      type="button"
      aria-pressed={active}
      onClick={onClick}
      className={cn(CHIP_BASE, size, chipTone(active), className)}
    >
      {label}
      {/* The space is for the accessible name ("Video 27"); flex drops it visually. */}
      {count !== undefined && ' '}
      {count !== undefined && (
        <span className={cn('tabular-nums', active ? 'text-brand-ink' : 'text-ink-3')}>{count}</span>
      )}
    </button>
  );
}

export interface FilterChipGroupProps<T extends string> {
  'aria-label': string;
  items: { value: T; label: string; count?: number }[];
  value: T;
  onChange: (value: T) => void;
  className?: string;
}

export function FilterChipGroup<T extends string>({
  'aria-label': ariaLabel,
  items,
  value,
  onChange,
  className,
}: FilterChipGroupProps<T>) {
  return (
    <div aria-label={ariaLabel} className={cn('flex flex-wrap items-center gap-1.5', className)}>
      {items.map((item) => (
        <FilterChip
          key={item.value}
          label={item.label}
          count={item.count}
          active={value === item.value}
          onClick={() => onChange(item.value)}
        />
      ))}
    </div>
  );
}

export interface SortChipProps<K extends string> {
  /** Every key, in menu order, with the direction picking it starts in. */
  options: { value: K; label: string; natural: SortDirection }[];
  sort: SortState<K>;
  /** The page default: the chip rests unlit there, like an unused filter. */
  isDefault: boolean;
  onChange: (sort: SortState<K>) => void;
  dense?: boolean;
  className?: string;
}

/**
 * The Sort control for both views: a key menu plus a direction toggle beside
 * it. In the table view the column headers drive the same state, so the chip
 * always names the order the rows are in, including one picked by a header.
 */
export function SortChip<K extends string>({
  options,
  sort,
  isDefault,
  onChange,
  dense,
  className,
}: SortChipProps<K>) {
  const current = options.find((option) => option.value === sort.key);
  const ascending = sort.direction === 'asc';
  const Arrow = ascending ? ArrowUp : ArrowDown;
  return (
    <span className={cn('inline-flex items-center gap-1', className)}>
      <FilterChip
        dense={dense}
        label={`Sort: ${current?.label ?? sort.key}`}
        options={options.map(({ value, label }) => ({ value, label }))}
        selected={sort.key}
        // Lit only off the default, without a fake "no sort" option.
        defaultValue={isDefault ? sort.key : undefined}
        onSelect={(value) => {
          const picked = options.find((option) => option.value === value);
          if (!picked || picked.value === sort.key) return;
          onChange({ key: picked.value, direction: picked.natural });
        }}
      />
      <button
        type="button"
        aria-label={ascending ? 'Sorted ascending, switch to descending' : 'Sorted descending, switch to ascending'}
        title={ascending ? 'Ascending' : 'Descending'}
        onClick={() => onChange({ key: sort.key, direction: ascending ? 'desc' : 'asc' })}
        className={cn(CHIP_BASE, dense ? CHIP_SIZE.dense : CHIP_SIZE.default, chipTone(!isDefault), 'px-1.5')}
      >
        <Arrow size={dense ? 12 : 14} strokeWidth={2.5} aria-hidden />
      </button>
    </span>
  );
}
