import { Timestamp } from '../../components/ui';
import type { TriggerHealth } from '../../lib/api/flows';
import { cn } from '../../lib/ui/utils';
import { DigestActivity } from '../DigestActivity';
import { TONE_DOT, healthBadge } from '../trigger-health';

/** "Trigger activity" — the registered trigger's own report, shown
 *  under its params. Rendered only for a *registered* trigger: on a draft or a
 *  deactivated flow there is nothing true to say, and saying nothing beats a
 *  row of zeroes that reads like "it fired zero times". */
export function TriggerActivity({ health }: { health: TriggerHealth }) {
  const badge = healthBadge(health);
  return (
    <section className="flex flex-col gap-2">
      <hr className="border-line" />
      <h3 className="text-sm font-[650] text-ink-2">Trigger activity</h3>
      <p className="flex items-center gap-2 text-sm text-ink">
        <span aria-hidden className={cn('size-2 shrink-0 rounded-full', TONE_DOT[badge.tone])} />
        <span className="font-[650]">{badge.label}</span>
      </p>
      <p className="text-sm text-ink-2">{badge.tooltip}</p>
      <dl className="grid grid-cols-2 gap-x-3 gap-y-1 text-sm">
        <dt className="text-ink-3">Runs started</dt>
        <dd className="text-ink-2">{health.fired_count}</dd>
        {health.filtered_count > 0 && (
          <>
            <dt className="text-ink-3">Filtered out</dt>
            <dd className="text-ink-2">{health.filtered_count}</dd>
          </>
        )}
        {health.next_fire_at && (
          <>
            <dt className="text-ink-3">Next check</dt>
            <dd className="text-ink-2"><Timestamp iso={health.next_fire_at} format="datetime" /></dd>
          </>
        )}
      </dl>
      {health.kind === 'digest' && <DigestActivity triggerId={health.trigger_id} />}
    </section>
  );
}
