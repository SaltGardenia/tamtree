/**
 * /feedback — what real users think of the agents' answers (feedback.html
 * design). Negative ratings were already auto-seeded as eval cases
 * server-side; the page shows the loop and hosts the live-quality sampling
 * settings (`OnlineEvalWorkflow`).
 */

import { useMutation, useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { Link } from 'react-router';

import { Button, Input, Label, LIST_PAGE_FRAME, PageHeader, TableSkeleton, Timestamp } from '../components/ui';
import { getOnlineConfig, putOnlineConfig } from '../lib/api/evals';
import { listFeedback, type FeedbackItem } from '../lib/api/feedback';
import { listFlows } from '../lib/api/flows';
import { cn } from '../lib/ui/utils';

const TABS = [
  { key: 'all', label: 'All feedback' },
  { key: 'negative', label: 'Needs review' },
  { key: 'positive', label: 'Happy' },
] as const;

type TabKey = (typeof TABS)[number]['key'];

const NEGATIVE = (item: FeedbackItem) => item.rating <= 2;

function Stat({ k, v, d }: { k: string; v: string; d: string }) {
  return (
    <div className="rounded border border-line bg-surface p-4">
      <div className="text-xs font-semibold uppercase tracking-wide text-ink-3">{k}</div>
      <div className="mt-1 text-lg font-semibold text-ink">{v}</div>
      <div className="mt-0.5 text-sm text-ink-3">{d}</div>
    </div>
  );
}

function OnlineQualityCard() {
  const config = useQuery({ queryKey: ['online-config'], queryFn: getOnlineConfig });
  const [samplePct, setSamplePct] = useState<string | null>(null);
  const [driftPct, setDriftPct] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: () =>
      putOnlineConfig({
        sample_pct: Number(samplePct ?? config.data?.sample_pct ?? 0),
        drift_delta: Number(driftPct ?? (config.data?.drift_delta ?? 0.1) * 100) / 100,
      }),
  });

  const sampleValue = samplePct ?? String(config.data?.sample_pct ?? 0);
  const driftValue = driftPct ?? String(Math.round((config.data?.drift_delta ?? 0.1) * 100));

  return (
    <div className="rounded border border-line bg-surface">
      <div className="border-b border-line px-6 py-3">
        <h2 className="text-base font-[650] text-ink">Live quality watch</h2>
      </div>
      <div className="space-y-3 px-6 py-3.5">
        <p className="text-sm text-ink-3">
          Every hour, a sample of real runs is graded by an AI judge. If quality drifts below the
          score a version published with, you get an alert.
        </p>
        <div className="flex items-center gap-2">
          {/* A row rather than a stacked `Field`: the control has a trailing
              unit ("% · 0 turns it off") that only reads next to it. `Label`
              and `Input` are still the primitives — what a `Field` would add
              here is a column direction this row does not want. */}
          <Label variant="row" className="w-44 shrink-0" htmlFor="sample-pct">
            Grade this share of runs
          </Label>
          <Input
            id="sample-pct"
            type="number"
            min={0}
            max={100}
            className="w-20"
            value={sampleValue}
            onChange={(event) => setSamplePct(event.target.value)}
          />
          <span className="text-sm text-ink-3">% · 0 turns it off</span>
        </div>
        <div className="flex items-center gap-2">
          <Label variant="row" className="w-44 shrink-0" htmlFor="drift-pct">
            Alert when quality drops
          </Label>
          <Input
            id="drift-pct"
            type="number"
            min={1}
            max={100}
            className="w-20"
            value={driftValue}
            onChange={(event) => setDriftPct(event.target.value)}
          />
          <span className="text-sm text-ink-3">points below the published score</span>
        </div>
        <div className="flex items-center gap-2">
          {save.isSuccess && <span className="text-sm text-good-ink">Saved.</span>}
          {save.isError && (
            <span className="text-sm text-danger-ink">Couldn’t save the settings.</span>
          )}
          <span className="ml-auto" />
          <Button size="sm" disabled={save.isPending || config.isLoading} onClick={() => save.mutate()}>
            {save.isPending ? 'Saving…' : 'Save settings'}
          </Button>
        </div>
      </div>
    </div>
  );
}

