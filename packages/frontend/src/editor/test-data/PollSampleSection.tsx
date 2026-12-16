/**
 * "Fetch sample now", on a polling trigger's test data.
 *
 * Until this, the only way to see what a polling trigger would pick up was to
 * publish the flow, switch it on and wait for the next check — and every one
 * of those throwaway publishes stayed in Version history for good. This asks
 * the source once, on the draft, and shows what came back.
 *
 * Two promises, both kept server-side (`PipelineActivities.sample_poll`): the
 * fetch is the live trigger's own (address, auth, items path, filter), and it
 * never touches the trigger's memory of what it has seen — an item shown here
 * still starts a run once the trigger is live and finds it new.
 *
 * The fetch reads the **saved** draft, because it resolves the node's
 * credentials and those are bound to what the draft stores. The editor
 * autosaves, so this is the screen in all but the last second of typing.
 */

import { useMutation } from '@tanstack/react-query';

import { Button } from '../../components/ui';
import { ApiError } from '../../lib/api/api';
import { samplePollTrigger, type PollSample } from '../../lib/api/flows';

export interface PollSampleSectionProps {
  flowId: string;
  nodeId: string;
  /** Keep what one run would start with as the trigger's test data. */
  onUse: (items: Record<string, unknown>[]) => void;
}

/** "3 items", "1 item" — the singular is not "1 items". */
const itemsWord = (n: number) => (n === 1 ? '1 item' : `${n} items`);

/** The headline for a fetch that worked: what was there, and what the filter
 *  kept. A filter that dropped everything is the answer to "why does my
 *  trigger never fire", so it is said, not implied by an empty list. */
function foundLine(sample: PollSample): string {
  if (sample.total === 0) return 'The source answered with no items.';
  const kept = sample.total - sample.filtered_count;
  if (sample.filtered_count === 0) return `Found ${itemsWord(sample.total)}.`;
  if (kept === 0) return `Found ${itemsWord(sample.total)}, and the filter let none through.`;
  return `Found ${itemsWord(sample.total)}; ${kept} passed the filter.`;
}

export function PollSampleSection({ flowId, nodeId, onUse }: PollSampleSectionProps) {
  const fetchSample = useMutation({ mutationFn: () => samplePollTrigger(flowId, nodeId) });
  const sample = fetchSample.data;
  const failure =
    sample?.error ??
    (fetchSample.error
      ? fetchSample.error instanceof ApiError
        ? fetchSample.error.message
        : 'The sample could not be fetched.'
      : null);
  const shown = sample && !sample.error ? sample.items : [];
  const capped = sample ? sample.total - sample.filtered_count > shown.length : false;

  return (
    <section
      className="flex flex-col gap-2 rounded-btn border border-line bg-surface-2 p-3"
      data-testid="poll-sample"
    >
      <h3 className="text-sm font-[650] text-ink-2">Fetch a sample now</h3>
      {!sample && !failure && (
        <p className="text-sm text-ink-3">
          Check the source once, the way the trigger will, and see what it would pick up. Nothing
          is published, no run starts, and the trigger still treats these items as new once it is
          live.
        </p>
      )}

      {failure && <p className="text-sm text-warn-ink">{failure}</p>}

      {sample && !sample.error && (
        <>
          <p className="text-sm text-ink-2">{foundLine(sample)}</p>
          {sample.filter_error && (
            <p className="text-xs leading-snug text-warn-ink">
              The filter could not be read, so nothing was filtered out: {sample.filter_error}
            </p>
          )}
          {shown.length > 0 && (
            <pre
              data-testid="poll-sample-items"
              className="max-h-[260px] overflow-auto rounded-btn border border-line bg-surface p-2 font-mono text-xs leading-relaxed text-ink"
            >
              {JSON.stringify(shown, null, 2)}
            </pre>
          )}
          {capped && <p className="text-xs text-ink-3">Showing the first {shown.length}.</p>}
        </>
      )}

      <div className="flex flex-wrap items-center gap-2">
        {sample && sample.run_items.length > 0 && (
          <Button
            variant="primary"
            className="pointer-coarse:h-11"
            onClick={() => onUse(sample.run_items)}
          >
            Use as test data
          </Button>
        )}
        <Button
          variant={sample || failure ? 'secondary' : 'primary'}
          className="self-start pointer-coarse:h-11"
          onClick={() => fetchSample.mutate()}
          disabled={fetchSample.isPending}
        >
          {fetchSample.isPending ? 'Fetching…' : sample || failure ? 'Fetch again' : 'Fetch sample now'}
        </Button>
      </div>
      {sample && sample.run_items.length > 0 && sample.run_items.length < shown.length && (
        <p className="text-xs text-ink-3">
          This trigger starts one run per item, so the test data is the first one.
        </p>
      )}
    </section>
  );
}
