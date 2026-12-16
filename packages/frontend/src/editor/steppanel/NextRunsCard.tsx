/**
 * Next runs — when a schedule trigger would fire.
 *
 * Read off the cron and timezone on screen, the draft's, before anything is
 * activated: the times are Temporal's own answer (the server asks it with a
 * paused, throwaway schedule of the same spec activation registers), so they
 * can't disagree with what will actually fire. A cron Temporal rejects says
 * why, in its words.
 */
import { useQuery } from '@tanstack/react-query';
import { CalendarClock } from 'lucide-react';

import { useDebouncedValue } from '../../components/attachments/PickerDialog';
import { ApiError } from '../../lib/api/api';
import { previewSchedule } from '../../lib/api/flows';
import { CompactEmpty, StepCard } from './StepCard';
import { formatWith, isValidTimeZone } from '../../lib/ui/format';

/** "Mon 27 Oct, 09:30" in the schedule's own timezone. */
export function formatFireTime(iso: string, timezone: string): string {
  const options = {
    weekday: 'short',
    day: 'numeric',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit',
  } as const;
  // The schedule's zone, not the reader's: this card answers "when does it
  // fire where it is set to fire". An unknown zone falls back to the reader's.
  return formatWith(iso, options, isValidTimeZone(timezone) ? { timeZone: timezone } : {});
}

export function NextRunsCard({
  title,
  flowId,
  cron,
  timezone,
  invalid = false,
}: {
  title: string;
  flowId: string | undefined;
  cron: string;
  timezone: string | null;
  /** The Schedule fields already say what is wrong (`scheduleTriggerProblems`):
   *  point there rather than asking Temporal to say it again in its words. */
  invalid?: boolean;
}) {
  // Typing a cron is a sequence of half-crons; ask once it settles.
  /* A string, not an object: a fresh object each render would re-arm the
     debounce for ever. */
  const key = useDebouncedValue(`${cron.trim()}\u0000${timezone ?? ''}`, 500);
  const [settledCron, settledZone] = key.split('\u0000');
  const settled = { cron: settledCron, timezone: settledZone || null };
  const preview = useQuery({
    queryKey: ['schedule-preview', flowId, settled.cron, settled.timezone],
    queryFn: () => previewSchedule(flowId!, settled.cron, settled.timezone),
    enabled: Boolean(flowId && settled.cron) && !invalid,
    staleTime: 60_000,
    retry: false,
  });
  const zone = settled.timezone || 'UTC';
  const refused = preview.error instanceof ApiError && preview.error.status === 422;

  return (
    <StepCard
      title={title}
      icon={CalendarClock}
      description={`In ${zone}. Nothing runs until the workflow is published and active.`}
    >
      {!settled.cron ? (
        <CompactEmpty icon={CalendarClock}>Set a cron expression to see when it runs.</CompactEmpty>
      ) : invalid ? (
        <CompactEmpty icon={CalendarClock}>Fix the schedule above to see when it runs.</CompactEmpty>
      ) : preview.isLoading ? (
        <p className="text-xs text-ink-3">Working out the next runs…</p>
      ) : refused ? (
        <p className="text-xs text-danger-ink" data-testid="next-runs-error">
          {preview.error instanceof Error ? preview.error.message : 'That cron expression isn’t valid.'}
        </p>
      ) : preview.isError ? (
        <p className="text-xs text-ink-3">Couldn’t work out the next runs right now.</p>
      ) : (
        <ol className="divide-y divide-line overflow-hidden rounded-btn border border-line" data-testid="next-runs">
          {(preview.data?.next_runs ?? []).map((iso) => (
            <li key={iso} className="px-2.5 py-1.5 text-xs tabular-nums text-ink">
              {formatFireTime(iso, zone)}
            </li>
          ))}
        </ol>
      )}
    </StepCard>
  );
}
