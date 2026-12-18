/**
 * One attached capability, as a row: icon, name, plain-language
 * detail, source, status badge, remove. This is the shape the design reference
 * prescribes — what the agent HAS, readable at a glance, instead of a checkbox
 * buried in a list of everything it COULD have.
 *
 * The name is a button that opens a read-only detail popover; removal is a
 * separate control so a mis-aimed click cannot silently detach a capability.
 */

import { X } from 'lucide-react';

import { Popover, PopoverContent, PopoverTrigger, Row } from '../ui';
import type { AttachmentBadgeTone, AttachmentItem } from './attachment-items';
import { cn } from '../../lib/ui/utils';

const BADGE_TONE: Record<AttachmentBadgeTone, string> = {
  neutral: 'bg-neutral-soft text-ink-2',
  warn: 'bg-warn-soft text-warn-ink',
  danger: 'bg-danger-soft text-danger-ink',
};

export function AttachmentBadgeChip({
  tone,
  children,
}: {
  tone: AttachmentBadgeTone;
  children: React.ReactNode;
}) {
  return (
    <span
      className={cn(
        'shrink-0 rounded-full px-2 py-0.5 text-sm font-semibold',
        BADGE_TONE[tone],
      )}
    >
      {children}
    </span>
  );
}

export function AttachmentRow({
  item,
  icon,
  onRemove,
  control,
  /** `page` sits flush inside a borderless `RowList` box; `compact` keeps
   *  the original flush-left spacing inside the drawer's padded card. */
  density = 'compact',
}: {
  item: AttachmentItem;
  /** Leading glyph for the kind — an emoji or a lucide icon (usually an
   *  `IconChip`). */
  icon?: React.ReactNode;
  /** Omit to render the row read-only (no remove control). */
  onRemove?: (id: string) => void;
  /**
   * An extra per-row control (e.g. the tools section's autonomy `Switch`),
   * rendered before the remove button so `X` stays the row's last, most
   * destructive control. This file stays generic — it renders whatever
   * node the caller passes and knows nothing about what it does.
   */
  control?: React.ReactNode;
  density?: 'page' | 'compact';
}) {
  return (
    <Row
      className={density === 'compact' ? 'px-0 py-2.5' : undefined}
      icon={icon}
      title={
        <Popover>
          <PopoverTrigger asChild>
            <button
              type="button"
              className="max-w-full truncate text-left font-medium text-ink hover:underline"
            >
              {item.name}
            </button>
          </PopoverTrigger>
          <PopoverContent className="p-3">
            <p className="text-sm font-semibold text-ink">{item.name}</p>
            {item.detail && <p className="mt-1 text-sm text-ink-3">{item.detail}</p>}
            {item.facts && item.facts.length > 0 && (
              <dl className="mt-2 flex flex-col gap-1">
                {item.facts.map((fact) => (
                  <div key={fact.label} className="flex gap-2 text-sm">
                    <dt className="shrink-0 text-ink-3">{fact.label}</dt>
                    <dd className="min-w-0 flex-1 text-ink-2">{fact.value}</dd>
                  </div>
                ))}
              </dl>
            )}
          </PopoverContent>
        </Popover>
      }
      meta={[item.detail, item.source].filter(Boolean).join(' · ')}
      badge={
        item.badge && (
          <AttachmentBadgeChip tone={item.badge.tone}>{item.badge.label}</AttachmentBadgeChip>
        )
      }
      actions={
        (control || onRemove) && (
          <div className="flex shrink-0 items-center gap-2">
            {control}
            {onRemove && (
              <button
                type="button"
                aria-label={`Remove ${item.name}`}
                title="Remove — applies when you save"
                onClick={() => onRemove(item.id)}
                className="shrink-0 rounded p-1 text-ink-3 hover:bg-neutral-soft hover:text-ink focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            )}
          </div>
        )
      }
    />
  );
}
