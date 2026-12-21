/** The step workbench's Output pane: the step's items, what it sent, its logs
 *  and the comparison with the last attempt. Moved out of `StepWorkbench.tsx`. */

import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Braces,
  ChevronRight,
  CircleAlert,
  CircleCheck,
  CircleX,
  FlaskConical,
  GitCompare,
  Loader2,
  Pin,
  History,
  Play,
  Rows3,
  ScrollText,
  Send,
  Table2,
  TriangleAlert,
  type LucideIcon,
} from 'lucide-react';
import {
  type ReactNode,
  useEffect,
  useRef,
  useState,
} from 'react';
import {
  Button,
  noticeBox,
  noticeInk,
  SegmentedTabs,
} from '../../components/ui';
import { ItemRecords } from '../../components/runs/runtree/ItemRecords';
import { getNodeOutput, getRunSteps } from '../../lib/api/flows';
import { cn } from '../../lib/ui/utils';
import { ORIGIN_LABEL, type StepData } from './flow-data';
import type { PinnedItem } from '../types';
import { type Attempt } from './attempts';
import { ItemTable } from './ItemTable';
import type { FixtureMock } from '../../lib/api/evals';
import { shortRunId } from '../run/use-editor-run';
import type { RunChange } from '../publish/staleness';
import {
  type DiffLine,
  describeLine,
  diffValues,
  shapeDiff,
} from './attempt-diff';
import { RECORD_KEY, recordLocation, resultPhrase } from './result-phrase';
import { type ShapeDelta } from './workbench-layout';
import { CopyButton, JsonView, Stepper, Tabs } from './workbench-parts';

/** A trigger's test data as the Output pane reads it: what it hands on. */
export function triggerOutput(data: StepData, runId?: string): OutputState {
  const count = Object.values(data.ports).reduce((sum, items) => sum + items.length, 0);
  return {
    loading: false,
    ports: data.ports,
    sent: null,
    logs: null,
    status: 'test_data',
    fromRun: runId ? shortRunId(runId) : undefined,
    durationMs: null,
    costUsd: null,
    summary: `${ORIGIN_LABEL[data.origin]} · ${count} item${count === 1 ? '' : 's'}`,
  };
}

/** A case's pin as the Output pane reads it: what tests
 *  replay, or, unpinned, the recording kept to compare and pin again. */
export function caseOutput(mock: FixtureMock, caseName: string): OutputState {
  const count = mock.items.length;
  const items = `${count} item${count === 1 ? '' : 's'}`;
  return {
    loading: false,
    ports: { [mock.port]: mock.items as Array<{ json: Record<string, unknown> }> },
    sent: null,
    logs: null,
    status: mock.replay === false ? 'case_recording' : 'case_pin',
    durationMs: null,
    costUsd: null,
    summary:
      mock.replay === false
        ? `Recorded in “${caseName}”, not replayed · ${items}`
        : `Pinned in “${caseName}” · ${items}`,
  };
}

/** An attempt as the Output pane reads it (4.2/4.4). */
export function attemptOutput(attempt: Attempt, index: number, total: number): OutputState {
  const { result } = attempt;
  const count = Object.values(result.ports).reduce((sum, items) => sum + items.length, 0);
  return {
    loading: false,
    ports: result.ports,
    sent: result.sent,
    logs: result.logs,
    status: result.status,
    durationMs: result.duration_ms,
    costUsd: result.cost_usd,
    error: result.error,
    summary: [
      `attempt ${total - index}`,
      result.status === 'succeeded' ? '✓' : result.status === 'failed' ? '✗' : 'needs a run',
      result.dry_run ? 'dry run' : null,
      `${count} item${count === 1 ? '' : 's'}`,
      `${result.duration_ms} ms`,
    ]
      .filter(Boolean)
      .join(' · '),
  };
}

