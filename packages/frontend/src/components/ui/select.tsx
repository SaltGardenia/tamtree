/**
 * Select — a thin shadcn-style wrapper over Radix Select (do not hand-roll
 * overlays). The trigger mirrors the
 * demo `.select` (hairline border, 8px radius, 13px ink); the popover rides
 * the `--shadow-pop` token so it reads like the rest of the chrome.
 */

import * as SelectPrimitive from '@radix-ui/react-select';
import { Check, ChevronDown } from 'lucide-react';
import { forwardRef } from 'react';

import { cn } from '../../lib/ui/utils';

export const Select = SelectPrimitive.Root;
export const SelectValue = SelectPrimitive.Value;
export const SelectGroup = SelectPrimitive.Group;

/** Uppercase group caption, after the demo's panel group headers. */
export const SelectLabel = forwardRef<
  React.ElementRef<typeof SelectPrimitive.Label>,
  React.ComponentPropsWithoutRef<typeof SelectPrimitive.Label>
>(({ className, ...props }, ref) => (
  <SelectPrimitive.Label
    ref={ref}
    className={cn(
      'px-2.5 pt-2 pb-1 text-xs font-semibold tracking-[.08em] text-ink-3 uppercase',
      className,
    )}
    {...props}
  />
));
SelectLabel.displayName = 'SelectLabel';

export const SelectSeparator = forwardRef<
  React.ElementRef<typeof SelectPrimitive.Separator>,
  React.ComponentPropsWithoutRef<typeof SelectPrimitive.Separator>
>(({ className, ...props }, ref) => (
  <SelectPrimitive.Separator
    ref={ref}
    className={cn('mx-1 my-1 h-px bg-line', className)}
    {...props}
  />
));
SelectSeparator.displayName = 'SelectSeparator';

export const SelectTrigger = forwardRef<
  React.ElementRef<typeof SelectPrimitive.Trigger>,
  React.ComponentPropsWithoutRef<typeof SelectPrimitive.Trigger>
>(({ className, children, ...props }, ref) => (
  <SelectPrimitive.Trigger
    ref={ref}
    className={cn(
      // DS field recipe (matches the Input primitive) + trigger layout.
      'flex w-full items-center justify-between gap-2 rounded-sm border border-line-2 bg-surface px-2.5 py-[7px] text-base text-ink',
      'transition-[border-color,box-shadow] hover:border-line-strong focus:border-focus focus:shadow-[0_0_0_3px_var(--focus-ring)] focus:outline-none',
      'disabled:bg-surface-2 disabled:text-ink-3 disabled:cursor-not-allowed data-[placeholder]:text-ink-3',
      className,
    )}
    {...props}
  >
    {children}
    <SelectPrimitive.Icon asChild>
      <ChevronDown className="size-4 text-ink-3" aria-hidden />
    </SelectPrimitive.Icon>
  </SelectPrimitive.Trigger>
));
SelectTrigger.displayName = 'SelectTrigger';

export const SelectContent = forwardRef<
  React.ElementRef<typeof SelectPrimitive.Content>,
  React.ComponentPropsWithoutRef<typeof SelectPrimitive.Content>
>(({ className, children, position = 'popper', ...props }, ref) => (
  <SelectPrimitive.Portal>
    <SelectPrimitive.Content
      ref={ref}
      position={position}
      className={cn(
        'z-50 max-h-72 min-w-[8rem] overflow-hidden rounded-btn border border-line-2 bg-popover shadow-pop',
        position === 'popper' && 'w-[var(--radix-select-trigger-width)]',
        className,
      )}
      {...props}
    >
      <SelectPrimitive.Viewport className="p-1">{children}</SelectPrimitive.Viewport>
    </SelectPrimitive.Content>
  </SelectPrimitive.Portal>
));
SelectContent.displayName = 'SelectContent';

export const SelectItem = forwardRef<
  React.ElementRef<typeof SelectPrimitive.Item>,
  React.ComponentPropsWithoutRef<typeof SelectPrimitive.Item> & {
    /** Muted right-aligned annotation shown in the list only — kept outside
     *  `ItemText` so it never leaks into the trigger's `SelectValue`. */
    hint?: string;
  }
>(({ className, children, hint, ...props }, ref) => (
  <SelectPrimitive.Item
    ref={ref}
    className={cn(
      'relative flex cursor-pointer select-none items-center rounded-sm py-[6px] pl-2.5 pr-8 text-sm text-ink',
      'data-[highlighted]:bg-hover data-[highlighted]:outline-none data-[state=checked]:text-brand-ink',
      'data-[disabled]:pointer-events-none data-[disabled]:opacity-50',
      className,
    )}
    {...props}
  >
    <SelectPrimitive.ItemText>{children}</SelectPrimitive.ItemText>
    {hint && (
      <span className="ml-auto max-w-[55%] truncate pl-3 text-xs text-ink-3">{hint}</span>
    )}
    <span className="absolute right-2.5 flex items-center">
      <SelectPrimitive.ItemIndicator>
        <Check className="size-4 text-brand" aria-hidden />
      </SelectPrimitive.ItemIndicator>
    </span>
  </SelectPrimitive.Item>
));
SelectItem.displayName = 'SelectItem';
