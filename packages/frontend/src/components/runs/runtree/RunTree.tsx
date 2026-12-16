/**
 * The run, drawn as the tree it actually is. Written for the drawer,
 * shared with `/runs/:id` since.
 *
 * The flat step list this replaces did not so much hide a run's nesting as lie
 * about it: a sub-flow's twelve steps sat inline between the step that invoked
 * them and the one after, and a loop's four hundred passes read as four hundred
 * siblings of the parent flow. Indentation is the fix, and everything else here
 * follows from making indentation readable at 366px.
 *
 * Row anatomy, left to right:
 * `[twisty] [status] [name / description] [SUB-FLOW|LOOP] [n items] … [duration]`
 *
 * - **The name is the workflow's word for the step, not its id**, and
 *   only where a caller could say so — see `nodeName` and `describe`. The id is
 *   not thrown away; it moves to the row's `title`.
 * - **The description is a second line, and opt-in** (`subtitles`): see the
 *   prop's own note for why the drawer does not take it.
 * - **The twisty is hidden, not absent, on a leaf.** Labels that shift left by
 *   14px depending on whether a step happened to have children make the tree
 *   impossible to scan down.
 * - **No step-type text.** The type is already on the canvas tile and in the
 *   panel header; a third printing is what makes a narrow tree read as clutter.
 * - **The item count appears only on success** (`run-detail.ts`) — a running
 *   row's count is half a number about to change.
 * - **Status is a shape and a colour, and a word wherever there is room**
 *   (WCAG 1.4.1): the dot carries a glyph, and the row's title attribute names
 *   the status for a mouse, and the expanded columns print it outright.
 *
 * Keyboard is `role="tree"`'s standard contract — `↑↓` move, `→` expands or
 * descends, `←` collapses or climbs, `Enter`/`Space` selects — with real DOM
 * focus moving between rows, which is what makes the scroller follow along for
 * free. The twisty is a `<span>`, not a `<button>`: a focusable control inside
 * every treeitem doubles the tab stops and gives a screen reader two things per
 * row to announce, and the keyboard already has `→`/`←` for the same job.
 */

import { ChevronDown, Search } from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef } from 'react';

import { Button, Input } from '../../ui';
import { cn } from '../../../lib/ui/utils';
import { runStatusTone } from '../run-status';
import { RunStatusMark } from '../run-status-mark';
import {
  PaneStrip,
  STEP_ROW,
  STEP_ROW_ASIDE,
  STEP_ROW_MARK_PX,
  STEP_ROW_SELECTED,
  stepRowName,
} from '../StepRow';
import {
  clockTime,
  durationLabel,
  isWaitingRow,
  itemFlow,
  rowItemLabel,
  skippedReason,
  statusWord,
  type RunOverallStatus,
} from './run-detail';
import { nodeName, type RunNode } from './run-tree';
import type { VisibleRow } from './tree-state';

/** One nesting level, in px. Small on purpose: at 15px a four-deep loop still
 *  fits inside a 366px tree with its label intact, and the guide line does the
 *  work a bigger indent would. */
const INDENT_PX = 15;
/** Where a row's content starts before indenting. */
const GUTTER_PX = 10;
/** Half the twisty, so the guide line runs *through* the parent's twisty rather
 *  than beside it. */
const TWISTY_CENTRE_PX = 7;

