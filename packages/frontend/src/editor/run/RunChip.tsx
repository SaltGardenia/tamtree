/**
 * The header's run readout — and, now, **the editor's attribution for
 * whichever run it is showing**.
 *
 * It used to describe only the run this browser session started, because that
 * was the only run the editor could name. Now any run can be pinned (`?run=`),
 * and the drawer that would otherwise say which one can be collapsed while the
 * canvas stays painted — so the toolbar has to carry it. That makes this the
 * one place on screen that always answers "which execution am I looking at":
 *
 * `#<short id> · Failed · Manual test · 3h ago` — plus a `Latest` tag when it
 * is the flow's newest run, and, in the menu, the way to the run page and the
 * way back to build mode.
 *
 * The rail keeps carrying only bounded facts: elapsed time, step count, the
 * error message and the actions live in the menu, so a long failure message
 * cannot shove Save / Publish off the bar. Since the toolbar diet the rest of
 * that sentence is off the bar too: at rest the chip is the status glyph and
 * `#<short id>`, and the words are its tooltip, menu header and accessible
 * text.
 *
 * While a run is in flight the chip stays a live ticker (`#<short id> · 12s ·
 * 3 of 5 steps`) — that number is the one thing worth watching, and there is
 * nothing extra to hide.
 */

import { ChevronDown, ExternalLink, Eye, FlaskConical, Pencil, RotateCw, ShieldCheck, X } from 'lucide-react';
import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router';

import { startedByLabel } from '../../components/runs/RunStatusBadge';
import { RUN_STATUS_ICON, RUN_STATUS_WORD, runStatusTone } from '../../components/runs/run-status';
import { Button, Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger, Tooltip } from '../../components/ui';
import type { StudioRun } from '../../lib/api/flows';
import { cn } from '../../lib/ui/utils';
import { formatRelativeTime } from './last-run';
import { formatElapsed, runSummary } from './run-progress';
import type { RunProgress } from './run';
import { runChipTag } from './run-mode';
import { shortRunId } from './use-editor-run';

/* The tones, the glyphs and the words all come from `components/runs/run-status`
   now. This file kept three tables of its own — `CHIP`, `HEADLINE_INK` and an
   `ICON` map drawn from a *different* lucide set than the badge's — so the same
   run wore a a circled check here and a bare one on the page beside it, and a
   `queued` chip sat on `bg-surface-2` where the badge painted `bg-neutral-soft`.
   The words were unified for exactly this reason; everything else about
   a status went on being re-typed. */
/**
 * The run's status and its headline in the chip's words. Exported for the
 * toolbar's mode chip, which stands in for this chip once a run on a run's
 * data has settled (toolbar-modes `showRunChip`) and must say the same thing.
 */
export function runChipStatus(
  progress: RunProgress | null,
  run: StudioRun | null,
  now: number,
): { status: string; summary: ReturnType<typeof runSummary> | null; headline: string } {
  const status: string = progress?.status ?? run?.status ?? 'failed';
  const summary = progress ? runSummary(progress, progress.totalSteps, progress.startedAt, now) : null;
  // `runSummary` is the richer answer where it exists — "Failed at \"enrich\""
  // rather than "Failed" — so the record's plain word is the fallback, not the
  // other way round.
  // With neither, the POST was refused and no run exists ("No runs yet" in
  // the drawer agrees), so this is not a run that failed — it never started.
  const headline =
    summary?.headline ?? (run ? (RUN_STATUS_WORD[status] ?? status) : "Couldn't start");
  return { status, summary, headline };
}