interface OutputState {
  loading: boolean;
  ports: Record<string, Array<{ json: Record<string, unknown> }>>;
  sent: Record<string, unknown> | null;
  logs: string[] | null;
  status: string | null;
  durationMs: number | null;
  costUsd: number | null;
  error?: string | null;
  summary: string;
  /** When the run's step finished (ms), to tell it from an older attempt. */
  finishedAt?: number | null;
  /** A trigger's data that came from a run: the run's short id. */
  fromRun?: string;
}

export function useStepOutput(runId: string | undefined, nodeId: string): OutputState {
  const output = useQuery({
    queryKey: ['node-output', runId, nodeId],
    queryFn: () => getNodeOutput(runId!, nodeId),
    enabled: Boolean(runId),
    retry: false,
  });
  const steps = useQuery({
    queryKey: ['run-steps', runId],
    queryFn: () => getRunSteps(runId!),
    enabled: Boolean(runId),
  });
  const step = steps.data?.items.find((row) => row.node_id === nodeId);
  const status = step?.status ?? null;
  /* A run started from the panel (Continue from here) is open before this
     step has run, so the output read then is empty. The step rows refresh as
     the run goes; the output is read again when this step's status moves. */
  const queryClient = useQueryClient();
  const seenStatus = useRef(status);
  useEffect(() => {
    if (seenStatus.current === status) return;
    seenStatus.current = status;
    if (runId && status && status !== 'running') {
      void queryClient.invalidateQueries({ queryKey: ['node-output', runId, nodeId] });
    }
  }, [queryClient, runId, nodeId, status]);
  const ports = output.data?.ports ?? {};
  const count = Object.values(ports).reduce((total, items) => total + items.length, 0);
  const parts: string[] = [];
  if (status === 'succeeded') parts.push('✓');
  if (status === 'failed') parts.push('✗ failed');
  if (output.data) parts.push(`${count} item${count === 1 ? '' : 's'}`);
  if (step?.duration_ms != null) parts.push(`${step.duration_ms} ms`);
  return {
    loading: output.isLoading,
    ports,
    sent: output.data?.sent ?? null,
    logs: step?.logs ?? null,
    status,
    durationMs: step?.duration_ms ?? null,
    costUsd: step?.cost_usd ?? null,
    summary: runId ? parts.join(' · ') : 'not run',
    finishedAt: step?.finished_at ? Date.parse(step.finished_at) : null,
  };
}

const OUTPUT_TABS = ['output', 'sent', 'logs', 'compare'] as const;

const OUTPUT_TAB_LABEL = { output: 'Items', sent: 'Sent', logs: 'Logs', compare: 'Compare' } as const;

const OUTPUT_TAB_ICON = { output: Rows3, sent: Send, logs: ScrollText, compare: GitCompare } as const;

/** How the Items tab draws the items — the reader's pick, remembered. */
type ItemsView = 'records' | 'table' | 'json';

const ITEMS_VIEW_KEY = 'tamtree.workbench.items-view';

const ITEMS_VIEWS: ReadonlyArray<{ value: ItemsView; label: string; Icon: LucideIcon }> = [
  // The stored value stays `records` (the remembered pick survives); the
  // reader sees "Details", which is what the view is — one item's fields.
  { value: 'records', label: 'Details', Icon: Rows3 },
  { value: 'table', label: 'Table', Icon: Table2 },
  { value: 'json', label: 'JSON', Icon: Braces },
];

function readItemsView(): ItemsView {
  try {
    const stored = localStorage.getItem(ITEMS_VIEW_KEY);
    return stored === 'table' || stored === 'json' ? stored : 'records';
  } catch {
    return 'records';
  }
}

/** The same labelled segmented control as Input's Fields · Records ·
 *  JSON — a filled active segment in a recessed tray — rather than three
 *  unlabelled icons. */
