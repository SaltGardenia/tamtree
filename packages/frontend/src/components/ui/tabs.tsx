/**
 * Tabs — a thin shadcn-style wrapper over Radix Tabs (add Radix rather than
 * hand-roll roving-focus/arrow-key logic). `TabsList` renders `role="tablist"`;
 * `TabsTrigger` gets roving `tabIndex` and arrow-key navigation for free
 * from the primitive. Only the active `TabsContent` is mounted, matching
 * `role="tabpanel"` semantics (one panel in the a11y tree at a time).
 *
 * Two visual variants: `segmented` (default — today's pill-in-a-
 * tray look, unchanged) and `underline` (a plain underlined row, for listing
 * pages with several tabs plus counts). Both ride the same Radix primitive —
 * only the classes differ, so keyboard/roving-focus behaviour is identical.
 */

import * as TabsPrimitive from '@radix-ui/react-tabs';
import { createContext, forwardRef, useContext } from 'react';

import { cn } from '../../lib/ui/utils';

type TabsVariant = 'segmented' | 'underline';

const TabsVariantContext = createContext<TabsVariant>('segmented');

export const Tabs = TabsPrimitive.Root;

export const TabsList = forwardRef<
  React.ElementRef<typeof TabsPrimitive.List>,
  React.ComponentPropsWithoutRef<typeof TabsPrimitive.List> & { variant?: TabsVariant }
>(({ className, variant = 'segmented', ...props }, ref) => (
  <TabsVariantContext.Provider value={variant}>
    <TabsPrimitive.List
      ref={ref}
      className={cn(
        variant === 'segmented' && 'flex gap-1.5 overflow-x-auto rounded-xl bg-surface-2 p-1.5',
        variant === 'underline' && 'flex gap-0.5 overflow-x-auto border-b border-line',
        className,
      )}
      {...props}
    />
  </TabsVariantContext.Provider>
));
TabsList.displayName = 'TabsList';

export const TabsTrigger = forwardRef<
  React.ElementRef<typeof TabsPrimitive.Trigger>,
  React.ComponentPropsWithoutRef<typeof TabsPrimitive.Trigger>
>(({ className, ...props }, ref) => {
  const variant = useContext(TabsVariantContext);
  return (
    <TabsPrimitive.Trigger
      ref={ref}
      className={cn(
        variant === 'segmented' &&
          cn(
            'group flex min-w-[186px] flex-1 items-center gap-2.5 rounded-btn border border-transparent px-3 py-2.5 text-left text-ink-2',
            'transition-colors hover:bg-black/3',
            'data-[state=active]:border-line data-[state=active]:bg-surface data-[state=active]:text-ink',
          ),
        variant === 'underline' &&
          cn(
            'flex items-center gap-1.5 whitespace-nowrap border-b-2 border-transparent px-3 py-2.5 text-sm font-medium text-ink-3',
            'transition-colors hover:text-ink-2',
            'data-[state=active]:border-brand data-[state=active]:text-ink',
          ),
        className,
      )}
      {...props}
    />
  );
});
TabsTrigger.displayName = 'TabsTrigger';

/** A small count pill for a tab label — `underline` variant only. Tone
 * follows the tab's own active state (passed in, not derived: `TabsTrigger`
 * doesn't expose whether it's the active one to a plain child). */
export function TabCount({ count, active }: { count: number; active?: boolean }) {
  return (
    <span
      className={cn(
        'rounded-full px-1.5 py-0.5 text-xs font-semibold tabular-nums',
        // Neutral in both states: the tab's orange underline already
        // says which one is active, and an orange count beside it said it twice.
        active ? 'bg-surface-2 text-ink' : 'bg-surface-2 text-ink-3',
      )}
    >
      {count}
    </span>
  );
}

export const TabsContent = forwardRef<
  React.ElementRef<typeof TabsPrimitive.Content>,
  React.ComponentPropsWithoutRef<typeof TabsPrimitive.Content>
>(({ className, ...props }, ref) => (
  <TabsPrimitive.Content ref={ref} className={cn('mt-3.5', className)} {...props} />
));
TabsContent.displayName = 'TabsContent';
