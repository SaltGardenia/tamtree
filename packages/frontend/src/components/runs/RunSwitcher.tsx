/**
 * The `‹ Newer · Older ›` — walk this workflow's runs without going back to
 * the list.
 *
 * **: one page of the flow's most recent runs, and the pair is disabled
 * outside it.** `GET /api/runs` filters by flow and pages newest-first by
 * cursor; there is no "the runs either side of this one" call, and adding an
 * `?around=` parameter would be the first server change in work whose
 * whole finding was that none of this needs one — for a control most readers
 * never press. So: one query, and a run older than the window gets the pair
 * rendered **disabled with a title saying why** rather than hidden. That
 * matches how a reader arrives here in the first place, which is from the
 * flow's recent runs or from the editor's drawer.
 *
 * Disabled, never hidden (the detail-page skill's rule): the cluster keeps its
 * width, so the hero does not reflow between one run and the next.
 *
 * **It has a second mount.** The editor's drawer header had typed this walk
 * a second time, over a different list — the drawer's own paged, *filtered*
 * `useRunList`, whose page size varies with the drawer's height — and with the
 * opposite rule at the edge: it **hid** the pair when there was no neighbour
 * where this one disables it. So the same two buttons meant "there is no newer
 * run" on one surface and "there is no newer run *on the page the drawer
 * happens to have loaded, at the height you happen to have dragged it to*" on
 * the other. One window (`SWITCHER_WINDOW`), one rule, two presentations:
 * `size` is the honest difference between a page hero and a 38px strip of
 * chrome, and `onGo` is the other — the editor pins, it does not navigate.
 *
 * **A chat turn walks its conversation.** Walking the
 * flow from a chat turn skips back and forth between unrelated chats, so with
 * a `conversationId` the pair walks *that conversation's* turns instead, over
 * the same query the run lists expand a chat with — the newest `TURNS_LIMIT`
 * turns, and the same disabled-not-hidden rule outside them.
 */

import { useQuery } from '@tanstack/react-query';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import { useNavigate } from 'react-router';

import { listRuns, type StudioRun } from '../../lib/api/flows';
import { TURNS_LIMIT, useConversationTurns } from '../../lib/run-grouping';
import { cn } from '../../lib/ui/utils';

/** How far back the switcher can see. Fifty is one page of `/api/runs` and
 *  comfortably more than the run list's own first screen, so any run a reader
 *  arrived here *from* is inside it. */
export const SWITCHER_WINDOW = 50;

export interface RunSwitcherProps {
  /** The flow whose runs are being walked. */
  flowId: string;
  /** The run being read, which is the point the walk starts from. */
  runId: string;
  /**
   * `md` is the page hero's control: a bordered tray, 28px tall, 13px labels,
   * and `hidden sm:flex` — that last one is a *page column* argument (below
   * 640px this shell leaves ~200px of column, and the title alone wraps to five
   * lines), so it belongs to this size and not to the component.
   *
   * `sm` is the drawer header's: 24px, 11px, no tray. The strip *is* the frame
   * in there, and a bordered group inside a 38px bar is a box in a box.
   */
  size?: 'sm' | 'md';
  /**
   * What "go to that run" means here. Default is navigation, which is what a
   * page does; the editor **pins** instead — it stays on the canvas and repaints
   * it, so navigating would throw away the workflow the reader is looking at.
   */
  onGo?: (runId: string) => void;
  /** The run is a chat turn — walk its conversation, not the flow. */
  conversationId?: string | null;
}

export function RunSwitcher(props: RunSwitcherProps) {
  return props.conversationId ? (
    <TurnSwitcher {...props} conversationId={props.conversationId} />
  ) : (
    <FlowRunSwitcher {...props} />
  );
}

function FlowRunSwitcher({ flowId, runId, size = 'md', onGo }: RunSwitcherProps) {
  const runs = useQuery({
    queryKey: ['runs', 'switcher', flowId],
    queryFn: () => listRuns({ flowId, limit: SWITCHER_WINDOW }),
    /* The neighbours of a finished run do not change while it is being read,
       and a new run of the same flow appearing mid-read should not move what
       "Newer" means underneath the reader's cursor. */
    staleTime: 60_000,
  });

  // Newest-first; the pair walks it oldest-first like a conversation's turns.
  const items = [...(runs.data?.items ?? [])].reverse();
  return (
    <SwitcherPair
      items={items}
      runId={runId}
      pending={runs.isPending}
      outside={`This run is older than this workflow’s last ${SWITCHER_WINDOW} — open it from the run list to walk from there.`}
      noun="run"
      groupLabel="Other runs of this workflow"
      size={size}
      onGo={onGo}
    />
  );
}

function TurnSwitcher({
  runId,
  size = 'md',
  onGo,
  conversationId,
}: RunSwitcherProps & { conversationId: string }) {
  const { turns, loading } = useConversationTurns(conversationId);
  return (
    <SwitcherPair
      items={turns}
      runId={runId}
      pending={loading}
      outside={`This turn is older than the chat’s last ${TURNS_LIMIT} — open the conversation to read it in context.`}
      noun="turn"
      groupLabel="Other turns of this conversation"
      size={size}
      onGo={onGo}
    />
  );
}