export function FeedbackPage() {
  const [tab, setTab] = useState<TabKey>('all');
  const feedback = useQuery({ queryKey: ['feedback'], queryFn: () => listFeedback({ limit: 200 }) });
  const flows = useQuery({ queryKey: ['flows'], queryFn: () => listFlows() });
  const flowName = (id: string) => flows.data?.items.find((flow) => flow.id === id)?.name ?? 'workflow';

  const all = feedback.data?.items ?? [];
  const items = all.filter((item) =>
    tab === 'all' ? true : tab === 'negative' ? NEGATIVE(item) : !NEGATIVE(item),
  );
  const negative = all.filter(NEGATIVE);
  const seeded = all.filter((item) => item.seeded_case_id != null);
  const positivePct = all.length ? Math.round(((all.length - negative.length) / all.length) * 100) : 0;

  return (
    <div className={LIST_PAGE_FRAME}>
      <PageHeader
        sticky
        title="Feedback"
        lede="What real users think of your agents’ answers."
        docs="user-guide/runs/feedback-and-proposals"
      />

      <div className="mt-6 grid gap-4 sm:grid-cols-4">
        <Stat k="Responses rated" v={String(all.length)} d="most recent first" />
        <Stat k="Happy" v={`${positivePct}%`} d="rated 3 stars or more" />
        <Stat k="Needs review" v={String(negative.length)} d="rated 1–2 stars" />
        <Stat
          k="Turned into test cases"
          v={String(seeded.length)}
          d="guarding the publish gate"
        />
      </div>

      <div className="mt-6 grid items-start gap-4 lg:grid-cols-[0.62fr_0.38fr]">
        <div>
          <div className="flex items-center gap-1.5">
            {TABS.map((entry) => (
              <button
                key={entry.key}
                type="button"
                onClick={() => setTab(entry.key)}
                className={cn(
                  'rounded-full px-3 py-1 text-sm font-semibold transition-colors',
                  tab === entry.key
                    ? 'bg-brand text-white'
                    : 'border border-line bg-surface text-ink-2 hover:bg-surface-2',
                )}
              >
                {entry.label}
              </button>
            ))}
          </div>

          <div className="mt-3 rounded border border-line bg-surface">
            {feedback.isLoading && <TableSkeleton className="border-0" rows={4} columns={4} />}
            {!feedback.isLoading && items.length === 0 && (
              <p className="px-6 py-6 text-sm text-ink-3">
                Nothing here yet — ratings arrive through the API and chat widget.
              </p>
            )}
            {items.map((item) => (
              <div
                key={item.id}
                className="flex items-start gap-3 border-b border-line px-6 py-3 last:border-b-0"
              >
                <span
                  aria-hidden="true"
                  className={cn(
                    'flex size-7 shrink-0 items-center justify-center rounded text-sm',
                    NEGATIVE(item)
                      ? 'bg-danger-soft text-danger-ink'
                      : 'bg-good-soft text-good-ink',
                  )}
                >
                  {NEGATIVE(item) ? '👎' : '👍'}
                </span>
                <div className="min-w-0 grow">
                  <p className="text-sm font-medium text-ink">
                    {item.comment ? `“${item.comment}”` : `${item.rating} of 5 stars`}
                  </p>
                  <p className="mt-0.5 text-sm text-ink-3">
                    {flowName(item.flow_id)} · <Timestamp iso={item.created_at} />
                    {item.comment && ` · ${item.rating}/5`}
                    {item.source === 'studio' && ' · a builder, in the editor'}
                  </p>
                </div>
                <div className="flex shrink-0 flex-col items-end gap-1.5">
                  {item.seeded_case_id && (
                    <span className="rounded-full bg-good-soft px-2.5 py-0.5 text-xs font-semibold text-good-ink">
                      ✓ test case added
                    </span>
                  )}
                  <Link
                    to={`/runs/${item.run_id}`}
                    className="text-sm font-medium text-ink-3 hover:text-ink"
                  >
                    See full run
                  </Link>
                </div>
              </div>
            ))}
          </div>

          <div className="mt-4 flex items-start gap-2 rounded border border-line bg-brand-soft/30 px-4 py-3 text-sm text-ink-2">
            <span aria-hidden="true">🔁</span>
            <p>
              <b>The improvement loop:</b> a bad answer becomes a test case → you fix the
              instructions or documents → the fix must pass that test (and all the others) before
              it can go live.
            </p>
          </div>
        </div>

        <OnlineQualityCard />
      </div>
    </div>
  );
}
