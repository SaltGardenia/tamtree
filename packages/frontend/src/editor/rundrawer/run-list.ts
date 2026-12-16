/**
 * What a row of the drawer's run list says, and how many rows fit.
 *
 * Pure, so the two things most worth arguing about — the **Detail** column's
 * sentence and the page size — can be tested without mounting a drawer.
 *
 * The Detail column is the reason the list is worth having in here at all. A
 * page of `Failed · 3 steps · 1.2 s` rows makes you open runs one at a time to
 * find out which one broke where; `✕ enrich — the vendor refused the request`
 * answers it in the list. Everything else in a row is a fact you could get from
 * `/runs`; this is the one that decides which run you open.
 */

import { parseRunFailure } from '../../lib/run-errors';
import type { StudioRun } from '../../lib/api/flows';
import type { EdgeTone } from '../../components/ui/status-edge';
import { DRAWER_COLLAPSED_PX } from './drawer-layout';

/**
 * Phase B behind one switch — **lifted**.
 *
 * It was down for one batch, because changes the drawer's default state
 * (build mode gains a drawer where it had none) and that is the loudest thing
 * in this change. It comes up now that the list is what it was meant to be:
 * filtered, live, paged, and linked out to `/runs`.
 *
 * Kept rather than deleted, and kept as a const rather than an env var: it is
 * the seam to reach for if the drawer's new resting state turns out to be
 * wrong for someone, and one line is cheaper than reconstructing where all the
 * branches were. `AUTOSAVE_ENABLED` set the same precedent one directory up.
 */
export const RUN_HISTORY_ENABLED = true;

/** One row of the table, as rendered — header row and pager are `CHROME_PX`. */
const ROW_PX = 41;
/** The table's own header row plus the pager beneath it. */
const CHROME_PX = 37 + 45;
/** Fewer than five rows is not a list — it is a peek, and paging through a
 *  flow's history five at a time is worse than the link out to `/runs`. Below
 *  this the drawer is too short to be in list mode usefully, and the floor is
 *  the honest answer rather than a page of one. */
export const RUN_LIST_MIN_ROWS = 5;
/** The answer when there is no height to measure. Worth knowing: the drawer's
 *  *default* height (`DRAWER_DEFAULT_PX`, 270) works out to the floor of five
 *  rows, not this — 270px of drawer is a table header, five rows and a pager.
 *   leaves raising `DRAWER_DEFAULT_PX` open if five turns out to be too
 *  tight; it is one constant, for everyone, and not a second height. */
export const RUN_LIST_DEFAULT_ROWS = 10;
/** A page nobody scrolls through in one go. Past this the pager is the better
 *  tool, and the request stops being cheap. */
const RUN_LIST_MAX_ROWS = 25;

/**
 * How many runs to ask for, from the drawer's own height.
 *
 * **:** the drawer has one height — the user's, dragged and persisted — and
 * the list fits itself to it rather than the drawer resizing itself to the
 * list. A per-mode height cannot answer "which height does a drag in list mode
 * write?" without breaking `resetLayout`'s never-dragged/dragged distinction.
 *
 * Deliberately computed from the **docked** height even while the drawer is
 * expanded: page size is what the keyset cursors were minted against, so
 * changing it has to reset the pager, and a reader who expands the drawer to
 * see more of page 3 should not be dropped back on page 1.
 */
export function runListPageSize(dockedHeight: number): number {
  if (!Number.isFinite(dockedHeight)) return RUN_LIST_DEFAULT_ROWS;
  const body = dockedHeight - DRAWER_COLLAPSED_PX - CHROME_PX;
  const rows = Math.floor(body / ROW_PX);
  return Math.min(RUN_LIST_MAX_ROWS, Math.max(RUN_LIST_MIN_ROWS, rows));
}

/** The not-yet-terminal statuses, as the list asks the question: does
 *  anything here still move, and so does this list need polling? */
export const MOVING_STATUSES = new Set(['queued', 'running', 'awaiting_human']);

/** Rule 05 — status is an edge. Only the two states worth finding at a glance
 *  get one; a tone on every row is forty badges by another name. */
export function runRowTone(status: string): EdgeTone | undefined {
  if (status === 'failed') return 'danger';
  if (status === 'running' || status === 'queued') return 'running';
  if (status === 'awaiting_human') return 'warn';
  return undefined;
}

export interface RunDetailText {
  /** The failing step, when the failure names one. Drawn apart from the
   *  message so the row can weight them differently. */
  step: string | null;
  text: string;
  tone: 'danger' | 'muted';
}

/**
 * The row's one useful sentence.
 *
 * Failed ⇒ the step and the worker's own words (`parseRunFailure`, the same
 * classification `/runs` and the failure banner read — one taxonomy, three
 * surfaces). Still going ⇒ how far it has got. Otherwise ⇒ how much it did.
 */
export function runDetailText(run: StudioRun): RunDetailText {
  if (run.status === 'failed') {
    const failure = parseRunFailure(run.error);
    // An unlabelled row beats a wrong label: a build that cannot classify this
    // failure says so plainly and the run detail still explains it in full.
    if (!failure) return { step: null, text: 'This run failed.', tone: 'danger' };
    return { step: failure.nodeId, text: failure.message, tone: 'danger' };
  }
  if (MOVING_STATUSES.has(run.status)) {
    return { step: null, text: stepCount(run.step_count, 'so far'), tone: 'muted' };
  }
  return { step: null, text: stepCount(run.step_count), tone: 'muted' };
}

function stepCount(count: number, suffix?: string): string {
  const label = `${count} step${count === 1 ? '' : 's'}`;
  return suffix ? `${label} ${suffix}` : label;
}
