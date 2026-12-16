import type { ComponentProps } from 'react';

import { cn } from '../../lib/ui/utils';

/** The step inspector's outer frame — one shell for every node type. */
export function StepPanelShell({ className, children, ...props }: ComponentProps<'aside'>) {
  return (
    <aside
      className={cn(
        'flex h-full w-full flex-col overflow-hidden rounded-lg border border-line-2 bg-surface shadow-panel',
        className,
      )}
      {...props}
    >
      {children}
    </aside>
  );
}
