/**
 * /dashboard — the insights home: spend, quality and activity
 * for the workspace over a 7/30/90-day window, read in one shot from
 * `GET /api/insights/summary`. Four stat tiles, two dependency-free inline-SVG
 * charts (runs and spend per day), the most-active workflows, and any live
 * quality-drift alerts. All copy is plain-language for non-technical owners.
 */

import { useQuery } from '@tanstack/react-query';
import { Home } from 'lucide-react';
import { useState } from 'react';
import { Link } from 'react-router';

import { InsightsBarChart, stepDecimals } from '../components/dashboard/InsightsBarChart';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue, StatStrip, StatTile, Table, Td, Th, Tr } from '../components/ui';
import { detectorCopy, listDriftAlerts } from '../lib/api/guardrails';
import {
  getInsightsSummary,
  type InsightsSummary,
  type InsightsTotals,
  type QualityRow,
} from '../lib/api/insights';
import { driftSummary } from '../trust/DriftAlerts';
import { usePageHeader } from '../layouts/AppShell';

const RANGES = [
  { value: '7', label: 'Last 7 days' },
  { value: '30', label: 'Last 30 days' },
  { value: '90', label: 'Last 90 days' },
];

const nf = new Intl.NumberFormat('en-US');
const money = (v: number) => `$${v.toFixed(2)}`;

/** The Spend tile's second line: the band behind the headline number, and the
 *  calls that are in neither half of it. Falls back to the token counts when
 *  every call priced exactly, which is the quiet case and the common one. */
function spendDetail(totals: InsightsTotals): string {
  const parts: string[] = [];
  if (totals.cost_estimated > 0) parts.push(`${money(totals.cost_estimated)} estimated`);
  if (totals.unpriced_calls > 0) {
    parts.push(`${nf.format(totals.unpriced_calls)} ${totals.unpriced_calls === 1 ? 'call' : 'calls'} not priced`);
  }
  if (parts.length > 0) return `incl. ${parts.join(' · ')}`;
  return `${nf.format(totals.tokens_in)} in · ${nf.format(totals.tokens_out)} out tokens`;
}

/** Weighted answer quality across the returned rollups (0..1), weighted by the
 * sample count so a busy flow-day counts more than a quiet one. */
function weightedQuality(rows: QualityRow[]): { pct: number; samples: number } | null {
  const samples = rows.reduce((s, r) => s + r.sample_count, 0);
  if (samples === 0) return null;
  const weighted = rows.reduce((s, r) => s + r.avg_score * r.sample_count, 0);
  return { pct: (weighted / samples) * 100, samples };
}

/** 'YYYY-MM-DD' → 'M/D' for the compact x-axis labels. */
function shortDay(iso: string): string {
  const [, m, d] = iso.split('-');
  return `${Number(m)}/${Number(d)}`;
}

function ChartCard({
  title,
  subtitle,
  legend,
  hasData,
  children,
}: {
  title: string;
  subtitle: string;
  legend?: React.ReactNode;
  hasData: boolean;
  children: React.ReactNode;
}) {
  return (
    <div className="rounded border border-line bg-surface p-4">
      <div className="flex items-start justify-between gap-3">
        <div>
          <div className="text-sm font-semibold text-ink">{title}</div>
          <div className="mt-0.5 text-sm text-ink-3">{subtitle}</div>
        </div>
        {legend}
      </div>
      <div className="mt-3">
        {hasData ? (
          children
        ) : (
          <div className="flex h-[160px] items-center justify-center text-sm text-ink-3">
            No activity in this range yet.
          </div>
        )}
      </div>
    </div>
  );
}

function LegendChip({ color, label }: { color: string; label: string }) {
  return (
    <span className="flex items-center gap-1.5 text-sm text-ink-2">
      <span className="inline-block size-2.5 rounded-sm" style={{ background: color }} />
      {label}
    </span>
  );
}

