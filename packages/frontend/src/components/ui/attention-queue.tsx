/**
 * AttentionQueue — the "needs your attention" strip pattern:
 * a bordered card whose rows are, individually, whichever tone the item
 * earns (the word carries the meaning, colour only reinforces — a
 * `critical` row and a `neutral` row can sit in the same list). Renders
 * `null` for an empty `items` array so a caller never has to guard a
 * conditional render around it.
 *
 * First consumer: `/runs`' failing-trigger strip. Second: the `/tools`
 * listing's changed/errored/never-synced/stale queue.
 */

import type { LucideIcon } from 'lucide-react';
import type { ReactNode } from 'react';
import { Link } from 'react-router';

import { cn } from '../../lib/ui/utils';
import { IconChip } from './icon-chip';

export type AttentionTone = 'warn' | 'danger' | 'neutral';

export interface AttentionItem {
  id: string;
  tone: AttentionTone;
  icon: LucideIcon;
  title: ReactNode;
  badge?: ReactNode;
  meta?: ReactNode;
  action: { label: string; to: string };
}

export interface AttentionQueueProps {
  title: string;
  icon: LucideIcon;
  items: AttentionItem[];
  className?: string;
}

const TONE_TEXT: Record<AttentionTone, string> = {
  warn: 'text-warn-ink',
  danger: 'text-danger-ink',
  neutral: 'text-ink',
};

export function AttentionQueue({ title, icon: HeaderIcon, items, className }: AttentionQueueProps) {
  if (items.length === 0) return null;
  return (
    <div className={cn('overflow-hidden rounded border border-line bg-surface', className)}>
      <div className="flex items-center gap-2 px-4 py-2.5">
        <HeaderIcon className="h-4 w-4 shrink-0 text-ink-3" aria-hidden />
        <h2 className="text-sm font-semibold text-ink">
          {title}{' '}
          <span className="font-normal text-ink-3">
            · {items.length} item{items.length === 1 ? '' : 's'}
          </span>
        </h2>
      </div>
      <ul className="border-t border-line">
        {items.map((item) => (
          <li key={item.id} className="border-b border-line last:border-b-0">
            <Link
              to={item.action.to}
              className="flex items-center gap-3 px-4 py-2.5 hover:bg-nested"
            >
              <IconChip icon={item.icon} tone={item.tone} size={28} />
              <span className="min-w-0 flex-1">
                <span className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
                  <span className={cn('font-medium', TONE_TEXT[item.tone])}>{item.title}</span>
                  {item.badge}
                  {item.meta && <span className="text-sm text-ink-2">{item.meta}</span>}
                </span>
              </span>
              <span className="shrink-0 text-xs font-medium text-ink-3">
                {item.action.label}
              </span>
            </Link>
          </li>
        ))}
      </ul>
    </div>
  );
}
