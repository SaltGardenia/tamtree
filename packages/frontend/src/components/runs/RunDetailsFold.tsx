/**
 * **Run details**: the seven-widget rail, folded into one strip.
 *
 * The design's argument is about competition for vertical space, not about
 * information. Everything here is worth having and none of it is what a reader
 * came for: they came to find out what the run did, and the answer to that is
 * the hero, the tiles and the workspace above. Cost, checks, version, trigger,
 * timing and links are what you consult *after* — so they sit under one
 * summary, three across, at a quarter of the height a stacked rail would take.
 *
 * The labels are questions rather than nouns — *What it cost*, *Which version
 * ran*, *Time on the clock* — because a rail of nouns (`Usage`, `Version`,
 * `Trigger`) makes the reader translate each one into the question they had.
 *
 * Two of these tiles close run-detail gaps from this side:
 * the trace deep links and the guardrail verdict now have somewhere to say what
 * they mean, rather than a bare badge in the hero and a button in a cluster.
 *
 * Everything is drawn from what the page already holds. Nothing here fetches,
 * and nothing here is invented: a tile with no answer says so in a sentence —
 * "Nothing totalled yet — the cost is written when the run ends" — which is a
 * different statement from `$0.00`.
 */

import {
  Check,
  ChevronRight,
  Clock,
  DollarSign,
  ExternalLink,
  GitBranch,
  Hourglass,
  Link2,
  ShieldCheck,
  TriangleAlert,
  type LucideIcon,
} from 'lucide-react';
import { Link } from 'react-router';

import { isTraceCheckError } from '../../lib/api/guardrails';
import { safeHref } from '../../lib/ui/safe-href';
import { cn } from '../../lib/ui/utils';
import {
  costSourceNote,
  formatTokens,
  formatRunCost,
  formatUsd,
  weakestCostSource,
  type CostSource,
} from '../../lib/ui/format';
import { runDurationLabel } from './runtree/run-detail';
import { startedByLabel } from './RunStatusBadge';
import { TrustStatusBadge, trustStatusLabel } from '../../trust/TrustStatusBadge';
import type { RunEventOut, StepOut, StudioRun } from '../../lib/api/flows';
import type { ExtensionRunTraceLink } from '../../ext/registry';
import type { RunUsage } from './run-usage';
import { Timestamp } from '../ui/timestamp';

/**
 * What each guardrail verdict *did*, in a sentence.
 *
 * `trust_status` is independent of how the run ended — a blocked run can still
 * have succeeded, because the platform substituted a refusal and the flow
 * carried on — so the sentence has to say what the checks did, never how the
 * run went. A verdict this build does not know prints its own name and no
 * sentence, rather than a reassuring guess.
 */
const TRUST_NOTE: Record<string, string> = {
  clean: 'Nothing was flagged on this run.',
  flagged: 'Something was flagged for a person to look at. The run carried on.',
  redacted: 'Sensitive content was removed before it went any further.',
  regenerated: 'A model answer was rejected, and the model was asked again.',
  escalated: 'A check handed something to a person to decide.',
  blocked: 'A guardrail blocked content on this run.',
};

export interface RunDetailsFoldProps {
  run: StudioRun;
  steps: readonly StepOut[];
  /** The run's rollup, already computed by the page (`runUsage`). */
  usage: RunUsage;
  traceLinks: readonly ExtensionRunTraceLink[];
  /** The run's trace events, when the page has them. Only they know that a
   *  check couldn't run: the server leaves such a run `clean` on purpose, so
   *  `trust_status` alone would say "All passed" over a check that never
   *  looked. Without them the cell reads as it always has. */
  events?: readonly RunEventOut[];
  className?: string;
}

