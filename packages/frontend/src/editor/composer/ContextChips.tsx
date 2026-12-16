/**
 * The chip row above the Composer's input: what this turn is about, said
 * out loud and editable.
 *
 * The model behind it (and the reason it is a separate module) is in
 * `context.ts`. This file is the rendering and one decision the rendering
 * forced:
 *
 * **`Whole flow` is a chip, not the absence of chips.** An empty row would be
 * indistinguishable from a row that has not loaded, and the default is the
 * single most important thing to be able to see — it is the state in which a
 * turn is allowed to rewrite anything on the canvas. It is deliberately not
 * removable and not a button: there is nothing to do to it, only chips to add.
 */

import { Plus, X } from 'lucide-react';
import { useState } from 'react';

import { Input, Popover, PopoverContent, PopoverTrigger } from '../../components/ui';
import { cn } from '../../lib/ui/utils';
import type { ContextStep } from './context';

export interface ContextChipsProps {
  /** The steps in context, already resolved and in execution order. */
  chips: readonly ContextStep[];
  /** Everything on the canvas, execution order — the picker's list. */
  steps: readonly ContextStep[];
  onAdd: (id: string) => void;
  onRemove: (id: string) => void;
  /** Light the step on the canvas the pointer is over, the same way a change
   *  row does. Same question, so the same mechanism. */
  onHover?: (ids: readonly string[] | null) => void;
  disabled?: boolean;
}

export function ContextChips({
  chips,
  steps,
  onAdd,
  onRemove,
  onHover,
  disabled,
}: ContextChipsProps) {
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState('');

  const chosen = new Set(chips.map((chip) => chip.id));
  const unchosen = steps.filter((step) => !chosen.has(step.id));
  const needle = search.trim().toLowerCase();
  const available = unchosen.filter(
    (step) =>
      needle === '' ||
      step.label.toLowerCase().includes(needle) ||
      step.id.toLowerCase().includes(needle) ||
      step.typeLabel.toLowerCase().includes(needle),
  );

  const choose = (id: string) => {
    onAdd(id);
    setSearch('');
    setOpen(false);
  };

  return (
    <div
      data-testid="composer-context"
      className="mb-1.5 flex flex-wrap items-center gap-1"
      onMouseLeave={() => onHover?.(null)}
    >
      {chips.length === 0 ? (
        <span className="inline-flex h-6 items-center rounded-full border border-line-2 bg-surface-2 px-2 text-xs font-bold text-ink-3">
          Whole flow
        </span>
      ) : (
        chips.map((chip) => (
          <span
            key={chip.id}
            data-testid="context-chip"
            data-node-id={chip.id}
            onMouseEnter={() => onHover?.([chip.id])}
            /* Neutral, deliberately. Compose violet means "the Composer made
               this, and you have not accepted it yet" — a context chip is the
               opposite on both counts: you chose it, and it is a statement about
               what you are *about* to ask. Tinting it would have put the one
               colour that marks unaccepted work on the one control in this
               panel that is entirely the user's. It matches `Whole flow`
               beside it for the same reason: they are two spellings of the same
               fact. */
            className="inline-flex h-6 max-w-[180px] items-center gap-1 rounded-full border border-line-2 bg-surface-2 pl-2 pr-1 text-xs font-bold text-ink-2"
          >
            <span className="truncate">{chip.label}</span>
            <button
              type="button"
              aria-label={`Remove ${chip.label} from context`}
              disabled={disabled}
              onClick={() => onRemove(chip.id)}
              className="grid h-4 w-4 shrink-0 place-items-center rounded-full text-ink-3 hover:bg-line-2 hover:text-ink disabled:pointer-events-none"
            >
              <X className="h-3 w-3" strokeWidth={2.5} aria-hidden />
            </button>
          </span>
        ))
      )}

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
            // Disabled when every step is already a chip, which on a one-step
            // flow is the state you reach immediately — a picker that opens on
            // an empty list is a button that lies about having something behind
            // it. Deliberately `unchosen`, not `available`: a search that
            // matches nothing must not disable the control the search box lives
            // behind.
            disabled={disabled || unchosen.length === 0}
            className="inline-flex h-6 items-center gap-0.5 rounded-full border border-dashed border-line-2 pl-1.5 pr-2 text-xs font-bold text-ink-3 hover:border-compose hover:text-compose-ink disabled:pointer-events-none disabled:opacity-45"
          >
            <Plus className="h-3 w-3" strokeWidth={2.5} aria-hidden />
            Add context
          </button>
        </PopoverTrigger>
        <PopoverContent className="p-1">
          <Input
            autoFocus
            aria-label="Search steps"
            placeholder="Search steps…"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && available.length > 0) {
                event.preventDefault();
                choose(available[0].id);
              }
            }}
            className="mb-1 py-1.5 text-sm"
          />
          <ul role="listbox" className="max-h-56 overflow-y-auto">
            {available.map((step) => (
              <li key={step.id}>
                <button
                  type="button"
                  role="option"
                  aria-selected={false}
                  onClick={() => choose(step.id)}
                  className={cn(
                    'w-full rounded-sm px-2 py-1.5 text-left text-sm text-ink-2 hover:bg-surface-2',
                  )}
                >
                  <span className="block truncate">{step.label}</span>
                  <span className="block truncate text-xs text-ink-3">{step.typeLabel}</span>
                </button>
              </li>
            ))}
            {available.length === 0 && (
              <li className="px-2 py-1.5 text-sm text-ink-3">No other steps.</li>
            )}
          </ul>
        </PopoverContent>
      </Popover>
    </div>
  );
}
