/**
 * Slider — shadcn-style wrapper over Radix Slider, matching the field recipe the
 * Select and Switch primitives already use (hairline track, brand fill, the
 * brand-ring focus ring).
 *
 * The design system's first slider, added for the "Keywords <-> Meaning"
 * control and reused by the retrieval settings card, the RAG node inspector
 * and the re-ranker controls. Radix rather than `<input
 * type="range">` for the same reason every other overlay/control here is Radix:
 * keyboard and ARIA behaviour we would otherwise reimplement, badly.
 *
 * Controlled-only by design — every current caller needs to label the value as
 * it moves, so an uncontrolled mode would be a second code path nobody uses.
 */

import * as SliderPrimitive from '@radix-ui/react-slider';
import { forwardRef } from 'react';

import { cn } from '../../lib/ui/utils';

export const Slider = forwardRef<
  React.ElementRef<typeof SliderPrimitive.Root>,
  React.ComponentPropsWithoutRef<typeof SliderPrimitive.Root>
>(({ className, ...props }, ref) => (
  <SliderPrimitive.Root
    ref={ref}
    className={cn(
      'relative flex w-full touch-none select-none items-center py-2',
      'data-[disabled]:cursor-not-allowed data-[disabled]:opacity-55',
      className,
    )}
    {...props}
  >
    <SliderPrimitive.Track className="relative h-1.5 w-full grow overflow-hidden rounded-full bg-line-2">
      <SliderPrimitive.Range className="absolute h-full bg-brand" />
    </SliderPrimitive.Track>
    <SliderPrimitive.Thumb
      className={cn(
        'block size-4 rounded-full border border-line-2 bg-surface transition-shadow',
        'focus-visible:shadow-[0_0_0_3px_var(--brand-ring)] focus-visible:outline-none',
        'disabled:pointer-events-none',
      )}
    />
  </SliderPrimitive.Root>
));
Slider.displayName = 'Slider';