export function RunDetailsFold({
  run,
  steps,
  usage,
  traceLinks,
  events,
  className,
}: RunDetailsFoldProps) {
  const checks = checkCounts(events);
  return (
    /* The design's `.more`, drawn here rather than through the shared
       `Disclosure` — this is the one fold in the product whose header the
       design specifies, and `Disclosure` has eight other callers whose header
       is the shared one. Still native `<details>`/`<summary>`, so keyboard
       operation, the state for assistive tech and find-in-page stay free and
       correct; only the summary's shape is the design's:
       chevron at the **left**, the caption right-aligned **in the same row**,
       and no icon chip in front of the words. The chip plus a title plus a
       stacked caption drew a 76px header where the design draws 47. */
    <details
      open
      /* Open by default, as the prototype has it: this is the run's own record
         and every field in it was on the page before the fold existed. A
         disclosure that starts closed *removes* information in the change that
         was supposed to reorganise it. */
      className={cn('group rounded border border-line-2 bg-surface', className)}
    >
      <summary
        className={cn(
          'flex cursor-pointer list-none items-center gap-[9px] px-[18px] py-[13px] text-base font-[650] text-ink hover:bg-hover',
          // The design's `.more[open]>summary{border-bottom:1px solid var(--line)}`
          // — a hairline only once there is something under it to divide from.
          'border-b border-transparent group-open:border-line',
          // Safari still paints the default triangle without this.
          '[&::-webkit-details-marker]:hidden',
        )}
      >
        <ChevronRight
          aria-hidden
          className="size-4 shrink-0 text-ink-3 transition-transform group-open:rotate-90"
        />
        Run details
        <span className="ml-auto text-sm font-normal text-ink-3">
          cost, checks, version, timing
        </span>
      </summary>
      {/* A container query, not a breakpoint: the shell rail and the page
          padding take ~300px of the window, so the same viewport gives a
          different number of columns depending on chrome the grid cannot see.
          `gap-px` over a line-coloured ground is what draws the hairlines
          between cells at any wrap. */}
      {/* Thresholds are the *container's* width, and were set by measuring it:
          a 900px window leaves this wrapper 604px once the 232px shell rail and
          the page padding have taken theirs, which is two comfortable columns
          and was drawing one. */}
      <div className="grid grid-cols-1 gap-px bg-line @[520px]/detail:grid-cols-2 @[860px]/detail:grid-cols-3">
        <Widget icon={DollarSign} label="What it cost" note="this run">
          {/* Keyed on metered steps, not on a zero cost and zero tokens: a
              speech or video call nobody could price has both, and is exactly
              the step this panel must not describe as costing nothing. */}
          {usage.meteredSteps === 0 &&
          usage.pinnedSteps === 0 &&
          usage.tokens > 0 &&
          (run.status === 'succeeded' || run.status === 'failed' || run.status === 'cancelled') ? (
            /* Usage rows written before they carried a `cost_source` (crew
               turns before 2026-11-06) count as no metered step, yet the run's
               tokens are real. "Spent nothing" beside them would be false. */
            <>
              <Row k="Tokens" v={formatTokens(usage.tokens)} />
              <Note>This run used tokens, but what they cost was not recorded.</Note>
            </>
          ) : usage.meteredSteps === 0 ? (
            <Note>
              {usage.reusedSteps > 0
                ? `No spend in this run: ${usage.pinnedSteps} ${usage.pinnedSteps === 1 ? 'step' : 'steps'} reused earlier outputs and did not re-run. What those outputs cost was paid by the runs that made them.`
                : usage.pinnedSteps > 0
                ? `No spend in this run: ${usage.pinnedSteps} ${usage.pinnedSteps === 1 ? 'step' : 'steps'} replayed pinned data and did not re-run. What that data cost was paid by the run it was pinned from.`
                : run.status === 'succeeded' || run.status === 'failed' || run.status === 'cancelled'
                  ? 'Nothing in this run reports usage, so it spent nothing.'
                  : 'Nothing totalled yet — the cost is written when the run ends.'}
            </Note>
          ) : (
            <>
              <Row k="Total" v={formatRunCost(usage.cost, usage, usage.source)} />
              <Row k="Tokens" v={formatTokens(usage.tokens)} />
              {modelSpend(steps).map((entry) => (
                <Row
                  key={entry.model}
                  k={entry.model}
                  mono
                  v={
                    <span title={costSourceNote(entry.source)}>
                      {formatUsd(entry.cost, entry.source)}
                    </span>
                  }
                />
              ))}
              {/* Money that is in no total on this page, or anywhere. A
                  step whose model has no price spent tokens the ladder could
                  not put a number on, and a total that quietly omits it is the
                  bug this whole fold is about. */}
              {usage.unpricedSteps > 0 && (
                <Row
                  k="Not priced"
                  v={`${usage.unpricedSteps} ${usage.unpricedSteps === 1 ? 'step' : 'steps'}`}
                />
              )}
              {usage.reusedSteps > 0 && (
                <Row
                  k="Reused, not re-run"
                  v={`${usage.reusedSteps} ${usage.reusedSteps === 1 ? 'step' : 'steps'}`}
                />
              )}
              {usage.pinnedSteps > usage.reusedSteps && (
                <Row
                  k="Pinned, not re-run"
                  v={`${usage.pinnedSteps - usage.reusedSteps} ${usage.pinnedSteps - usage.reusedSteps === 1 ? 'step' : 'steps'}`}
                />
              )}
            </>
          )}
        </Widget>

        <Widget icon={ShieldCheck} label="Safety checks" note="all items">
          <Row
            k="Result"
            v={
              checks.errored > 0 && run.trust_status === 'clean' ? (
                /* A clean run with a check that never looked is not "All
                   passed". Same pill as below, in the warning tone. */
                <span className="inline-flex h-[22px] items-center gap-[5px] rounded-full border border-current bg-warn-soft px-2 text-xs font-bold tracking-[0.04em] text-warn-ink uppercase">
                  <TriangleAlert aria-hidden strokeWidth={2.5} className="size-3.5" />
                  {checks.errored === checks.total ? 'Not checked' : 'Partly checked'}
                </span>
              ) : run.trust_status === 'clean' || !trustStatusLabel(run.trust_status) ? (
                /* The design draws this as a badge — `✓ ALL PASSED` — not as a
                   word. `TrustStatusBadge` renders nothing for `clean` and that
                   is right where it lives (a badge on every row of the runs
                   list would spend attention on the runs that need none); this
                   is the one cell in the product that is *headed* "Safety
                   checks → Result", where the answer having a shape is the
                   whole point. Same `.badge.good` treatment as
                   `RunStatusBadge`: soft fill, outlined in its own colour. */
                <span className="inline-flex h-[22px] items-center gap-[5px] rounded-full border border-current bg-good-soft px-2 text-xs font-bold tracking-[0.04em] text-good-ink uppercase">
                  <Check aria-hidden strokeWidth={2.5} className="size-3.5" />
                  {trustStatusLabel(run.trust_status) || 'All passed'}
                </span>
              ) : (
                <TrustStatusBadge status={run.trust_status} />
              )
            }
          />
          {checks.errored > 0 && run.trust_status === 'clean' ? (
            <Note>
              {checks.errored === checks.total
                ? `${countChecks(checks.errored)} couldn’t run, so this run went out unchecked.`
                : `${checks.errored} of ${countChecks(checks.total)} couldn’t run. Nothing was flagged by the rest.`}
            </Note>
          ) : (
            <>
              {TRUST_NOTE[run.trust_status] && <Note>{TRUST_NOTE[run.trust_status]}</Note>}
              {checks.errored > 0 && <Note>{countChecks(checks.errored)} couldn’t run.</Note>}
            </>
          )}
          {/* The one cause worth naming, matched on its words alone: the rest
              of `detail` is a raw exception string and never shown. */}
          {checks.noJudge && (
            <Note>
              No judge model is set.{' '}
              <Link to="/trust" className="font-semibold text-brand-ink hover:underline">
                Set a judge model
              </Link>
            </Note>
          )}
          <RailLink to="/trust">See what the checks do →</RailLink>
        </Widget>

        <Widget icon={GitBranch} label="Which version ran" note="at run time">
          <Row k="Version" v={run.flow_version === 0 ? 'Draft' : `v${run.flow_version}`} />
          {/* Both notes name the same risk from opposite sides: what you are
              reading is the workflow that ran, and the one you would edit is
              somewhere else. The draft note used to double as an apology for
              the missing run map — the page could not fetch what a test run
              executed, so it drew no map and said so here, two screens below
              the section that had quietly changed shape. The map draws for a
              draft run now (`GET /api/runs/{id}/definition`), so this is back
              to being one fact about one run. */}
          <Note>
            {run.flow_version === 0
              ? 'A test run of the draft. Everything here is the draft as it stood at the time — the draft itself has probably moved on.'
              : 'A published version. The draft may have changed since this ran.'}
          </Note>
          {/* `?history=` is the same kind of link as `?node=`: a URL that opens
              the editor on the thing being talked about, and survives being
              sent to whoever owns the workflow. */}
          {!run.generated_flow && (
            <RailLink to={`/flows/${run.flow_id}/edit?history=1`}>See version history →</RailLink>
          )}
        </Widget>

        <Widget icon={Clock} label="What started it">
          <Row k="Trigger" v={startedByLabel(run)} />
          <Row k="At" v={<Timestamp iso={run.created_at} />} />
        </Widget>

        <Widget icon={Hourglass} label="Time on the clock" note="wall clock">
          <Timing run={run} />
        </Widget>

        <Widget icon={Link2} label="Related">
          {!run.generated_flow && (
            <RailLink to={`/flows/${run.flow_id}/edit?run=${run.id}`}>
              The “{run.flow_name}” workflow →
            </RailLink>
          )}
          {traceLinks.length > 0 ? (
            traceLinks.map((link) => (
              /* The URL is built from an operator's connector preset — scheme-checked
                 all the same, and a link that fails the check renders as text. */
              <a
                key={link.id}
                href={safeHref(link.url) ?? undefined}
                target="_blank"
                rel="noreferrer noopener"
                className="flex items-center gap-1 text-sm font-semibold text-brand-ink hover:underline"
              >
                Detailed trace in {link.name}
                <ExternalLink className="size-3.5" aria-hidden />
              </a>
            ))
          ) : (
            /* The list is empty because this workspace exports
               nowhere addressable, which is the common case and not a fault —
               so it says which, rather than leaving a gap the reader has to
               interpret. */
            <Note>No trace platform is connected to this workspace.</Note>
          )}
        </Widget>
      </div>
    </details>
  );
}

