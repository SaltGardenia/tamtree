import type { ReactNode } from 'react';

/** The Code step's reference cards (Output shape, Packages, Limits) as one
 *  joined list under a "Step settings" label. Moved out of `ParamPanel`. */
export function StepSettingsGroup({ children }: { children: ReactNode }) {
  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center gap-2.5 pt-1">
        <span className="text-xs font-bold tracking-wider text-ink-3 uppercase">
          Step settings
        </span>
        <span className="h-px flex-1 bg-line" aria-hidden />
      </div>
      <div className="flex flex-col overflow-hidden rounded-md border border-line-2 bg-surface">
        {children}
      </div>
    </div>
  );
}
