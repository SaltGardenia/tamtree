import type { ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';

/* Meridian's timeline: 9px disks straddling a 1px rule.

   The disk is a ring on --surface rather than a filled dot, so the line reads
   as continuous behind it — a run's trace is one thread with events on it, not
   a stack of separate rows. `live` is the exception and fills, because
   "happening right now" is the one state that should draw the eye down the
   list without being read. */
export type TimelineTone = 'neutral' | 'good' | 'danger' | 'running' | 'live';

const DISK: Record<TimelineTone, string> = {
  neutral: 'border-line-strong bg-surface',
  good: 'border-good bg-surface',
  danger: 'border-danger bg-surface',
  running: 'border-running bg-surface',
  live: 'border-live bg-live',
};

export function Timeline({ className, children }: { className?: string; children: ReactNode }) {
  return (
    <div
      className={cn(
        'relative pl-6 before:absolute before:top-1.5 before:bottom-1.5 before:left-[7px]',
        'before:w-px before:bg-line-2 before:content-[""]',
        className,
      )}
    >
      {children}
    </div>
  );
}

export interface TimelineItemProps {
  tone?: TimelineTone;
  name: ReactNode;
  /** Right-aligned, tabular — always say *when*, never just "recently". */
  time?: ReactNode;
  children?: ReactNode;
  className?: string;
}

export function TimelineItem({
  tone = 'neutral',
  name,
  time,
  children,
  className,
}: TimelineItemProps) {
  return (
    <div className={cn('relative pb-4 last:pb-0', className)}>
      <span
        aria-hidden
        className={cn(
          'absolute top-[5px] -left-6 size-[9px] rounded-full border-2',
          DISK[tone],
        )}
      />
      <div className="flex flex-wrap items-baseline gap-2">
        <span className="text-sm font-[580] text-ink">{name}</span>
        {time && <span className="ml-auto text-xs tabular-nums text-ink-3">{time}</span>}
      </div>
      {children && <div className="mt-[3px] text-sm text-ink-2">{children}</div>}
    </div>
  );
}