export interface RunTreeProps {
  rows: VisibleRow[];
  /** The row the detail pane is answering about. */
  focusedId: string | null;
  onSelect: (node: RunNode) => void;
  onToggle: (node: RunNode) => void;
  onSetExpanded: (node: RunNode, expanded: boolean) => void;
  onShowMore: (node: RunNode) => void;
  errorsOnly: boolean;
  onErrorsOnlyChange: (value: boolean) => void;
  onToggleAll: () => void;
  allCollapsed: boolean;
  /**
   * Give the tree a search box.
   *
   * Opt-in for the same reason `subtitles` is, and it is the same caller who
   * says yes: the toolbar is one 26px strip, and a box wide enough to type a
   * step id into leaves the 366px drawer no room for the filter and the
   * collapse control beside it. `/runs/:id` gives the tree 38% of a page column
   * and has the row to spare. The drawer opts in by passing three props if a
   * long run in a dock ever proves the harder case.
   */
  searchable?: boolean;
  /** What is in that box. Owned by the caller, because the rows it filters are
   *  built there — see `useRunTree`. */
  query?: string;
  onQueryChange?: (value: string) => void;
  runFinished: boolean;
  /** The step an approval gate has this run parked on. Its row says it is
   *  waiting rather than running, which is what the engine's own row cannot. */
  waitingStepId?: string | null;
  /**
   * The run's own status, for the **root row only**. The tree rolls a group's
   * status up from its children, which is the right answer for a sub-flow and
   * the wrong one for the run: no row is ever `awaiting_human` and none is ever
   * `cancelled`, so a rollup calls a parked run *running* and a stopped one
   * *done*. Seen in a browser with the pane's header saying "Waiting for you"
   * two inches from a root row saying "Running".
   */
  runStatus?: RunOverallStatus;
  /**
   * Print the status, item counts and start time as columns.
   *
   * **Renamed from `wide`, and the rename is the point.** `wide` had come to
   * gate two unrelated things — these four columns, *and* a type scale — so a
   * caller asking for the columns silently got a different sized row, and the
   * one row could not exist while a prop meant both. `columns` is content:
   * which facts the row prints. It may not touch type size or row height
   * again, and neither may `subtitles`.
   */
  columns?: boolean;
  /**
   * Give every row a second line — its one-line description, or its
   * status where it has none.
   *
   * Content, like `columns`, and for the same reason: a caller who wants the
   * description must not be choosing a density by saying so.
   *
   * Off is the *shorter* row, never a smaller one. The docked drawer takes it
   * off (2026-08-23, owner) because 229px of body at the design's two-line row
   * is four steps, where the one-line row shows about six — and the canvas
   * beside it is already naming every node, so the line it loses is the line it
   * needs least. Expanded and `/runs/:id` both take it: neither has a canvas to
   * lean on.
   */
  subtitles?: boolean;
  /** The strip's caption, left of the filters: what this pane lists. */
  caption?: React.ReactNode;
}

/**
 * `scrollIntoView({ block: 'nearest' })`, scoped to one scroller.
 *
 * The native call is right about *what* to do and wrong about *where*: it
 * scrolls every scrollable ancestor, so a tree living in a page scrolls the
 * page. This does the same arithmetic against a single element and touches
 * nothing above it.
 */
function revealWithin(scroller: HTMLElement | null, row: HTMLElement | null | undefined): void {
  if (!scroller || !row) return;
  const view = scroller.getBoundingClientRect();
  const box = row.getBoundingClientRect();
  if (box.top < view.top) scroller.scrollTop -= view.top - box.top;
  else if (box.bottom > view.bottom) scroller.scrollTop += box.bottom - view.bottom;
}

