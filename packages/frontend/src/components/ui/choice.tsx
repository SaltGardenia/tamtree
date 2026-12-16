import type { LucideIcon } from 'lucide-react';
import type { ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';

/* A radio rendered as a choosable panel.

   Used wherever the choice deserves a sentence of explanation, which for
   model, runtime and storage pickers is always: the option names alone
   ("Managed", "Bring your own") do not tell anyone which one they want. */
export interface ChoiceProps {
  checked: boolean;
  onSelect: () => void;
  name: ReactNode;
  description?: ReactNode;
  disabled?: boolean;
  /** An icon in place of the radio dot, for a choice whose two options read
   *  as two different things (e.g. *Use base* / *Override*). */
  icon?: LucideIcon;
  /** How the checked state is drawn. `ink` is for the option that is the
   *  quiet default, so only the active departure from it wears the brand. */
  checkedTone?: 'brand' | 'ink';
  /** Set by `RadioGroup` for roving focus; leave unset for a standalone Choice. */
  tabIndex?: number;
  className?: string;
}

export function Choice({
  checked,
  onSelect,
  name,
  description,
  disabled,
  icon: Icon,
  checkedTone = 'brand',
  tabIndex,
  className,
}: ChoiceProps) {
  return (
    <button
      type="button"
      role="radio"
      aria-checked={checked}
      disabled={disabled}
      tabIndex={tabIndex}
      onClick={onSelect}
      className={cn(
        'flex w-full gap-2.5 rounded-md border p-3 text-left transition-[border-color,background-color]',
        'focus-visible:outline-none focus-visible:shadow-[0_0_0_3px_var(--brand-ring)]',
        'disabled:cursor-not-allowed disabled:opacity-45',
        checked
          ? checkedTone === 'ink'
            ? 'border-ink bg-surface shadow-[inset_0_0_0_1px_var(--ink)]'
            : 'border-brand bg-brand-soft shadow-[inset_0_0_0_1px_var(--brand)]'
          : 'border-line-2 bg-surface hover:border-line-strong hover:bg-nested',
        className,
      )}
    >
      {Icon ? (
        <Icon
          aria-hidden
          size={18}
          strokeWidth={2}
          className={cn(
            'mt-0.5 shrink-0',
            checked ? (checkedTone === 'ink' ? 'text-ink' : 'text-brand') : 'text-ink-3',
          )}
        />
      ) : (
        <span
          aria-hidden
          className={cn(
            'mt-0.5 size-4 shrink-0 rounded-full bg-surface',
            checked ? 'border-[5px] border-brand' : 'border border-line-strong',
          )}
        />
      )}
      <span className="min-w-0">
        <span className="block text-sm font-[560] text-ink">{name}</span>
        {description && (
          <span className="mt-0.5 block text-sm text-ink-2">{description}</span>
        )}
      </span>
    </button>
  );
}
