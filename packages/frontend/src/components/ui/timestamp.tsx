/**
 * A moment, shown the short way ("Today 6:42 PM", "5 min ago") with the whole
 * of it on hover: the full date, the time, and the timezone's name. Times
 * follow the timezone on the reader's account (user-profile), so two people
 * can read the same row differently; the tooltip is what makes a shared
 * screenshot unambiguous.
 *
 * Use it wherever a moment is rendered as part of the page, including inside
 * a sentence (`Updated <Timestamp …/>`). Only a moment that must be a plain
 * string (a `title`, an `aria-label`, a list of strings) is formatted with
 * `lib/ui/format.ts` directly.
 */

import {
  compactAge,
  formatDate,
  formatDateTime,
  formatFullMoment,
  formatTimestamp,
  relativeTime,
  tableAge,
} from '../../lib/ui/format';

export type TimestampFormat = 'short' | 'relative' | 'compact' | 'date' | 'datetime' | 'age';

export interface TimestampProps {
  /** ISO 8601, or epoch milliseconds. */
  iso: string | number;
  /** How the visible text reads. `short` (the default) is "Today 6:42 PM";
   *  `relative` is "5 min ago", then the date; `compact` is "5m"; `age` is
   *  "5 min ago", then "16 Nov" (a table date cell, `TdDate`). */
  format?: TimestampFormat;
  /** The reference moment for `relative` and `compact` (epoch ms), so a list
   *  can render every row against one clock. */
  now?: number;
  className?: string;
}

function visible(iso: string, format: TimestampFormat, now: number | undefined): string {
  switch (format) {
    case 'relative':
      return relativeTime(iso, now);
    case 'compact':
      return compactAge(iso, now);
    case 'age':
      return tableAge(iso, now);
    case 'date':
      return formatDate(iso);
    case 'datetime':
      return formatDateTime(iso);
    default:
      return formatTimestamp(iso, now === undefined ? undefined : new Date(now));
  }
}

export function Timestamp({ iso, format = 'short', now, className }: TimestampProps) {
  const moment = typeof iso === 'number' ? new Date(iso).toISOString() : iso;
  return (
    <time dateTime={moment} title={formatFullMoment(moment)} className={className}>
      {visible(moment, format, now)}
    </time>
  );
}
