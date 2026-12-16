import { Check, Minus } from 'lucide-react';
import { forwardRef, useEffect, useRef, type InputHTMLAttributes, type ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';

/* The checkbox, and the row it usually sits in.
 *
 * `fieldClass` is an input recipe and does not fit a box you tick, so pages
 * that needed one hand-rolled the whole thing — `accent-[var(--brand)]` on a
 * raw `<input>`, which hands the drawing to the browser and gives up the
 * border, the radius and the focus halo the rest of the form uses.
 *
 * Built on a native `<input type="checkbox">` rather than a `<button role>`:
 * it submits with a form, it toggles on Space without any code, and it carries
 * `indeterminate` — the state a select-all header needs and the one a
 * hand-rolled button always forgets. `appearance-none` takes the drawing back.
 *
 * Sized `size-4` with `Choice`'s border, deliberately: a radio and a checkbox
 * on the same form that differ by two pixels read as a mistake.
 */

export interface CheckboxProps extends Omit<InputHTMLAttributes<HTMLInputElement>, 'type' | 'size'> {
  /** Neither checked nor unchecked — a select-all over a partial selection. */
  indeterminate?: boolean;
  /**
   * The row's name. Sentence case, body size — this is a sentence you are
   * agreeing to, not a field label, so it is not the micro-label `Label` draws.
   */
  label?: ReactNode;
  /** The line under the name. */
  description?: ReactNode;
}

export const Checkbox = forwardRef<HTMLInputElement, CheckboxProps>(
  ({ className, indeterminate, label, description, disabled, ...props }, ref) => {
    const inner = useRef<HTMLInputElement>(null);

    useEffect(() => {
      // `indeterminate` is a property, not an attribute — React cannot set it
      // from JSX, so it has to be written to the node.
      if (inner.current) inner.current.indeterminate = indeterminate ?? false;
    }, [indeterminate]);

    const box = (
      <span className="relative inline-grid shrink-0 place-items-center">
        <input
          type="checkbox"
          disabled={disabled}
          ref={(node) => {
            inner.current = node;
            if (typeof ref === 'function') ref(node);
            else if (ref) ref.current = node;
          }}
          className={cn(
            'peer size-4 appearance-none rounded-sm border border-line-strong bg-surface',
            'transition-[border-color,background-color,box-shadow] hover:border-brand',
            'checked:border-brand checked:bg-brand indeterminate:border-brand indeterminate:bg-brand',
            'focus-visible:border-brand focus-visible:shadow-[0_0_0_3px_var(--brand-ring)] focus-visible:outline-none',
            'disabled:cursor-not-allowed disabled:opacity-45',
            className,
          )}
          {...props}
        />
        {/* Drawn over the box rather than inside it: the input is a leaf
            element and cannot have children. `pointer-events-none` keeps the
            whole box clickable. */}
        <Check
          aria-hidden
          strokeWidth={3}
          className={cn(
            'pointer-events-none absolute size-3 text-ink-inv opacity-0',
            indeterminate ? '' : 'peer-checked:opacity-100',
          )}
        />
        {indeterminate && (
          <Minus
            aria-hidden
            strokeWidth={3}
            className="pointer-events-none absolute size-3 text-ink-inv"
          />
        )}
      </span>
    );

    if (!label && !description) return box;

    return (
      <label
        className={cn(
          'flex items-start gap-2.5 text-sm text-ink-2',
          disabled ? 'cursor-not-allowed opacity-45' : 'cursor-pointer',
        )}
      >
        <span className="mt-0.5">{box}</span>
        <span className="min-w-0">
          {label && <span className="block text-ink">{label}</span>}
          {description && <span className="mt-0.5 block text-xs text-ink-3">{description}</span>}
        </span>
      </label>
    );
  },
);
Checkbox.displayName = 'Checkbox';
