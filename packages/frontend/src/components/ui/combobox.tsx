/**
 * Combobox — a searchable single-select over Radix Popover.
 *
 * The gap a `Select` cannot fill: choices that are *suggestions* rather than a
 * vocabulary. A KB's metadata keys are read from whatever its chunks happen to
 * carry, so the list is helpful and incomplete by nature — a key exists the
 * moment one document is re-ingested with it, before this endpoint has ever
 * seen it. `allowCustom` is therefore the default: refusing a value because it
 * is not in the list would refuse the filter the user is about to make true.
 *
 * Reused by the agent KB attach, which has the same shape (many options,
 * typed lookup) and the opposite `allowCustom` answer.
 */

import { useState } from 'react';

import { cn } from '../../lib/ui/utils';
import { Popover, PopoverContent, PopoverTrigger } from './popover';

export interface ComboboxOption {
  value: string;
  label?: string;
  /** Shown under the label — a few sample values, a description. */
  hint?: string;
}

export interface ComboboxProps {
  value: string;
  onChange: (value: string) => void;
  options: ComboboxOption[];
  id?: string;
  placeholder?: string;
  /** Keep a typed value that matches no option. Default true — see the module
   *  docstring on why a suggestion list is not a vocabulary. */
  allowCustom?: boolean;
  disabled?: boolean;
  'aria-label'?: string;
}

export function Combobox({
  value,
  onChange,
  options,
  id,
  placeholder = 'Choose…',
  allowCustom = true,
  disabled,
  'aria-label': ariaLabel,
}: ComboboxProps) {
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState('');

  const needle = search.trim().toLowerCase();
  const matches = options.filter(
    (option) =>
      needle === '' ||
      option.value.toLowerCase().includes(needle) ||
      (option.label ?? '').toLowerCase().includes(needle),
  );
  const exact = options.some((option) => option.value === search.trim());
  const custom = allowCustom && search.trim() !== '' && !exact;

  const choose = (next: string) => {
    onChange(next);
    setSearch('');
    setOpen(false);
  };

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (!next) setSearch('');
      }}
    >
      <PopoverTrigger asChild>
        <button
          type="button"
          id={id}
          role="combobox"
          aria-expanded={open}
          aria-label={ariaLabel}
          disabled={disabled}
          className={cn(
            'flex w-full items-center justify-between gap-2 rounded-btn border border-line-2 bg-surface px-[11px] py-[7px] text-left text-sm',
            'transition-[border-color,box-shadow] focus-visible:border-focus focus-visible:shadow-[0_0_0_3px_var(--focus-ring)] focus-visible:outline-none disabled:opacity-50',
            value ? 'text-ink' : 'text-ink-3',
          )}
        >
          <span className="truncate">{value || placeholder}</span>
          <span aria-hidden className="text-ink-3">
            ▾
          </span>
        </button>
      </PopoverTrigger>
      <PopoverContent className="p-1">
        <input
          autoFocus
          aria-label="Search"
          placeholder="Search…"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') {
              event.preventDefault();
              // Enter takes the first match, or the typed value when nothing
              // matched — the two things the user can mean by pressing it.
              if (matches.length > 0) choose(matches[0].value);
              else if (custom) choose(search.trim());
            }
          }}
          className="mb-1 w-full rounded-sm border border-line-2 bg-nested px-2 py-1.5 text-sm text-ink placeholder:text-ink-3 focus:outline-none"
        />
        <ul role="listbox" className="max-h-56 overflow-y-auto">
          {matches.map((option) => (
            <li key={option.value}>
              <button
                type="button"
                role="option"
                aria-selected={option.value === value}
                onClick={() => choose(option.value)}
                className={cn(
                  'w-full rounded-sm px-2 py-1.5 text-left text-sm hover:bg-surface-2',
                  option.value === value ? 'text-ink font-medium' : 'text-ink-2',
                )}
              >
                <span className="block truncate">{option.label ?? option.value}</span>
                {option.hint && (
                  <span className="block truncate text-xs text-ink-3">{option.hint}</span>
                )}
              </button>
            </li>
          ))}
          {custom && (
            <li>
              <button
                type="button"
                onClick={() => choose(search.trim())}
                className="w-full rounded-sm px-2 py-1.5 text-left text-sm text-ink-2 hover:bg-surface-2"
              >
                Use “{search.trim()}”
              </button>
            </li>
          )}
          {matches.length === 0 && !custom && (
            <li className="px-2 py-1.5 text-xs text-ink-3">Nothing matches.</li>
          )}
        </ul>
      </PopoverContent>
    </Popover>
  );
}