export function RunTree({
  rows,
  focusedId,
  onSelect,
  onToggle,
  onSetExpanded,
  onShowMore,
  errorsOnly,
  onErrorsOnlyChange,
  onToggleAll,
  allCollapsed,
  searchable = false,
  query = '',
  onQueryChange,
  runFinished,
  waitingStepId = null,
  caption,
  runStatus,
  columns = false,
  subtitles = false,
}: RunTreeProps) {
  const scroller = useRef<HTMLDivElement>(null);

  /*
   * Which row carries the tree's single tab stop.
   *
   * Normally the focused one — but a filter can hide it, and **search hides it
   * almost every time**: the first keystroke narrows the tree to rows that are
   * usually not the row the pane is answering about. With `tabIndex` keyed on
   * focus alone, every row was then `-1` and the tree fell out of the tab order
   * entirely, leaving a keyboard reader with a search box and no way into the
   * results. The first drawn row takes the stop instead — the same fallback a
   * roving-tabindex widget makes when nothing is selected yet.
   */
  const tabStop = useMemo(() => {
    const index = rows.findIndex((row) => row.kind === 'node' && row.node.id === focusedId);
    return index === -1 ? 0 : index;
  }, [rows, focusedId]);

  /* The focused row is scrolled back into view when it changes from *outside*
     the tree — a canvas click, or auto-expand landing on a failure six rows
     below the fold. Selecting a row with the keyboard focuses the element,
     which the browser scrolls to on its own; this covers the case where nothing
     was focused here at all. */
  useEffect(() => {
    if (!focusedId) return;
    const row = scroller.current?.querySelector<HTMLElement>(`[data-row-id="${cssEscape(focusedId)}"]`);
    revealWithin(scroller.current, row);
  }, [focusedId, rows]);

  const move = useCallback((index: number, delta: number) => {
    const target = scroller.current?.querySelectorAll<HTMLElement>('[data-row-id]')[index + delta];
    /* `preventScroll`, then scroll the tree ourselves. Both halves matter on a
       page: focusing an element and `scrollIntoView` each walk *every*
       scrollable ancestor, and on `/runs/:id` the outermost one is the document.
       Picking a step would scroll the page out from under the reader — which is
       the one thing the split workspace exists to stop. In the drawer this
       was invisible, because nothing behind a fixed panel scrolls. */
    target?.focus({ preventScroll: true });
    revealWithin(scroller.current, target ?? null);
  }, []);

  const onKeyDown = useCallback(
    (event: React.KeyboardEvent, row: VisibleRow, index: number) => {
      switch (event.key) {
        case 'ArrowDown':
          event.preventDefault();
          move(index, 1);
          return;
        case 'ArrowUp':
          event.preventDefault();
          move(index, -1);
          return;
        case 'ArrowRight':
          event.preventDefault();
          if (row.kind !== 'node') return;
          // Open a closed group; on an already-open one, descend to its first
          // child — the same two-step `→` every file tree has.
          if (row.expandable && !row.expanded) onSetExpanded(row.node, true);
          else if (row.expandable) move(index, 1);
          return;
        case 'ArrowLeft':
          event.preventDefault();
          if (row.kind !== 'node') return;
          if (row.expandable && row.expanded) onSetExpanded(row.node, false);
          else move(index, -1); // climb: the parent is the row above at this depth
          return;
        case 'Enter':
        case ' ':
          event.preventDefault();
          if (row.kind === 'more') onShowMore(row.parent);
          else onSelect(row.node);
          return;
        default:
      }
    },
    [move, onSelect, onSetExpanded, onShowMore],
  );

  return (
    <div className="flex min-h-0 min-w-0 flex-col">
      {searchable && (
        /* Its own row, above the filters rather than beside them. A search box
           sharing a 26px strip with two buttons is a search box you cannot read
           what you typed into — and this is the control a forty-step run is
           navigated with, so it gets the width. */
        <div className="shrink-0 border-b border-line px-3 py-1.5">
          <div className="relative">
            <Search
              className="pointer-events-none absolute top-1/2 left-2 h-3.5 w-3.5 -translate-y-1/2 text-ink-3"
              aria-hidden
            />
            <Input
              type="search"
              value={query}
              onChange={(event) => onQueryChange?.(event.target.value)}
              placeholder="Find a step…"
              aria-label="Find a step"
              className="h-7 py-0 pl-7 text-sm"
            />
          </div>
        </div>
      )}
      {/* The filters, in the strip every run view's left pane shares
          (`PaneStrip`). **Problems only**, not *Errors only*: the reader's word
          for it, on both surfaces. In the strip, not behind a menu: on a failed
          run it is the first thing anyone reaches for. */}
      <PaneStrip caption={caption}>
        <Button
          variant="ghost"
          size="sm"
          aria-pressed={errorsOnly}
          onClick={() => onErrorsOnlyChange(!errorsOnly)}
          className={cn(errorsOnly && 'bg-danger-soft text-danger-ink hover:bg-danger-soft')}
        >
          Problems only
        </Button>
        <Button variant="ghost" size="sm" onClick={onToggleAll}>
          {allCollapsed ? 'Expand all' : 'Collapse all'}
        </Button>
      </PaneStrip>

      {columns && (
        <div className="flex h-[26px] shrink-0 items-center border-b border-line bg-nested pr-3 pl-2.5 text-xs font-bold tracking-[0.05em] text-ink-3 uppercase">
          <span className="flex-1">Step</span>
          <span className="w-[88px]">Status</span>
          <span className="w-[104px]">Items in → out</span>
          <span className="w-[74px]">Duration</span>
          {/* The fourth column, and the one the other three cannot answer:
              *when*. Duration says a step took 4s; only a start time says
              which 4s — which is how a run gets lined up against a log, an
              incident, or the step that was supposedly running beside it. */}
          <span className="w-[92px]">Started</span>
        </div>
      )}

      <div
        ref={scroller}
        role="tree"
        aria-label="Execution tree"
        className="min-h-0 flex-1 overflow-auto py-1"
      >
        {/*
          * **One row is the empty state here, not zero rows.** `visibleRows`
          * always draws the run root — a filter that can blank the tree
          * entirely reads as a broken tree — so `rows.length === 0` happens
          * only where there is no tree at all. Testing for it was the whole
          * condition until a browser showed what that means: turn on
          * *Problems only* over a run that failed nowhere and the five steps
          * vanish under a root row, with nothing on screen saying why. Both
          * sentences below were unreachable code.
          */}
        {rows.length <= 1 && (
          <p className="px-3 py-2 text-sm text-ink-3">
            {query.trim()
              ? `No step matches “${query.trim()}”.`
              : errorsOnly
                ? 'Nothing failed in this run.'
                : 'No steps have been recorded yet.'}
          </p>
        )}
        {rows.map((row, index) =>
          row.kind === 'more' ? (
            <div
              key={row.id}
              data-row-id={row.id}
              role="treeitem"
              aria-level={row.level + 1}
              aria-label={`Show more — ${row.shown} of ${row.total} shown`}
              tabIndex={index === tabStop ? 0 : -1}
              onClick={() => onShowMore(row.parent)}
              onKeyDown={(event) => onKeyDown(event, row, index)}
              style={{ paddingLeft: GUTTER_PX + row.level * INDENT_PX }}
              className="flex h-[26px] cursor-pointer items-center gap-1.5 pr-3 text-xs text-ink-3 hover:bg-nested focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-focus"
            >
              <span className="font-semibold text-brand-ink">Show more</span>
              <span className="tabular-nums">
                — showing {row.shown.toLocaleString()} of {row.total.toLocaleString()}
              </span>
            </div>
          ) : (
            <TreeRow
              key={row.id}
              row={row}
              index={index}
              focused={row.node.id === focusedId}
              tabStop={index === tabStop}
              runFinished={runFinished}
              waitingStepId={waitingStepId}
              runStatus={runStatus}
              columns={columns}
              subtitles={subtitles}
              onSelect={onSelect}
              onToggle={onToggle}
              onKeyDown={onKeyDown}
            />
          ),
        )}
      </div>
    </div>
  );
}