/**
 * Where the run's wall clock actually went — waiting for a worker, then
 * working.
 *
 * Worth its own tile because the two are different problems with different
 * fixes: a run that took four seconds of which three were queueing is a
 * capacity question, and one that spent them all inside a step is a workflow
 * question. `created_at → started_at` is the wait; `started_at → completed_at`
 * is the work. A run that has not started has neither, and says so.
 */
function Timing({ run }: { run: StudioRun }) {
  const start = run.started_at ? Date.parse(run.started_at) : null;
  const end = run.completed_at ? Date.parse(run.completed_at) : null;
  const queuedMs = start === null ? null : start - Date.parse(run.created_at);
  const workingMs = start === null || end === null ? null : end - start;

  if (queuedMs === null) return <Note>It has not started yet — nothing has been spent.</Note>;

  const total = queuedMs + (workingMs ?? 0);
  const queuedPct = total > 0 ? Math.round((queuedMs / total) * 100) : 0;
  return (
    <>
      {/* `runDurationLabel`, not `formatDuration`: a 30 ms wait printed as
          "0.0 s" beside a meter showing 14% reads as a contradiction. Below a
          tenth of a second the step scale is the honest one, which is the same
          reason that function exists. */}
      <Row k="Waiting to start" v={runDurationLabel(queuedMs)} />
      <Row
        k="Actually working"
        v={workingMs === null ? 'still going' : runDurationLabel(workingMs)}
      />
      {workingMs !== null && total > 0 && (
        <>
          <div
            className="mt-1 h-1.5 overflow-hidden rounded-full bg-surface-2"
            role="presentation"
          >
            <div className="h-full rounded-full bg-line-strong" style={{ width: `${queuedPct}%` }} />
          </div>
          {/* Only where it is a fact worth acting on. "0% was spent queued" is
              a sentence about nothing. */}
          {queuedPct > 0 && (
            <Note>{queuedPct}% of the time was spent waiting, before any work began.</Note>
          )}
        </>
      )}
    </>
  );
}