function ItemsViewSwitch({ value, onChange }: { value: ItemsView; onChange: (view: ItemsView) => void }) {
  return (
    <div
      role="group"
      aria-label="Show items as"
      className="inline-flex shrink-0 gap-0.5 rounded-btn border border-line-2 bg-surface-2 p-0.5 text-xs"
      data-testid="items-view"
    >
      {ITEMS_VIEWS.map(({ value: view, label, Icon }) => (
        <button
          key={view}
          type="button"
          aria-pressed={view === value}
          aria-label={label}
          onClick={() => onChange(view)}
          className={cn(
            'flex h-7 items-center gap-1.5 rounded-sm px-2 font-[650] transition-colors',
            view === value ? 'bg-surface text-ink shadow-sm' : 'text-ink-3 hover:text-ink',
          )}
        >
          <Icon className={cn('size-3.5 shrink-0', view === value && 'text-brand-ink')} aria-hidden />
          {label}
        </button>
      ))}
    </div>
  );
}

interface AttemptNav {
  current: Attempt;
  previous?: Attempt;
  onRestore?: () => void;
  index: number;
  total: number;
  onOlder: () => void;
  onNewer: () => void;
}

export function OutputPane({
  nodeType,
  crewStep = false,
  state,
  hasRun,
  attempt,
  nextStep,
  nextName,
  controls,
  changedSinceRun,
  delta,
  onTest,
  testing,
  sourceLabel,
  stale,
  onRevert,
  onResume,
  recording,
}: {
  nodeType?: string;
  /** A crew's lead or member: its work is in the conversation, not here. */
  crewStep?: boolean;
  state: OutputState;
  hasRun: boolean;
  attempt: AttemptNav | null;
  nextStep?: () => void;
  nextName?: string;
  controls?: ReactNode;
  changedSinceRun?: boolean;
  delta?: ShapeDelta | null;
  /** The empty state's one action. */
  onTest?: () => void;
  testing?: boolean;
  /** What a test runs on, for the empty state ("Ada, inbound · dry run"). */
  sourceLabel?: string;
  /** The run's output is shown, but the step or one before it
   *  changed since that run — what changed, field by field. */
  stale?: RunChange | null;
  /** Put the run's settings back on the step (only params changed). */
  onRevert?: () => void;
  /** Offered beside the pinned run's failure. */
  onResume?: () => void;
  /** The output an unpinned step's case recorded, for Compare. */
  recording?: Recording | null;
}) {
  const [tab, setTab] = useState<(typeof OUTPUT_TABS)[number]>('output');
  const [view, setViewState] = useState<ItemsView>(readItemsView);
  const setView = (next: ItemsView) => {
    setViewState(next);
    try {
      localStorage.setItem(ITEMS_VIEW_KEY, next);
    } catch {
      // storage unavailable: the pick lasts for this pane
    }
  };
  if (!hasRun) {
    return (
      <div
        className="flex h-full flex-col items-center justify-center gap-3 px-6 text-center"
        data-testid="output-empty"
      >
        <span className="flex size-10 items-center justify-center rounded-full bg-brand-soft text-brand-ink">
          <Play className="size-5" aria-hidden />
        </span>
        <p className="text-sm font-[650] text-ink">See what this step produces</p>
        <p className="max-w-[34ch] text-xs text-ink-3">
          {`Runs on ${sourceLabel ?? 'your test data'}. A dry run sends nothing for real.`}
        </p>
        {onTest && (
          <Button size="sm" onClick={onTest} disabled={testing} data-testid="output-test-step">
            {testing ? <Loader2 className="size-4 animate-spin" aria-hidden /> : <Play className="size-4" aria-hidden />}
            Test step
            <kbd className="ml-1 text-xs opacity-70">⌘↵</kbd>
          </Button>
        )}
      </div>
    );
  }
  if (state.loading) {
    return (
      <div className="flex flex-col gap-3">
        {stale && <StaleRunNotice stale={stale} onTest={onTest} testing={testing} onRevert={onRevert} />}
        <p className="text-sm text-ink-3">Loading the output…</p>
      </div>
    );
  }
  const ports = Object.entries(state.ports);
  const count = ports.reduce((sum, [, items]) => sum + items.length, 0);
  const dryRun = Boolean(state.sent && state.sent.dry_run);
  // A success is said in the step's own words — "1 record found" — and
  // the count leaves the meta line, since the pill now carries it.
  const succeeded = state.status === 'succeeded';
  const status =
    succeeded
      ? { text: resultPhrase(nodeType, count, dryRun), tone: 'bg-good-soft text-good-ink', Icon: CircleCheck }
      : state.status === 'failed'
        ? { text: 'Failed', tone: 'bg-danger-soft text-danger-ink', Icon: CircleX }
        : state.status === 'needs_run'
          ? { text: 'Needs a real run', tone: 'bg-warn-soft text-warn-ink', Icon: CircleAlert }
          : state.status === 'test_data'
            ? state.fromRun
              ? // A run's data is never called test data.
                { text: `From run #${state.fromRun}`, tone: 'bg-brand-soft text-brand-ink', Icon: History }
              : { text: 'Test data', tone: 'bg-brand-soft text-brand-ink', Icon: FlaskConical }
            : state.status === 'case_pin'
              ? // The case controls below carry Pinned, with Edit and Unpin.
                { text: '', tone: '', Icon: null }
              : state.status === 'case_recording'
                ? { text: 'Recorded · not replayed', tone: 'bg-surface-2 text-ink-2', Icon: Pin }
                : { text: state.status ?? '', tone: 'bg-surface-2 text-ink-2', Icon: null };
  return (
    <div className="flex flex-col gap-3 text-sm">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1" data-testid="output-status">
        {status.text && (
          <span className={cn('inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-[750]', status.tone)}>
            {status.Icon && <status.Icon className="size-3.5" aria-hidden />}
            {succeeded && <span className="sr-only">Succeeded: </span>}
            {status.text}
          </span>
        )}
        <span className="text-xs text-ink-3">
          {[
            dryRun ? 'Dry run' : null,
            succeeded || crewStep ? null : `${count} item${count === 1 ? '' : 's'}`,
            state.durationMs != null ? `${state.durationMs} ms` : null,
            state.costUsd != null ? `$${state.costUsd.toFixed(4)}` : null,
          ]
            .filter(Boolean)
            .join(' · ')}
        </span>
        {attempt && attempt.total > 1 && (
          <span className="flex items-center gap-1 text-xs text-ink-3" title="Your test attempts, newest last">
            Try
            <Stepper
              testId="attempt-nav"
              label="attempt"
              position={attempt.total - attempt.index}
              total={attempt.total}
              onPrevious={attempt.index < attempt.total - 1 ? attempt.onOlder : undefined}
              onNext={attempt.index > 0 ? attempt.onNewer : undefined}
              previousLabel="Older attempt"
              nextLabel="Newer attempt"
            />
          </span>
        )}
        {attempt && attempt.total === 1 && (
          <span className="sr-only" data-testid="attempt-nav">
            attempt 1 of 1
          </span>
        )}
        {nextStep && state.status === 'succeeded' && (
          <Button
            size="sm"
            variant="secondary"
            className="ml-auto"
            onClick={nextStep}
            data-testid="open-next-step"
          >
            Open {nextName ?? 'next step'}
            <ChevronRight className="size-4" aria-hidden />
          </Button>
        )}
      </div>
      {state.error && (
        <p className={`rounded-btn border ${noticeBox('error')} px-2 py-1.5 text-xs text-danger-ink`}>{state.error}</p>
      )}
      {state.status === 'failed' && onResume && (
        <Button size="sm" variant="secondary" className="self-start" onClick={onResume} data-testid="output-resume">
          <Play className="size-4" aria-hidden />
          Resume from here…
        </Button>
      )}
      {stale && <StaleRunNotice stale={stale} onTest={onTest} testing={testing} onRevert={onRevert} />}
      {changedSinceRun && (
        <p className={`rounded-btn border ${noticeBox('warn')} px-2 py-1.5 text-xs text-warn-ink`} data-testid="changed-since-run">
          ⟳ Changed since this run: this output is not what the step would produce now. Test step to see.
        </p>
      )}
      {state.status === 'case_recording' && (
        <p className="text-xs text-ink-3" data-testid="case-recording-note">
          Tests run this step now. This is the output the test case recorded; Test step to see what it produces,
          and Compare to set the two side by side.
        </p>
      )}
      {controls && state.status !== 'test_data' && (
        <div className="@container/actions flex items-center gap-1 border-y border-line py-1.5" data-testid="output-actions">
          {controls}
        </div>
      )}
      {state.status === 'test_data' ? (
        <p className="text-xs text-ink-3">What this trigger hands the next step in a test. Edit it under Data it sends.</p>
      ) : (
        <Tabs tabs={OUTPUT_TABS} labels={OUTPUT_TAB_LABEL} icons={OUTPUT_TAB_ICON} value={tab} onChange={setTab} />
      )}
      {tab === 'output' && (delta || ports.length > 0) && (
        <div className="flex flex-wrap items-center justify-between gap-2">
          {delta ? <DeltaLine delta={delta} /> : <span />}
          {ports.length > 0 && <ItemsViewSwitch value={view} onChange={setView} />}
        </div>
      )}
      {tab === 'output' &&
        (ports.length === 0 ? (
          <p className="text-sm text-ink-3">
            {crewStep
              ? 'A crew’s work is in the conversation, in the run panel below.'
              : 'This step returned nothing.'}
          </p>
        ) : (
          ports.map(([port, items]) => (
            /* Dimmed, not hidden: it is what the run recorded, not what the
               step produces now. */
            <div key={port} className={cn(stale && 'opacity-60')} data-testid={stale ? 'output-stale' : undefined}>
              {ports.length > 1 && (
                <p className="mb-1 text-xs font-[650] text-ink-2">
                  {port} · {items.length} item{items.length === 1 ? '' : 's'}
                </p>
              )}
              {view === 'table' ? (
                <ItemTable items={items as PinnedItem[]} label={`Output on ${port}`} />
              ) : view === 'json' ? (
                <JsonView value={items.map((item) => item.json)} testId="output-json" />
              ) : (
                <ItemRecords
                  items={items as PinnedItem[]}
                  label={`Output on ${port}`}
                  variant="workbench"
                  // A record's `_record` is its location badge, not a
                  // field; JSON still shows it whole.
                  hideFields={items.some((item) => recordLocation(item as PinnedItem)) ? [RECORD_KEY] : undefined}
                  describeItem={(item) => {
                    const badge = recordLocation(item);
                    return badge ? { title: 'Record', badge } : null;
                  }}
                />
              )}
            </div>
          ))
        ))}
      {tab === 'sent' &&
        (state.sent ? (
          <div className="relative">
            <CopyButton text={() => JSON.stringify(state.sent, null, 2)} />
            <pre
              className="overflow-auto whitespace-pre-wrap break-all rounded bg-surface-2 p-2 pr-9 font-mono text-xs"
              data-testid="output-sent"
            >
              {JSON.stringify(state.sent, null, 2)}
            </pre>
          </div>
        ) : (
          <p className="text-sm text-ink-3">This step reported nothing it sent.</p>
        ))}
      {tab === 'compare' && <DeltaView attempt={attempt} recording={recording ?? null} />}
      {tab === 'logs' &&
        (state.logs && state.logs.length > 0 ? (
          <pre className="overflow-auto whitespace-pre-wrap rounded bg-surface-2 p-2 font-mono text-xs">
            {state.logs.join('\n')}
          </pre>
        ) : (
          <p className="text-sm text-ink-3">No logs.</p>
        ))}
    </div>
  );
}

