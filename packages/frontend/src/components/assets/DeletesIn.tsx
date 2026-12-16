/**
 * "Deletes in 3 days" —. Every file the library will drop
 * on its own says so where it is listed: a knowledge upload's 24 hours, a run
 * output under retention, a file in the trash waiting for the purge. Renders
 * nothing for a file that stays until someone removes it, so the label is
 * only ever news.
 *
 * Warn-toned inside two days, so the files about to go stand out from the ones
 * on a long retention clock. The exact time is in the tooltip.
 */

import { Clock } from 'lucide-react';

import { deletesInLabel } from '../../lib/api/assets';
import { cn } from '../../lib/ui/utils';
import { formatFullMoment } from '../../lib/ui/format';

const SOON_MS = 48 * 3_600_000;

export function DeletesIn({
  at,
  className,
  now,
}: {
  at: string | null | undefined;
  className?: string;
  now?: Date;
}) {
  const label = deletesInLabel(at, now);
  if (!label || !at) return null;
  const soon = new Date(at).getTime() - (now ?? new Date()).getTime() < SOON_MS;
  return (
    <span
      className={cn(
        'inline-flex items-center gap-1 text-xs',
        soon ? 'text-warn-ink' : 'text-ink-3',
        className,
      )}
      // An explicit date: `formatTimestamp` reads anything after midnight as
      // "Today", which is only right for the past.
      title={`Deletes ${formatFullMoment(at)}`}
    >
      <Clock className="h-3 w-3 shrink-0" aria-hidden />
      {label}
    </span>
  );
}
