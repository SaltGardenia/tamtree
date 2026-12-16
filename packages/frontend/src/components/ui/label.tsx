import { createContext, forwardRef, useContext, type LabelHTMLAttributes } from 'react';

import { cn } from '../../lib/ui/utils';

/* The micro-label — 11px, uppercase, semibold, widely tracked.

   Meridian calls this the signature of the system, and means it literally:
   every field label, table header, section eyebrow and stat-tile caption is
   this one treatment. It is what makes a dense screen scannable, because the
   labels stop competing with the values they name — at 11px in --ink-3 they
   read as scaffolding, and the eye goes to the data.

   That holds for a *field* label, which names a box you type into. It does not
   hold for a switch row, where the label is not scaffolding around the control
   — it *is* the thing being switched, and it is a sentence. Rendered as the
   micro-label, "Auto-approve refunds under $50" becomes
   "AUTO-APPROVE REFUNDS UNDER $50", which shouts, and reads as a caption for a
   toggle rather than as the statement the toggle turns on. So there are two
   treatments and exactly two, and `variant` is how you say which. */
export interface LabelProps extends LabelHTMLAttributes<HTMLLabelElement> {
  /**
   * `micro` (default) — the 11px uppercase signature, for field labels.
   * `row` — sentence case at body size, for a switch or checkbox row whose
   * label is the proposition itself. Matches `Choice`'s option name, because
   * they are the same kind of thing.
   * `field` — sentence case at 13px/600 in `ink-2`, for a surface that reads as
   * a form rather than a dense screen (the step workbench's Settings pane).
   * Rarely passed directly: `LabelDefaultVariant` makes it the default for a
   * subtree.
   */
  variant?: 'micro' | 'row' | 'field';
  /**
   * Render as a `<span>` for a label that names a *group* rather than a
   * control — a `radiogroup`, a fieldset. A `<label>` with no `htmlFor` is a
   * label pointing at nothing.
   */
  as?: 'label' | 'span';
}

const VARIANTS = {
  micro: 'text-xs font-semibold tracking-[0.06em] text-ink-3 uppercase',
  row: 'text-sm font-[560] text-ink',
  field: 'text-sm font-semibold text-ink-2',
} as const;

/** What a `Label` with no `variant` renders as, for everything under it. The
 *  step workbench sets `field`: its Settings pane is a form a non-technical
 *  author reads top to bottom, and a column of uppercase captions over every
 *  control reads as shouting there (workbench redesign). The default
 *  keeps the micro-label everywhere else. */
export const LabelDefaultVariant = createContext<'micro' | 'field'>('micro');

export const Label = forwardRef<HTMLLabelElement, LabelProps>(
  ({ className, variant, as = 'label', ...props }, ref) => {
    const fallback = useContext(LabelDefaultVariant);
    const Tag = as as 'label';
    return <Tag ref={ref} className={cn(VARIANTS[variant ?? fallback], className)} {...props} />;
  },
);
Label.displayName = 'Label';