interface TreeRowProps {
  row: Extract<VisibleRow, { kind: 'node' }>;
  index: number;
  focused: boolean;
  /** This row holds the tree's one tab stop — see `tabStop` above. Separate
   *  from `focused`, because a filter can hide the focused row. */
  tabStop: boolean;
  runFinished: boolean;
  waitingStepId: string | null;
  runStatus?: RunOverallStatus;
  columns: boolean;
  subtitles: boolean;
  onSelect: (node: RunNode) => void;
  onToggle: (node: RunNode) => void;
  onKeyDown: (event: React.KeyboardEvent, row: VisibleRow, index: number) => void;
}

function TreeRow({
  row,
  index,
  focused,
  tabStop,
  runFinished,
  waitingStepId,
  runStatus,
  columns,
  subtitles,
  onSelect,
  onToggle,
  onKeyDown,
}: TreeRowProps) {
  const { node, level, expandable, expanded } = row;
  const name = nodeName(node);
  const items = rowItemLabel(node);
  const waiting = Boolean(
    isWaitingRow(node, waitingStepId),
  );
  /* What this row's state *is*, before it is put into words: its own, except
     for the run root, which takes the run's — see `runStatus`. */
  const state: RunOverallStatus = node.kind === 'run' && runStatus ? runStatus : node.status;
  const status = waiting ? statusWord('awaiting_human', runFinished) : statusWord(state, runFinished);

  return (
    <div
      data-row-id={node.id}
      data-status={state}
      role="treeitem"
      aria-level={level + 1}
      aria-expanded={expandable ? expanded : undefined}
      aria-selected={focused}
      /* Roving tabindex: one tab stop for the whole tree, and the arrows move
         inside it. A tree where every row is a tab stop is a tree nobody tabs
         past. */
      tabIndex={tabStop ? 0 : -1}
      /* The technical id rides along rather than being replaced by the human
         name: it is what a person greps a log for, and once the row
         prints `Fetch orders` the tree is the only place it was. */
      title={name === node.label ? `${name} — ${status}` : `${name} (${node.label}) — ${status}`}
      /* Focusing a row is the browser's job on click, and the browser does it by
         scrolling every ancestor until the row is in view — including the page,
         on `/runs/:id`. Taking the focus ourselves is the only way to ask for it
         without the scrolling, and it is the same reason `move()` above focuses
         with `preventScroll`. Belt and braces rather than a fix for an observed
         break: the page holds its offset without this too, because the fixed
         panel height keeps every row inside the tree's own scroller. */
      onMouseDown={(event) => event.preventDefault()}
      onClick={(event) => {
        event.currentTarget.focus({ preventScroll: true });
        onSelect(node);
      }}
      onKeyDown={(event) => onKeyDown(event, row, index)}
      style={{ paddingLeft: GUTTER_PX + level * INDENT_PX }}
      className={cn(
        /* Run-view consistency: the crew list's row (`StepRow.tsx`), one 13px
           line of at least 30px, content-derived so a subtitle grows it.
           One row at one scale on every mount, as settled; the scale is now
           the one both run types share. */
        STEP_ROW,
        focused && STEP_ROW_SELECTED,
      )}
    >
      {level > 0 && (
        /* The guide line runs through the *parent's* twisty column, which is
           what visually attaches a child to the row that owns it rather than
           leaving a stack of rows floating at an indent. */
        <span
          aria-hidden
          className="absolute top-0 bottom-0 w-px bg-line"
          style={{ left: GUTTER_PX + (level - 1) * INDENT_PX + TWISTY_CENTRE_PX }}
        />
      )}
      <span
        aria-hidden
        data-twisty
        onClick={(event) => {
          event.stopPropagation();
          onToggle(node);
        }}
        className={cn(
          'grid h-3.5 w-3.5 shrink-0 place-items-center text-line-strong',
          expandable ? 'hover:text-ink-2' : 'invisible',
        )}
      >
        <ChevronDown
          className={cn('h-3 w-3 transition-transform', expandable && !expanded && '-rotate-90')}
        />
      </span>

      {/* 24px, the design's `.sr-ico`, on every row of every mount. It had been
          22 on the page and 14 in the drawer — one mark at three sizes, which
          is the same fork the type scale was. */}
      <RunStatusMark status={waiting ? 'awaiting_human' : state} size={STEP_ROW_MARK_PX} />

      <span className={cn('flex min-w-0 flex-col justify-center', columns && 'flex-1')}>
        <span
          className={cn(
            stepRowName(focused),
            /* The run root keeps a step up on its children: it is the group
               they all hang from, not a peer of theirs. */
            !focused && node.kind === 'run' && 'font-semibold',
            /* A row that did not run recedes: colour, not weight. */
            (node.status === 'idle' || node.status === 'skipped') && 'text-ink-3',
          )}
        >
          {name}
        </span>
        {/* What the step produced comes first, then the type's blurb for a
            step with no preview. The status where there is neither, which is
            not a filler: a row whose second line is blank on some steps and
            prose on others is a ragged tree, and *what this row is doing* is
            the one thing always worth saying in that space. The prototype does
            the same. */}
        {subtitles && (
          <span
            className="truncate text-xs leading-tight text-ink-3"
            /* The line is cut at the row's width; the whole preview on hover. */
            title={node.outputPreview || undefined}
          >
            {/* A row that never ran has no description and no duration, so
                `|| status` printed its status twice — once here and once in the
                column beside it. What it has instead is a reason, which is the
                only thing about such a row worth a second line. Capitalised
                because this one starts a line; the pane's sentence uses the
                same clause mid-sentence. */}
            {node.outputPreview ||
              node.description ||
              (node.kind === 'never-ran'
                ? upperFirst(skippedReason(node))
                : status)}
          </span>
        )}
      </span>

      {node.kind === 'subrun' && <KindBadge tone="subrun">SUB-FLOW</KindBadge>}
      {node.kind === 'loop' && <KindBadge tone="loop">LOOP</KindBadge>}


      {columns && (
        <>
          <span
            /* The shared ink. This column had a fifth copy of the table, and
               being partial it fell to `text-ink-3` for `queued`, `cancelled`
               and `skipped` — which is right for the last of those and wrong
               for the first two. */
            className={cn('w-[88px] shrink-0 text-xs font-bold', runStatusTone(state).ink)}
          >
            {status}
          </span>
          <span className="w-[104px] shrink-0 text-xs text-ink-3 tabular-nums">
            {itemFlow(node)}
          </span>
        </>
      )}

      {/* Two lines on a two-line row (`.sr-num`): what came out over how long
          it took, right-aligned. Side by side they read as one run-on figure —
          `1 item 5 ms` — and the row above already gave the name two lines to
          be read against. The one-line rows keep them inline, because there is
          only the one line. Stacking follows `subtitles` and not a density,
          because that is exactly the question it answers. */}
      {subtitles && !columns ? (
        <span className="ml-auto flex shrink-0 flex-col items-end text-xs leading-tight tabular-nums">
          {items && <span className="font-semibold text-ink-2">{items}</span>}
          <span className="text-ink-3">{durationLabel(node, runFinished, waitingStepId)}</span>
        </span>
      ) : columns ? (
        <span className="w-[74px] shrink-0 text-xs text-ink-3 tabular-nums">
          {durationLabel(node, runFinished, waitingStepId)}
        </span>
      ) : (
        /* One line, the crew row's way: what came out, then how long. */
        <span className={STEP_ROW_ASIDE}>
          {[items, durationLabel(node, runFinished, waitingStepId)].filter(Boolean).join(' · ')}
        </span>
      )}

      {columns && (
        <span className="w-[92px] shrink-0 text-xs text-ink-3 tabular-nums">
          {/* Seconds, no milliseconds — the detail pane's transcript is where
              sub-second ordering is read, and three fractional digits down a
              column of forty rows is noise you have to look past to find the
              minute you came for. A group with no row of its own has no start
              time to print, and prints nothing rather than borrowing one. */}
          {node.startedAt ? clockTime(node.startedAt).slice(0, 8) : '—'}
        </span>
      )}
    </div>
  );
}