const showValue = (value: unknown) => {
  if (value === undefined) return '(not set)';
  const text = typeof value === 'string' ? value : JSON.stringify(value);
  return text.length > 40 ? `${text.slice(0, 40)}…` : text;
};

/** design: the run's output is on screen, but it was
 *  recorded with older settings — this step's, or a step's before it. Says
 *  exactly which fields, and offers the moves that make sense. */
function StaleRunNotice({
  stale,
  onTest,
  testing,
  onRevert,
}: {
  stale: RunChange;
  onTest?: () => void;
  testing?: boolean;
  onRevert?: () => void;
}) {
  const run = `run #${shortRunId(stale.runId)}`;
  const own = stale.fields.length > 0;
  const feeding = stale.feeding
    .map(({ id, fields }) => (fields.length > 0 ? `${id} (${fields.join(', ')})` : id))
    .join(', ');
  return (
    <div className={cn('flex flex-col gap-1.5 rounded-btn border px-2.5 py-2 text-xs', noticeBox('warn'))} data-testid="stale-run-notice">
      <p className={cn('flex items-center gap-1.5 font-[650]', noticeInk('warn'))}>
        <TriangleAlert className="size-3.5 shrink-0" aria-hidden />
        {own || !feeding ? `Output from ${run}, recorded with older settings` : `Output from ${run}: an earlier step changed`}
      </p>
      {own ? (
        <ul className="flex flex-col gap-0.5 text-ink-2" aria-label={`Changed since ${run}`}>
          {stale.fields.map((field) => (
            <li key={field.path} data-testid="stale-field">
              <span className="font-[650]">{field.path.replace(/^params\./, '')}</span>{' '}
              <span className="line-through opacity-70">{showValue(field.before)}</span> → {showValue(field.after)}
            </li>
          ))}
        </ul>
      ) : null}
      {feeding && (
        <p className="text-ink-2" data-testid="stale-feeding">
          {own ? 'An earlier step changed too: ' : 'Changed since that run: '}
          {feeding}
        </p>
      )}
      {!own && !feeding && (
        <p className="text-ink-2">This step, or one before it, changed after that run.</p>
      )}
      <p className="text-ink-3">This is what the step produced in that run, not what it produces now.</p>
      {(onTest || onRevert) && (
        <div className="flex flex-wrap items-center gap-1.5">
          {onTest && (
            <Button size="sm" onClick={onTest} disabled={testing} data-testid="stale-test-step">
              {testing ? <Loader2 className="size-4 animate-spin" aria-hidden /> : <Play className="size-4" aria-hidden />}
              Test step
            </Button>
          )}
          {onRevert && (
            <Button size="sm" variant="ghost" onClick={onRevert} data-testid="stale-revert">
              Revert to run’s settings
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

/** Names past this many collapse into "+N more". */
const DELTA_NAMES_SHOWN = 6;

/** 8.2 /  / redesign: what the step did to the fields, by name —
 *  `+Row +Title` in green, `−topic` in red. Names are what a reader checks
 *  ("did Status come through?"); the counts, and what was kept, are in the
 *  tooltip. `_record` is the record's location, not a field anyone wrote. */
function DeltaLine({ delta }: { delta: ShapeDelta }) {
  const added = delta.added.filter((name) => name !== RECORD_KEY);
  const dropped = delta.dropped.filter((name) => name !== RECORD_KEY);
  const summary = [
    `${added.length} new`,
    `${delta.passed.length} kept${delta.passed.length > 0 ? ` (${delta.passed.join(', ')})` : ''}`,
    `${dropped.length} removed`,
  ].join(' · ');
  const names = [
    ...added.map((name) => ({ name, sign: '+', tone: 'bg-good-soft text-good-ink' })),
    ...dropped.map((name) => ({ name, sign: '−', tone: 'bg-danger-soft text-danger-ink' })),
  ];
  const shown = names.slice(0, DELTA_NAMES_SHOWN);
  const more = names.length - shown.length;
  return (
    <p
      className="flex min-w-0 flex-wrap items-center gap-1"
      data-testid="shape-delta"
      aria-label={`Fields compared with the input: ${summary}`}
      title={summary}
    >
      {names.length === 0 ? (
        <span className="rounded-full bg-surface-2 px-2 py-0.5 text-xs font-[650] text-ink-3">
          Same fields as the input
        </span>
      ) : (
        shown.map(({ name, sign, tone }) => (
          <span
            key={`${sign}${name}`}
            className={cn('inline-flex max-w-[16ch] items-center rounded-full px-2 py-0.5 font-mono text-xs font-[650]', tone)}
          >
            <span className="truncate">
              {sign}
              {name}
            </span>
          </span>
        ))
      )}
      {more > 0 && <span className="text-xs font-[650] text-ink-3">+{more} more</span>}
    </p>
  );
}

/** What an unpinned step's case recorded, kept to compare. */
interface Recording {
  caseName: string;
  ports: Record<string, unknown>;
  /** The recorded settings (effective: defaults filled in). */
  config: Record<string, unknown>;
  /** The manifest's defaults, so an attempt's config compares as it ran. */
  defaults: Record<string, unknown>;
}

/** 4.4: what changed since the attempt before this one — or, for a
 *  step its case unpinned, since the recorded output. */
function DeltaView({ attempt, recording }: { attempt: AttemptNav | null; recording: Recording | null }) {
  const [against, setAgainst] = useState<'recorded' | 'previous'>('recorded');
  if (!attempt) {
    return (
      <p className="text-sm text-ink-3">
        {recording
          ? `Test the step to compare with the output recorded in “${recording.caseName}”.`
          : 'Test the step to compare attempts.'}
      </p>
    );
  }
  const { current, previous } = attempt;
  const useRecording = recording !== null && (against === 'recorded' || !previous);
  if (!previous && !recording) return <p className="text-sm text-ink-3">This is the first attempt.</p>;
  const before = useRecording
    ? { config: recording.config, ports: recording.ports, sent: {} }
    : { config: previous!.config, ports: previous!.result.ports, sent: previous!.result.sent ?? {} };
  const currentConfig = useRecording ? { ...recording.defaults, ...current.config } : current.config;
  const sections: Array<[string, DiffLine[]]> = [
    ['Config', diffValues(before.config, currentConfig)],
    ['Output', diffValues(before.ports, current.result.ports)],
    // A recording keeps no Sent: it was a pinned output, never sent.
    ...(useRecording ? [] : ([['Sent', diffValues(before.sent, current.result.sent ?? {})]] as Array<[string, DiffLine[]]>)),
    ['Shape', shapeDiff(before.ports as typeof current.result.ports, current.result.ports)],
  ];
  return (
    <div className="flex flex-col gap-3 text-xs" data-testid="attempt-delta">
      {recording && previous && (
        <SegmentedTabs
          size="sm"
          aria-label="Compare against"
          className="self-start"
          value={against}
          onChange={setAgainst}
          options={[
            { value: 'recorded', label: 'Recorded output' },
            { value: 'previous', label: 'Previous attempt' },
          ]}
        />
      )}
      <p className="text-ink-3" data-testid="delta-against">
        {useRecording
          ? `Attempt ${attempt.total - attempt.index} against the output recorded in “${recording.caseName}”`
          : `Attempt ${attempt.total - attempt.index} against attempt ${attempt.total - attempt.index - 1}`}
      </p>
      {sections.map(([title, lines]) => (
        <section key={title}>
          <h4 className="mb-1 font-[750] text-ink-2">{title}</h4>
          {lines.length === 0 ? (
            <p className="text-ink-3">No change.</p>
          ) : (
            <ul className="flex flex-col gap-0.5 font-mono">
              {lines.slice(0, 40).map((line) => (
                <li
                  key={`${line.kind}:${line.path}`}
                  className={
                    line.kind === 'added'
                      ? 'text-good-ink'
                      : line.kind === 'removed'
                        ? 'text-danger-ink'
                        : 'text-ink'
                  }
                >
                  {describeLine(line)}
                </li>
              ))}
            </ul>
          )}
        </section>
      ))}
      {attempt.onRestore && (
        <button
          type="button"
          onClick={attempt.onRestore}
          className="self-start rounded border border-line-2 px-2 py-1 font-[650] text-ink-2 hover:border-brand"
          data-testid="restore-config"
        >
          Restore this config
        </button>
      )}
    </div>
  );
}