export interface RunChipProps {
  /** The live run — handed in only while it *is* the pinned one, so the ticker
   *  can never describe an execution the canvas is not showing. */
  progress?: RunProgress | null;
  /** The flow's side-effecting steps, so the tag can say what
   *  sent as well as what stayed dry. Absent: the tag counts dry runs only. */
  sending?: readonly string[];
  /**
   * The pinned run's record. This is what lets the chip name a run this
   * session did not start — one opened from a link, or picked out of the run
   * list — including its trigger and when it went.
   */
  run?: StudioRun | null;
  /** The pinned run is the flow's newest. Worth a tag because it answers
   *  the question a reader of an *older* run is about to ask. */
  isLatest?: boolean;
  /** Stop showing this run — back to build mode. Omitted where there is
   *  nothing pinned to clear. */
  onClear?: () => void;
  /** POST …/test-run itself failed, so there is no run to summarise. */
  triggerError?: string | null;
  /** Run view modes: the run is being *viewed*, on the definition that
   *  ran — named here (`v7`, `draft`; empty while it loads). The chip then
   *  reads `#<short id> · v7 · Done · … · Read-only`, so nothing on the bar
   *  suggests the run can be edited or saved. */
  readOnlyVersion?: string;
  /** Viewing → editing the draft with this run's data. */
  onEditWithData?: () => void;
  /** Drawing the draft with this run's data → back to the run as it ran. */
  onViewAsRan?: () => void;
  /** Start a run of the *draft* on this run's data. There is no running a
   *  past definition again; the label says which one runs. */
  onRerun?: () => void;
  /** Save this finished run as a test case. Omitted while it runs. */
  onSaveAsCase?: () => void;
}

/**
 * How far along, as a length rather than a fraction to divide.
 *
 * It advances by **completed steps** and never by elapsed time — the rule
 * `run-progress.ts` exists to enforce — so on a failed run it stops exactly
 * where the run stopped, which is itself the information.
 *
 * `currentColor` throughout: the chip is already coloured by status, and a bar
 * with a palette of its own would be a second, quieter opinion about how the
 * run went. `aria-hidden` because the count it draws is printed in words
 * beside it — the canvas hairline (`RunProgressBar`) is the one element that
 * carries the `progressbar` role, and two of them would have a screen reader
 * announce the same run twice.
 */
function ChipProgress({ fraction, className }: { fraction: number; className?: string }) {
  return (
    <span
      aria-hidden
      className={cn(
        'absolute inset-x-0 bottom-0 h-[2px] overflow-hidden bg-[color-mix(in_srgb,currentColor_16%,transparent)]',
        className,
      )}
    >
      <span
        className="block h-full bg-current opacity-70 transition-[width] duration-moderate ease-standard"
        style={{ width: `${Math.round(fraction * 100)}%` }}
      />
    </span>
  );
}