/** `gate sent nothing this way` → `Gate sent nothing this way`. Only the first
 *  character, so a name that is already capitalised is left alone. */
function upperFirst(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/* The row's status mark moved to `components/runs/run-status-mark.tsx` as
   `RunStatusMark` — the vocabulary it was already drawing from, plus the disc
   itself, in one place the map legend can reach too.

   Renamed on the way out: `components/ui/meta-bar.tsx` exports a `StatusDot` of
   its own — a 7px haloed dot on a different tone type — and both of them
   appeared on this page. Two components with one name read correctly in every
   file and wrongly across them. */

function KindBadge({ tone, children }: { tone: 'subrun' | 'loop'; children: React.ReactNode }) {
  return (
    <span
      className={cn(
        'shrink-0 rounded-full px-1.5 py-px text-xs font-extrabold tracking-[0.02em]',
        tone === 'subrun' ? 'bg-brand-soft text-brand-ink' : 'bg-warn-soft text-warn-ink',
      )}
    >
      {children}
    </span>
  );
}

/** `CSS.escape` where it exists (jsdom has it; older Safari does not), falling
 *  back to escaping the characters a run path can actually contain — `.` and
 *  `:`, both of which are selector syntax. */
function cssEscape(value: string): string {
  if (typeof CSS !== 'undefined' && typeof CSS.escape === 'function') return CSS.escape(value);
  return value.replace(/([.:])/g, '\\$1');
}
