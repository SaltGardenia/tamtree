/**
 * Switch — shadcn-style wrapper over Radix Switch, matching Meridian's `.switch`
 * (36x20 track, 16px thumb; brand-filled when on). Used for boolean
 * params so the panel reads like the reference screens.
 */

import * as SwitchPrimitive from '@radix-ui/react-switch';
import { forwardRef } from 'react';

import { cn } from '../../lib/ui/utils';
import { Label } from './label';

export const Switch = forwardRef<
  React.ElementRef<typeof SwitchPrimitive.Root>,
  React.ComponentPropsWithoutRef<typeof SwitchPrimitive.Root>
>(({ className, ...props }, ref) => (
  <SwitchPrimitive.Root
    ref={ref}
    className={cn(
      'peer inline-flex h-5 w-9 shrink-0 cursor-pointer items-center rounded-full border border-transparent transition-colors duration-[180ms]',
      'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand disabled:cursor-not-allowed disabled:opacity-45',
      // The off track is --line-strong, not --line-2: an unchecked switch is a
      // control you can still press, and 1.4.11 holds it to 3:1.
      'data-[state=checked]:bg-brand data-[state=unchecked]:bg-line-strong',
      className,
    )}
    {...props}
  >
    <SwitchPrimitive.Thumb
      className={cn(
        'pointer-events-none block size-4 translate-x-[2px] rounded-full bg-surface transition-transform duration-[180ms]',
        'data-[state=checked]:translate-x-[18px]',
      )}
    />
  </SwitchPrimitive.Root>
));
Switch.displayName = 'Switch';

/* SwitchRow — the shape a switch is almost always in: a name, a line of
 * consequence under it, and the control hard against the right edge.
 *
 * Hand-rolled everywhere it appeared, which is how the name ended up drawn as
 * the micro-label: `Label` had one treatment, so a sentence got shouted. It
 * uses `Label variant="row"` now, and the row is a primitive so nobody has to
 * decide again.
 *
 * The whole row is not a click target. A switch is destructive-adjacent — it
 * turns approval off — and a 700px-wide hit area that fires on a stray click
 * near the description is not the affordance you want for that. The label's
 * `htmlFor` still gives the words a click of their own.
 */
export interface SwitchRowProps {
  id: string;
  label: React.ReactNode;
  description?: React.ReactNode;
  checked: boolean;
  onCheckedChange: (checked: boolean) => void;
  disabled?: boolean;
  className?: string;
}

export function SwitchRow({
  id,
  label,
  description,
  checked,
  onCheckedChange,
  disabled,
  className,
}: SwitchRowProps) {
  const describedBy = description ? `${id}-description` : undefined;
  return (
    <div className={cn('flex items-start justify-between gap-4', className)}>
      <span className="flex min-w-0 flex-col gap-0.5">
        <Label htmlFor={id} variant="row">
          {label}
        </Label>
        {description && (
          <span id={describedBy} className="text-xs text-ink-3">
            {description}
          </span>
        )}
      </span>
      <Switch
        id={id}
        checked={checked}
        onCheckedChange={onCheckedChange}
        disabled={disabled}
        aria-describedby={describedBy}
      />
    </div>
  );
}
