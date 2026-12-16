import type { ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';
import { Label } from './label';

/* Field / Hint — the label, control and help-text stack that every form row is.
 *
 * There was no primitive for this either, and the cost showed up as 34 bare
 * `<label>` carrying three different ad-hoc typographies (`text-sm
 * font-semibold text-ink-2`, `text-sm text-ink-2`, `text-sm text-ink`) where
 * `Label` defines exactly one. A row nobody has to assemble is a row nobody
 * can assemble three ways.
 *
 * **The error replaces the hint; they never stack.** Two lines of small grey
 * and red text under one control is a field that has grown a paragraph, and
 * the hint is the less urgent of the two by definition. `error` also drives
 * `aria-invalid` on the control, so the danger border, the danger focus halo
 * and the message all come from one prop rather than three call sites that can
 * disagree.
 */

/** What `Field` hands its control: the wiring, so the caller writes none of it. */
export interface FieldControlProps {
  id: string;
  'aria-describedby': string | undefined;
  'aria-invalid': true | undefined;
}

export interface FieldProps {
  /** Ties the label to the control and seeds the hint's id. */
  htmlFor: string;
  label?: ReactNode;
  /** Help text, shown while there is no error. */
  hint?: ReactNode;
  /** Replaces `hint` and marks the control invalid. */
  error?: ReactNode;
  /**
   * The control. As a function it receives `id`, `aria-describedby` and
   * `aria-invalid` already computed — the path to prefer. As plain nodes it is
   * the caller's job to wire them, which is what a composite control
   * (`Select`, whose id belongs on `SelectTrigger`) needs.
   */
  children: ReactNode | ((field: FieldControlProps) => ReactNode);
  className?: string;
}

export function Field({ htmlFor, label, hint, error, children, className }: FieldProps) {
  const message = error ?? hint;
  const describedBy = message ? `${htmlFor}-hint` : undefined;
  const control: FieldControlProps = {
    id: htmlFor,
    'aria-describedby': describedBy,
    'aria-invalid': error ? true : undefined,
  };

  return (
    <div className={cn('flex flex-col gap-1.5', className)}>
      {label && <Label htmlFor={htmlFor}>{label}</Label>}
      {typeof children === 'function' ? children(control) : children}
      {message && (
        <Hint id={describedBy} tone={error ? 'danger' : undefined}>
          {message}
        </Hint>
      )}
    </div>
  );
}

export interface HintProps {
  id?: string;
  tone?: 'danger';
  children: ReactNode;
  className?: string;
}

/** The line under a control. Standalone for the rows `Field` does not own —
 *  a fieldset's note, a switch row's caveat. */
export function Hint({ id, tone, children, className }: HintProps) {
  return (
    <span
      id={id}
      className={cn('text-xs', tone === 'danger' ? 'text-danger-ink' : 'text-ink-3', className)}
    >
      {children}
    </span>
  );
}
