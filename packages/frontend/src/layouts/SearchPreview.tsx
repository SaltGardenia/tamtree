/**
 * The palette's preview pane and its small charts —.
 *
 * It shows the highlighted hit's details from what the server already sent:
 * the indexed `meta` plus the live details `/api/search` merged in for the
 * returned hits (a workflow's last five runs and seven-day counts, a
 * knowledge base's document count, an eval suite's last score). Nothing here
 * fetches; a recent carries only its indexed meta, so its preview is shorter.
 */

import { formatDuration, formatUsd, relativeTime } from '../lib/ui/format';
import { formatBytes } from '../lib/api/assets';
import { kindInfo, secondaryAction, type RecentHit, type SearchHit } from '../lib/api/search';
import { cn } from '../lib/ui/utils';
import { Timestamp } from '../components/ui';

type Hit = SearchHit | RecentHit;

interface LastRun {
  id: string;
  status: string;
  at: string;
}

const str = (value: unknown): string | null => (typeof value === 'string' && value ? value : null);
const num = (value: unknown): number | null => (typeof value === 'number' ? value : null);

function lastRuns(hit: Hit): LastRun[] {
  return Array.isArray(hit.meta.last_runs) ? (hit.meta.last_runs as LastRun[]) : [];
}

export function runs7d(hit: Hit): number[] | null {
  const value = hit.meta.runs_7d;
  return Array.isArray(value) && value.length === 7 ? (value as number[]) : null;
}

/** `tamtree.gmail_trigger` → `Gmail trigger`. */
function nodeLabel(type: string): string {
  const words = type
    .replace(/^tamtree\./, '')
    .replace(/[._-]+/g, ' ')
    .trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function statusTone(status: string): string {
  if (status === 'succeeded' || status === 'completed') return 'bg-good';
  if (status === 'failed' || status === 'cancelled' || status === 'timed_out') return 'bg-danger';
  if (status === 'running' || status === 'queued' || status === 'waiting') return 'bg-warn';
  return 'bg-ink-3';
}

/** Seven bars, oldest first, scaled to the busiest day. */
export function Sparkline({ counts, className }: { counts: number[]; className?: string }) {
  const max = Math.max(1, ...counts);
  const total = counts.reduce((a, b) => a + b, 0);
  return (
    <svg
      viewBox="0 0 34 12"
      role="img"
      aria-label={`${total} run${total === 1 ? '' : 's'} in the last 7 days`}
      className={cn('h-3 w-[34px]', className)}
    >
      {counts.map((count, i) => {
        const h = count === 0 ? 1 : Math.max(2, Math.round((count / max) * 12));
        return (
          <rect
            key={i}
            x={i * 5}
            y={12 - h}
            width={4}
            height={h}
            rx={0.5}
            className={count === 0 ? 'fill-line-2' : 'fill-brand'}
          />
        );
      })}
    </svg>
  );
}

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-3 py-1">
      <dt className="text-ink-3">{label}</dt>
      <dd className="min-w-0 truncate text-right text-ink">{children}</dd>
    </div>
  );
}