export function DashboardPage() {
  usePageHeader({ title: 'Home', icon: Home });
  const [days, setDays] = useState('30');
  const query = useQuery({
    queryKey: ['insights', days],
    queryFn: () => getInsightsSummary(Number(days)),
  });

  return (
    <div className="p-8">
      <div className="flex items-start justify-between gap-4">
        <div>
          <p className="mt-1 text-sm text-ink-3">
            Spend, quality, and activity across your workspace.
          </p>
        </div>
        <Select value={days} onValueChange={setDays}>
          <SelectTrigger aria-label="Time range" className="w-[150px]">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {RANGES.map((r) => (
              <SelectItem key={r.value} value={r.value}>
                {r.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      {query.isLoading && <p className="mt-6 text-sm text-ink-3">Loading…</p>}
      {query.isError && (
        <p className="mt-6 text-sm text-danger-ink">
          Couldn’t load your insights — refresh to try again.
        </p>
      )}

      {query.data && <DashboardBody data={query.data} />}
    </div>
  );
}

/**
 * The trust half of drift, next to the quality half. Fed by the same
 * endpoint the Trust page reads, so the two surfaces can never disagree about
 * what is currently alerting; empty is the normal state and says so, because
 * unlike the Trust page banner a dashboard tile with a heading is expected to
 * be there.
 */
function GuardrailDriftTile() {
  const alerts = useQuery({ queryKey: ['guardrail-drift-alerts'], queryFn: listDriftAlerts });
  const items = alerts.data?.items ?? [];
  return (
    <div className="rounded border border-line bg-surface">
      <div className="border-b border-line px-6 py-3">
        <h2 className="text-sm font-semibold text-ink">Guardrail drift</h2>
      </div>
      {items.length === 0 ? (
        <div className="flex flex-col items-center justify-center px-6 py-8 text-center">
          <p className="text-sm text-ink-2">No checks are firing more than usual.</p>
          <p className="mt-1 text-sm text-ink-3">
            Each check’s rate is compared with the week before it.
          </p>
        </div>
      ) : (
        <ul>
          {items.map((alert) => (
            <li
              key={`${alert.detector}-${alert.flow_id}-${alert.flow_version}`}
              className="flex items-start gap-3 border-b border-line px-6 py-3 last:border-b-0"
            >
              <span className="mt-0.5 flex size-6 shrink-0 items-center justify-center rounded-full bg-warn-soft text-sm text-warn-ink">
                ⚠
              </span>
              <div className="min-w-0">
                <div className="text-sm font-medium text-ink">
                  {detectorCopy(alert.detector).name}{' '}
                  <span className="font-normal text-ink-3">
                    on {alert.flow_name ?? 'a workflow'} v{alert.flow_version}
                  </span>
                </div>
                <div className="mt-0.5 text-sm text-ink-2">{driftSummary(alert)}</div>
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}


function DashboardBody({ data }: { data: InsightsSummary }) {
  const { totals, daily, top_flows: topFlows, quality } = data;
  const failureRate = totals.runs > 0 ? (totals.failed / totals.runs) * 100 : 0;
  const q = weightedQuality(quality);
  const drift = quality.filter((r) => r.drift_alert);

  const labels = daily.map((d) => shortDay(d.date));

  return (
    <>
      {/* stat tiles */}
      <StatStrip className="mt-6">
        <StatTile
          label="Runs"
          value={nf.format(totals.runs)}
          detail={
            <>
              {nf.format(totals.succeeded)} succeeded · {nf.format(totals.active_flows)} active
              {totals.active_flows === 1 ? ' workflow' : ' workflows'}
            </>
          }
        />
        <StatTile
          label="Failure rate"
          value={`${failureRate.toFixed(1)}%`}
          detail={
            totals.failed > 0 ? (
              <Link to="/runs" className="text-danger-ink hover:underline">
                {nf.format(totals.failed)} of {nf.format(totals.runs)} runs failed
              </Link>
            ) : (
              <span>No failed runs</span>
            )
          }
        />
        <StatTile
          label="Spend"
          value={money(totals.cost_usd)}
          /* What an accountant would write. `cost_usd` is exact plus
             estimated, so the tile says how much of it is a public rate card
             rather than a bill, and how many calls are in neither figure
             because nothing could price them. A single number here is what
             made the pricing bug invisible for two months. */
          detail={<>{spendDetail(totals)}</>}
        />
        <StatTile
          label="Answer quality"
          value={q ? `${q.pct.toFixed(0)}%` : '—'}
          detail={q ? `Weighted across ${nf.format(q.samples)} samples` : 'No samples yet'}
        />
      </StatStrip>

      {/* charts */}
      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <ChartCard
          title="Runs per day"
          subtitle="Completed runs across all workflows"
          hasData={daily.length > 0}
          legend={
            <span className="flex gap-3">
              <LegendChip color="var(--good)" label="Done" />
              <LegendChip color="var(--danger)" label="Failed" />
            </span>
          }
        >
          <InsightsBarChart
            ariaLabel="Runs per day, done and failed"
            labels={labels}
            series={[
              {
                label: 'Done',
                color: 'var(--good)',
                values: daily.map((d) => Math.max(d.runs - d.failed, 0)),
              },
              { label: 'Failed', color: 'var(--danger)', values: daily.map((d) => d.failed) },
            ]}
            integerAxis
            formatAxis={(v) => nf.format(Math.round(v))}
            formatValue={(v) => nf.format(Math.round(v))}
          />
        </ChartCard>

        <ChartCard
          title="Spend per day"
          subtitle="Model cost, all workflows (USD)"
          hasData={daily.length > 0}
        >
          <InsightsBarChart
            ariaLabel="Spend per day in US dollars"
            labels={labels}
            series={[{ label: 'Spend', color: 'var(--series-1)', values: daily.map((d) => d.cost_usd) }]}
            formatAxis={(v, step) =>
              `$${v.toFixed(step >= 1 ? stepDecimals(step) : Math.max(2, stepDecimals(step)))}`
            }
            formatValue={(v) => money(v)}
          />
        </ChartCard>
      </div>

      {/* most-active flows + drift alerts (quality, then guardrails) */}
      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <div className="rounded border border-line bg-surface">
          <div className="border-b border-line px-6 py-3">
            <h2 className="text-sm font-semibold text-ink">Most active workflows</h2>
          </div>
          {topFlows.length === 0 ? (
            <p className="px-6 py-8 text-center text-sm text-ink-3">
              No runs in this range yet.
            </p>
          ) : (
            <Table>
              <thead>
                <Tr>
                  <Th>Workflow</Th>
                  <Th fit numeric>Runs</Th>
                  <Th fit numeric>Success</Th>
                  <Th fit numeric>Cost</Th>
                </Tr>
              </thead>
              <tbody>
                {topFlows.map((f) => {
                  const success = f.runs > 0 ? ((f.runs - f.failed) / f.runs) * 100 : 100;
                  return (
                    <Tr key={f.flow_id}>
                      <Td>
                        <Link
                          to={`/runs?flow=${f.flow_id}`}
                          className="font-medium text-ink hover:text-brand-ink hover:underline"
                        >
                          {f.name}
                        </Link>
                      </Td>
                      <Td fit className="tabular-nums text-ink-2" numeric>
                        {nf.format(f.runs)}
                      </Td>
                      <Td fit numeric className={success < 90 ? 'text-danger-ink' : 'text-ink-2'}>
                        {success.toFixed(1)}%
                      </Td>
                      <Td fit className="tabular-nums text-ink-2" numeric>
                        {money(f.cost_usd)}
                      </Td>
                    </Tr>
                  );
                })}
              </tbody>
            </Table>
          )}
        </div>

        <div className="rounded border border-line bg-surface">
          <div className="border-b border-line px-6 py-3">
            <h2 className="text-sm font-semibold text-ink">Quality drift</h2>
          </div>
          {drift.length === 0 ? (
            <div className="flex flex-col items-center justify-center px-6 py-8 text-center">
              <p className="text-sm text-ink-2">No drift alerts.</p>
              <p className="mt-1 text-sm text-ink-3">
                Live answer quality is holding steady against each version’s baseline.
              </p>
            </div>
          ) : (
            <ul>
              {drift.map((r) => (
                <li
                  key={`${r.flow_id}-${r.flow_version}-${r.day}`}
                  className="flex items-start gap-3 border-b border-line px-6 py-3 last:border-b-0"
                >
                  <span className="mt-0.5 flex size-6 shrink-0 items-center justify-center rounded-full bg-warn-soft text-sm text-warn-ink">
                    ⚠
                  </span>
                  <div className="min-w-0">
                    <div className="text-sm font-medium text-ink">
                      {r.name} <span className="font-normal text-ink-3">v{r.flow_version}</span>
                    </div>
                    <div className="mt-0.5 text-sm text-ink-2">
                      Quality dropped to {(r.avg_score * 100).toFixed(0)}% on {r.day} ·{' '}
                      {nf.format(r.sample_count)} samples
                    </div>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>

        <GuardrailDriftTile />
      </div>
    </>
  );
}