export function RunChip({
  progress,
  sending,
  run,
  isLatest,
  onClear,
  triggerError,
  readOnlyVersion,
  onEditWithData,
  onViewAsRan,
  onRerun,
  onSaveAsCase,
}: RunChipProps) {
  const navigate = useNavigate();
  const running = progress?.status === 'running';
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    if (!running) return;
    // One second is the resolution the label is formatted at, so anything
    // faster is work nobody can see.
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [running]);

  if (!progress && !run && !triggerError) return null;

  /* The stream when there is one — it is ahead of any fetch — and the record
     otherwise. `failed` is the last resort, and it is reached only by a
     trigger error, where the POST itself is what failed. */
  const { status, summary, headline } = runChipStatus(progress ?? null, run ?? null, now);
  /* A pinned past run has no stream, so its reason comes off the record. */
  const recordError = typeof run?.error?.message === 'string' ? run.error.message : null;
  const error = progress?.error ?? triggerError ?? recordError;
  const Icon = RUN_STATUS_ICON[status] ?? RUN_STATUS_ICON.idle;
  const tone = runStatusTone(status).soft;
  const runId = progress?.runId ?? run?.id ?? null;
  const label = runId ? `#${shortRunId(runId)}` : null;
  /* Who started it and when — only the record can say, so a session run shows
     it as soon as its record lands and not before. `created_at`, not
     `started_at`: a queued run has not started, and "queued 3h ago" is the
     fact a reader of one wants. */
  const attribution = run ? `${startedByLabel(run)} · ${formatRelativeTime(run.created_at, now)}` : null;

  /* The stream has been gone long enough to say so (10s — `useRunStream`
     debounces it). Everything on screen is now the last thing we were told
     rather than the current state of the run, and this is the only place that
     difference can be stated. The run itself is unaffected — it is our view
     that stopped, which is why this is not a run status and the copy says
     "Reconnecting" rather than anything about the run having stopped. */
  const lost = status === 'running' && progress?.connection === 'lost';

  /* Step Workbench: how many steps of this run ran as dry runs. Said on
     the chip because the run's own status cannot: a dry run that "succeeded"
     sent nothing, and one that failed may have failed *because* of it. */
  const dryRuns = Object.values(progress?.nodes ?? {}).filter((node) => node.dryRun).length;
  // `Dry run`, `2 sent · 1 dry`, or nothing for an all-live run.
  const tagText = sending ? runChipTag(progress, sending) : dryRuns > 0 ? 'Dry run' : null;
  const dryRunTag = tagText ? (
    <span
      title={`${dryRuns} ${dryRuns === 1 ? 'step' : 'steps'} ran as a dry run and sent nothing`}
      data-testid="run-chip-dry-run"
      className="inline-flex shrink-0 items-center gap-1 rounded-full bg-dry-run-soft px-1.5 text-xs font-semibold text-dry-run-ink"
    >
      <ShieldCheck className="tamtree-dry-run-glow h-3 w-3 text-dry-run" aria-hidden />
      {tagText}
    </span>
  ) : null;

  if (status === 'running' && summary) {
    return (
      <span
        role="status"
        title={
          lost
            ? 'The live connection dropped. This is the last progress we received — the run itself is still going.'
            : undefined
        }
        className={cn(
          'relative inline-flex h-7 shrink-0 items-center gap-1 overflow-hidden rounded-btn border border-line-2 px-2 text-sm font-semibold tabular-nums',
          lost ? 'bg-warn-soft text-warn-ink' : tone,
        )}
      >
        {/* The spinner stops. A spinning icon over a frozen number is the
            precise shape of "stale state shown as current". */}
        <Icon className={cn('h-3.5 w-3.5', !lost && 'animate-spin')} aria-hidden />
        {/* Even mid-run the chip names the execution. It is the same
            sentence at rest and in flight — "which run" is not a question that
            waits for the run to end. */}
        {label && <span className="font-semibold">{`${label} · `}</span>}
        {lost ? `Reconnecting · ${summary.label}` : summary.label}
        {dryRunTag}
        <ChipProgress fraction={summary.fraction} />
      </span>
    );
  }

  const detailsTo = runId ? `/runs/${runId}` : null;
  const hasActions = Boolean(onEditWithData || onViewAsRan || onRerun || onSaveAsCase);

  /* Toolbar diet (option B): at rest the bar shows the status glyph and the
     id — the tone already says how it went — and the sentence (`Failed ·
     Manual test · 3h ago · Latest`) is the chip's tooltip, its menu header,
     and its text to a screen reader. With no id (a run that never started)
     the headline stays visible: it is then the only thing to say. */
  const facts = [attribution, isLatest ? 'Latest' : null].filter(Boolean).join(' · ');
  /* The menu's second line adds the run's own measures — the stream's when
     there is one (`14s · 3 of 5 steps`), else what the record holds: how long
     it took and how many steps ran. */
  const recordMeasures =
    !summary && run
      ? [
          run.started_at && run.completed_at
            ? formatElapsed(Date.parse(run.completed_at) - Date.parse(run.started_at))
            : null,
          run.step_count > 0 ? `${run.step_count} ${run.step_count === 1 ? 'step' : 'steps'}` : null,
        ]
      : [];
  const menuFacts = [facts, summary?.detail, ...recordMeasures].filter(Boolean).join(' · ');
  const sentence = [headline, facts].filter(Boolean).join(' · ');

  return (
    <div className="flex shrink-0 items-center">
      <Tooltip content={label ? `${label} · ${sentence}` : sentence}>
        <span
          role="status"
          className={cn(
            'inline-flex h-7 max-w-[32ch] items-center gap-1 overflow-hidden rounded-btn rounded-r-none border border-line-2 px-2 text-sm font-semibold',
            tone,
          )}
        >
          <Icon className="h-3.5 w-3.5 shrink-0" aria-hidden />
          {label && <span className="shrink-0 tabular-nums">{label}</span>}
          {readOnlyVersion && <span className="shrink-0">{` · ${readOnlyVersion} ·`}</span>}
          {readOnlyVersion !== undefined && (
            <span className="ml-0.5 shrink-0 rounded-full bg-surface px-1.5 text-xs font-semibold text-ink-3">
              Read-only
            </span>
          )}
          {label ? (
            <span className="sr-only">{` · ${sentence}`}</span>
          ) : (
            /* Truncated rather than allowed to grow: a trigger error can say
               anything at all. */
            <span className="min-w-[4ch] truncate">{headline}</span>
          )}
          {dryRunTag}
        </span>
      </Tooltip>
      <Menu>
        <Tooltip content={'Run details'}>
          <MenuTrigger asChild>
            <Button
              variant="secondary"
              size="sm"
              aria-label="Run details"
              className={cn('-ml-px rounded-l-none px-1.5', tone)}
            >
              <ChevronDown className="h-3.5 w-3.5" aria-hidden />
            </Button>
          </MenuTrigger>
        </Tooltip>
        <MenuContent className="min-w-[240px]" align="end">
          {/* The header is the chip's whole sentence, in three lines: which run
              and how it ended; who, when, how long and how far; and why, in
              the danger ink — the one line that should catch the eye. The
              status word carries the outcome, so the title is plain ink. */}
          <div className="max-w-[320px] px-4 py-2.5">
            <div className="text-sm font-semibold text-ink">
              {label ? `${label} · ${headline}` : headline}
            </div>
            {/* Who started it, when, and whether it is the newest — the
                question a reader of an older run is about to ask — then the
                run's own measures. */}
            {menuFacts && (
              <p className="mt-0.5 text-xs leading-snug text-ink-3 tabular-nums">{menuFacts}</p>
            )}
            {error && (
              <p className="mt-1 text-xs leading-snug text-danger-ink">{error}</p>
            )}
          </div>
          {/* Doing something with the run, then reading it elsewhere; stopping
              is set apart below. Moving between the run as it ran and the
              draft on its data is the canvas mode strip's switch, which sits in
              view whenever a run is pinned. */}
          {(hasActions || detailsTo) && <MenuSeparator />}
          {onRerun && (
            <MenuItem icon={<RotateCw className="h-4 w-4" aria-hidden />} onSelect={onRerun}>
              Rerun
            </MenuItem>
          )}
          {onSaveAsCase && (
            <MenuItem icon={<FlaskConical className="h-4 w-4" aria-hidden />} onSelect={onSaveAsCase}>
              Save as test case
            </MenuItem>
          )}
          {onEditWithData && (
            <MenuItem icon={<Pencil className="h-4 w-4" aria-hidden />} onSelect={onEditWithData}>
              Edit the draft with this data
            </MenuItem>
          )}
          {onViewAsRan && (
            <MenuItem icon={<Eye className="h-4 w-4" aria-hidden />} onSelect={onViewAsRan}>
              View this run as it ran
            </MenuItem>
          )}
          {detailsTo && (
            <MenuItem
              icon={<ExternalLink className="h-4 w-4" aria-hidden />}
              onSelect={() => navigate(detailsTo)}
            >
              Open run page
            </MenuItem>
          )}
          {/* The way back to build mode — set apart and quieter, since it
              ends the looking rather than continuing it. */}
          {onClear && (
            <>
              <MenuSeparator />
              <MenuItem icon={<X className="h-4 w-4" />} onSelect={onClear} className="text-ink-3">
                Clear run
              </MenuItem>
            </>
          )}
        </MenuContent>
      </Menu>
    </div>
  );
}

