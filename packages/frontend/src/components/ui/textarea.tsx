import { forwardRef, type TextareaHTMLAttributes } from 'react';

import { cn } from '../../lib/ui/utils';
import { fieldClass } from './input';

/* The multi-line field.
 *
 * There was no primitive for this, and `input.tsx` said so in its own comment:
 * `fieldClass` existed as "the escape hatch for controls that aren't an
 * <Input> (native <select>/<textarea> in dialogs)". Twenty hand-rolled
 * `<textarea>` across sixteen files took that hatch, and a string constant did
 * what string constants do — a divergent copy of the recipe appeared twenty
 * times, disagreeing with the canonical one on radius, horizontal padding,
 * type step *and* the entire focus treatment.
 *
 * So the hatch gets a door. `fieldClass` stays exported for the native
 * `<select>`s that still need it, but nothing has to re-type a recipe to get a
 * textarea any more.
 *
 * `resize-y`, not the browser default `both`: a textarea dragged wider than
 * its column overflows the grid track it sits in, and the two-column detail
 * layout has no slack to absorb that. Height is the axis a person actually
 * wants.
 */
export const Textarea = forwardRef<HTMLTextAreaElement, TextareaHTMLAttributes<HTMLTextAreaElement>>(
  ({ className, rows = 4, ...props }, ref) => (
    <textarea
      ref={ref}
      rows={rows}
      className={cn(fieldClass, 'resize-y leading-[1.55]', className)}
      {...props}
    />
  ),
);
Textarea.displayName = 'Textarea';
