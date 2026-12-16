/**
 * Digest: what is waiting in a registered Digest Trigger, under its
 * "Trigger activity" report. One row per key — how many items, when the first
 * and last arrived, and when the release rule says they go — with *Release
 * now* per key and for all of them.
 *
 * Polled while the panel is open: a digest's whole point is that its counts
 * move between runs, so a snapshot taken when the panel opened goes stale in
 * exactly the way an author is watching for.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { Button } from '../components/ui';
import { getDigestWaiting, releaseDigest, type DigestWaiting } from '../lib/api/flows';
import { formatWith } from '../lib/ui/format';

const POLL_MS = 10_000;
/** Keys listed before "and N more" — the panel is a dock, not a table. */
const MAX_KEYS = 8;

function when(iso: string): string {
  return formatWith(iso, { dateStyle: 'short', timeStyle: 'short' });
}

export function DigestActivity({ triggerId }: { triggerId: string }) {
  const client = useQueryClient();
  const key = ['digest-waiting', triggerId];
  const waiting = useQuery<DigestWaiting>({
    queryKey: key,
    queryFn: () => getDigestWaiting(triggerId),
    refetchInterval: POLL_MS,
  });
  const release = useMutation({
    mutationFn: (keyHash?: string) => releaseDigest(triggerId, keyHash),
    // The engine releases asynchronously; ask again shortly rather than
    // pretending the counts already dropped. The release started runs, so the
    // trigger's health above ("Runs started", the canvas dot) moved too.
    onSuccess: () =>
      setTimeout(() => {
        void client.invalidateQueries({ queryKey: key });
        void client.invalidateQueries({ queryKey: ['trigger-health'] });
      }, 1500),
  });

  const data = waiting.data;
  if (!data) return null;
  const shown = data.keys.slice(0, MAX_KEYS);
  const hidden = data.keys.length - shown.length;

  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-ink-2">
          {data.waiting_items === 0
            ? `Nothing is waiting in ${data.digest_name}.`
            : `${data.waiting_items} item${data.waiting_items === 1 ? '' : 's'} waiting in ${data.digest_name}.`}
        </p>
        {data.keys.length > 0 && (
          <Button
            size="sm"
            variant="secondary"
            onClick={() => release.mutate(undefined)}
            disabled={release.isPending}
          >
            {release.isPending ? 'Releasing…' : 'Release all now'}
          </Button>
        )}
      </div>
      {shown.length > 0 && (
        <ul className="flex flex-col gap-1.5">
          {shown.map((row) => (
            <li
              key={row.key_hash}
              className="flex items-start justify-between gap-2 rounded-btn border border-line bg-surface-2 px-2.5 py-2 text-sm"
            >
              <div className="min-w-0">
                <p className="truncate font-[560] text-ink" title={row.key || 'No key'}>
                  {row.key || <span className="text-ink-3">No key</span>}
                </p>
                <p className="text-xs text-ink-3">
                  {row.count} item{row.count === 1 ? '' : 's'} · first {when(row.first_at)} · goes{' '}
                  {when(row.release_at)}
                </p>
              </div>
              <Button
                size="sm"
                variant="ghost"
                onClick={() => release.mutate(row.key_hash)}
                disabled={release.isPending}
              >
                Release now
              </Button>
            </li>
          ))}
        </ul>
      )}
      {hidden > 0 && <p className="text-xs text-ink-3">and {hidden} more</p>}
      {release.isError && (
        <p className="text-sm text-danger-ink">Couldn’t release — try again in a moment.</p>
      )}
    </div>
  );
}