function Facts({ hit }: { hit: Hit }) {
  const m = hit.meta;
  const facts: [string, React.ReactNode][] = [];
  switch (hit.kind) {
    case 'flow': {
      facts.push(['Status', m.live === true ? 'Live' : m.published === true ? 'Published' : 'Draft']);
      if (str(m.trigger)) facts.push(['Trigger', nodeLabel(str(m.trigger)!)]);
      const last = lastRuns(hit)[0];
      if (last)
        facts.push([
          'Last run',
          <>
            {last.status} · <Timestamp iso={last.at} format="relative" />
          </>,
        ]);
      break;
    }
    case 'run':
      if (str(m.status)) facts.push(['Status', str(m.status)]);
      if (str(m.flow_name)) facts.push(['Workflow', str(m.flow_name)]);
      if (str(m.started_at) ?? str(m.created_at)) {
        facts.push([
          'Started',
          <Timestamp iso={(str(m.started_at) ?? str(m.created_at))!} format="relative" />,
        ]);
      }
      if (num(m.duration_ms) !== null) facts.push(['Duration', formatDuration(num(m.duration_ms))]);
      if (num(m.cost_usd) !== null) facts.push(['Cost', formatUsd(num(m.cost_usd))]);
      break;
    case 'agent':
      if (str(m.model_tier)) facts.push(['Model', str(m.model_tier)]);
      if (num(m.skills) !== null) facts.push(['Skills', num(m.skills)]);
      if (num(m.version) !== null) facts.push(['Version', `v${num(m.version)}`]);
      break;
    case 'knowledge':
      if (num(m.doc_count) !== null) facts.push(['Documents', num(m.doc_count)]);
      if (str(m.status)) facts.push(['Status', str(m.status)]);
      if (str(m.last_synced_at)) facts.push(['Last sync', <Timestamp iso={str(m.last_synced_at)!} format="relative" />]);
      if (m.restricted === true) facts.push(['Access', 'Restricted']);
      break;
    case 'eval':
      if (num(m.last_score) !== null) facts.push(['Last score', `${Math.round(num(m.last_score)! * 100)}%`]);
      if (str(m.last_run_at)) facts.push(['Last run', <Timestamp iso={str(m.last_run_at)!} format="relative" />]);
      if (str(m.suite_kind)) facts.push(['Kind', str(m.suite_kind)]);
      break;
    case 'model':
      if (str(m.provider)) facts.push(['Provider', str(m.provider)]);
      if (str(m.model)) facts.push(['Model id', str(m.model)]);
      if (m.default === true) facts.push(['Default', 'Yes']);
      break;
    case 'model_collection':
      if (str(m.modality)) facts.push(['Modality', str(m.modality)]);
      if (str(m.builtin)) facts.push(['Built in', 'Yes']);
      break;
    case 'credential':
      if (str(m.type)) facts.push(['Type', str(m.type)]);
      break;
    case 'asset':
      if (str(m.asset_kind)) facts.push(['Kind', str(m.asset_kind)]);
      if (str(m.mime_type)) facts.push(['Format', str(m.mime_type)]);
      if (num(m.size_bytes) !== null) facts.push(['Size', formatBytes(num(m.size_bytes)!)]);
      if (str(m.folder)) facts.push(['Folder', str(m.folder)]);
      break;
    case 'policy':
      if (str(m.enforcement)) facts.push(['Enforcement', str(m.enforcement)]);
      if (typeof m.enabled === 'boolean') facts.push(['Enabled', m.enabled ? 'Yes' : 'No']);
      break;
    case 'skill':
    case 'persona':
    case 'template':
      if (num(m.version) !== null) facts.push(['Version', `v${num(m.version)}`]);
      if (str(m.category)) facts.push(['Category', str(m.category)]);
      if (str(m.scan_status)) facts.push(['Scan', str(m.scan_status)]);
      break;
  }
  if (!facts.length) return null;
  return (
    <dl className="mt-3 divide-y divide-line text-xs">
      {facts.map(([label, value]) => (
        <Fact key={label} label={label}>
          {value}
        </Fact>
      ))}
    </dl>
  );
}

export function SearchPreview({ hit }: { hit: Hit | null }) {
  if (!hit) {
    return <p className="p-4 text-xs text-ink-3">Move to a result to preview it.</p>;
  }
  const info = kindInfo(hit.kind);
  const Icon = info.icon;
  const steps = Array.isArray(hit.meta.node_types) ? (hit.meta.node_types as string[]) : [];
  const runs = lastRuns(hit);
  const spark = runs7d(hit);
  const error = hit.kind === 'run' ? str(hit.meta.error) : null;
  const action = secondaryAction(hit);
  return (
    <div aria-label="Preview" className="p-4 text-sm">
      <div className="flex items-center gap-2 text-xs text-ink-3">
        <Icon className="h-3.5 w-3.5 text-brand-ink" aria-hidden />
        {info.label}
      </div>
      <h4 className="mt-1 break-words font-semibold text-ink">{hit.title}</h4>
      {hit.subtitle && <p className="mt-0.5 truncate text-xs text-ink-3">{hit.subtitle}</p>}

      {steps.length > 0 && (
        <ol aria-label="Steps" className="mt-3 flex flex-wrap items-center gap-1">
          {steps.map((type, i) => (
            <li
              key={`${type}-${i}`}
              className="rounded-sm border border-line-2 bg-surface-2 px-1.5 py-[1px] text-xs text-ink-2"
            >
              {nodeLabel(type)}
            </li>
          ))}
        </ol>
      )}

      {error && (
        <p className="mt-3 rounded-sm border border-danger-soft bg-danger-soft px-2 py-1.5 text-xs text-ink-2">
          {error}
        </p>
      )}

      <Facts hit={hit} />

      {(runs.length > 0 || spark) && (
        <div className="mt-3 flex items-center justify-between gap-3 text-xs text-ink-3">
          {runs.length > 0 && (
            <span className="flex items-center gap-1" aria-label="Last runs">
              {runs.map((run) => (
                <span
                  key={run.id}
                  title={`${run.status} · ${relativeTime(run.at)}`}
                  className={cn('h-2 w-2 rounded-full', statusTone(run.status))}
                />
              ))}
            </span>
          )}
          {spark && (
            <span className="flex items-center gap-1.5">
              7 days <Sparkline counts={spark} />
            </span>
          )}
        </div>
      )}

      {action && (
        <p className="mt-4 text-xs text-ink-3">
          <kbd className="font-sans">⌘↵</kbd> {action.label}
        </p>
      )}
    </div>
  );
}