const NO_JUDGE = 'no guardrail judge model configured';

/** How many of the run's guardrail checks ran, and how many couldn't. */
/** Exported so the hero reads the same counts this widget prints. */
export function checkCounts(events: readonly RunEventOut[] | undefined): {
  total: number;
  errored: number;
  noJudge: boolean;
} {
  let total = 0;
  let errored = 0;
  let noJudge = false;
  for (const event of events ?? []) {
    if (event.event !== 'guardrail') continue;
    total += 1;
    if (!isTraceCheckError(event.payload)) continue;
    errored += 1;
    if (typeof event.payload.detail === 'string' && event.payload.detail.includes(NO_JUDGE)) {
      noJudge = true;
    }
  }
  return { total, errored, noJudge };
}

function countChecks(n: number): string {
  return n === 1 ? '1 check' : `${n} checks`;
}

interface ModelSpend {
  model: string;
  cost: number;
  source: CostSource;
}

/** What each model cost across the run, biggest first — the breakdown a total
 *  cannot give. Steps that called no model contribute nothing.
 *
 *  A model whose calls could not be priced still gets a line: it is the
 *  one place the reader can see *which* model is missing a price, and it is
 *  what makes the "add a price" affordance actionable rather than a scold. */
function modelSpend(steps: readonly StepOut[]): ModelSpend[] {
  const byModel = new Map<string, { cost: number; sources: CostSource[] }>();
  for (const step of steps) {
    if (!step.model) continue;
    if (step.cost_usd === 0 && step.cost_source !== 'unpriced') continue;
    const entry = byModel.get(step.model) ?? { cost: 0, sources: [] };
    entry.cost += step.cost_usd ?? 0;
    entry.sources.push(step.cost_source);
    byModel.set(step.model, entry);
  }
  return [...byModel.entries()]
    .map(([model, { cost, sources }]) => ({
      model,
      cost,
      source: weakestCostSource(sources),
    }))
    .sort((a, b) => b.cost - a.cost);
}