/** The pair itself, over runs in **oldest-first** order. */
function SwitcherPair({
  items,
  runId,
  pending,
  outside,
  noun,
  groupLabel,
  size,
  onGo,
}: {
  items: StudioRun[];
  runId: string;
  pending: boolean;
  outside: string;
  noun: 'run' | 'turn';
  groupLabel: string;
  size: 'sm' | 'md';
  onGo?: (runId: string) => void;
}) {
  const navigate = useNavigate();
  const go = onGo ?? ((id: string) => void navigate(`/runs/${id}`));
  const index = items.findIndex((run) => run.id === runId);
  const older = index > 0 ? items[index - 1] : null;
  const newer = index >= 0 && index < items.length - 1 ? items[index + 1] : null;
  const why = !pending && index === -1 ? outside : undefined;

  return (
    <span
      /* `hidden sm:flex` — the one thing in this cluster that hides rather than
         disabling, and the reason is width rather than state. `PageActions` is
         `shrink-0`, so a hero's cluster keeps its intrinsic width at every
         viewport; below 640px this shell has ~200px of page column, the title
         alone wraps to five lines, and adding 110px of run-walking convenience
         there costs the reader the buttons that act on the run they are looking
         at. The way back to the other runs at that width is the `‹` beside the
         title, which is two taps and always present. */
      className={cn(
        'items-center gap-0.5',
        size === 'md'
          ? 'hidden rounded-btn border border-line-2 bg-surface p-0.5 sm:flex'
          : 'flex',
      )}
      role="group"
      aria-label={groupLabel}
    >
      {noun === 'turn' ? (
        /* A chat reads oldest to newest, so its pager does too —
           `‹ Turn 2 of 5 ›`, back in time on the left — and says which turn
           this is rather than two words a reader has to translate into one.
           The run pager keeps `‹ Newer · Older ›`: a run list is newest-first. */
        <>
          <SwitchButton
            to={older?.id ?? null}
            label="Previous turn"
            title={why ?? (older ? 'The turn before this one' : 'This is the earliest turn in view')}
            size={size}
            onGo={go}
          >
            <ChevronLeft className={size === 'md' ? 'h-3.5 w-3.5' : 'h-3 w-3'} aria-hidden />
          </SwitchButton>
          <span
            className={cn(
              'px-1 font-semibold whitespace-nowrap text-ink-2 tabular-nums',
              size === 'md' ? 'text-sm' : 'text-xs',
            )}
          >
            {turnOfLabel(items[index]?.turn, items.at(-1)?.turn)}
          </span>
          <SwitchButton
            to={newer?.id ?? null}
            label="Next turn"
            title={why ?? (newer ? 'The turn after this one' : 'This is the latest turn')}
            size={size}
            onGo={go}
          >
            <ChevronRight className={size === 'md' ? 'h-3.5 w-3.5' : 'h-3 w-3'} aria-hidden />
          </SwitchButton>
        </>
      ) : (
        <>
          <SwitchButton
            to={newer?.id ?? null}
            label={`Newer ${noun}`}
            title={why ?? (newer ? `The next ${noun} after this one` : `This is the most recent ${noun}`)}
            size={size}
            onGo={go}
          >
            <ChevronLeft className={size === 'md' ? 'h-3.5 w-3.5' : 'h-3 w-3'} aria-hidden />
            Newer
          </SwitchButton>
          {/* The divider belongs to the tray; without one the two buttons are
              already two buttons. */}
          {size === 'md' && <span aria-hidden className="h-[18px] w-px bg-line-2" />}
          <SwitchButton
            to={older?.id ?? null}
            label={`Older ${noun}`}
            title={why ?? (older ? `The ${noun} before this one` : `This is the earliest ${noun} in view`)}
            size={size}
            onGo={go}
          >
            Older
            <ChevronRight className={size === 'md' ? 'h-3.5 w-3.5' : 'h-3 w-3'} aria-hidden />
          </SwitchButton>
        </>
      )}
    </span>
  );
}

/** `Turn 2 of 5`; just `Turn 2`, or `Turns`, while the window cannot say. The
 *  total is the newest turn's own number, as `TurnOfConversation` reads it. */
export function turnOfLabel(turn: number | null | undefined, total: number | null | undefined) {
  if (!turn) return 'Turns';
  return total ? `Turn ${turn} of ${total}` : `Turn ${turn}`;
}

function SwitchButton({
  to,
  label,
  title,
  size,
  onGo,
  children,
}: {
  to: string | null;
  label: string;
  title: string;
  size: 'sm' | 'md';
  onGo: (id: string) => void;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      disabled={!to}
      title={title}
      aria-label={label}
      onClick={() => to && onGo(to)}
      className={cn(
        'flex items-center gap-1 font-semibold text-ink-2',
        size === 'md' ? 'h-7 rounded-sm px-2 text-sm' : 'h-6 rounded-btn px-2 text-xs',
        'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-focus',
        to ? 'hover:bg-surface-2 hover:text-ink' : 'cursor-default text-ink-3 opacity-50',
      )}
    >
      {children}
    </button>
  );
}