function Widget({
  icon: Icon,
  label,
  note,
  children,
}: {
  icon: LucideIcon;
  label: string;
  note?: string;
  children: React.ReactNode;
}) {
  return (
    /* `.rw{padding:15px 18px}` and `.rw-h{gap:7px;margin-bottom:9px}`. */
    <div className="flex flex-col gap-1 bg-surface px-[18px] py-[15px]">
      <div className="mb-[9px] flex items-center gap-[7px]">
        <Icon className="size-4 shrink-0 text-ink-3" aria-hidden />
        {/* `.rw-h .lab` — 11px at **700** on `.06em`, in `--ink-3`. It had been
            600 on Tailwind's `tracking-wide` (.025em) in `--ink-2`: a heading
            one ink step too dark for the values it labels, which is what made
            each cell read as two competing lines. */}
        <span className="text-xs font-bold tracking-[0.06em] text-ink-3 uppercase">{label}</span>
        {note && <span className="ml-auto text-xs text-ink-3">{note}</span>}
      </div>
      {children}
    </div>
  );
}

function Row({ k, v, mono }: { k: string; v: React.ReactNode; mono?: boolean }) {
  return (
    /* `.rs{padding:3px 0}` — the design's rows breathe; they had been flush. */
    <div className="flex items-baseline justify-between gap-3 py-[3px] text-sm">
      <span className={cn('truncate text-ink-3', mono && 'font-mono text-xs')}>{k}</span>
      <span className="shrink-0 font-semibold text-ink tabular-nums">{v}</span>
    </div>
  );
}

function Note({ children }: { children: React.ReactNode }) {
  return <p className="mt-0.5 text-xs text-ink-3">{children}</p>;
}

function RailLink({ to, children }: { to: string; children: React.ReactNode }) {
  return (
    <Link to={to} className="mt-1 truncate text-sm font-semibold text-brand-ink hover:underline">
      {children}
    </Link>
  );
}
