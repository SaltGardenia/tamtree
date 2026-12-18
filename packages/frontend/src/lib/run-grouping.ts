/* Chat run grouping: a chat leaves one run per turn, and the run lists
 * fold a conversation's turns into one row. This is what both lists — `/runs`
 * and the editor's run drawer — agree on: whether to group, remembered per
 * viewer, and the words a conversation row is labelled with.
 *
 * The labels say "turns", never "messages": a turn parked on `awaiting_human`
 * takes several messages and is still one run.
 */

import { useQuery } from '@tanstack/react-query';
import { useCallback, useState } from 'react';

import { listRuns, type StudioRun } from './api/flows';
import { runPollInterval } from './run-poll';

const GROUP_KEY = 'tamtree.runs.groupChats';

/** Grouped unless the viewer turned it off. Never throws (see `list-view.ts`). */
export function readGroupChats(): boolean {
  try {
    return localStorage.getItem(GROUP_KEY) !== 'off';
  } catch {
    return true;
  }
}

export function writeGroupChats(grouped: boolean): void {
  try {
    localStorage.setItem(GROUP_KEY, grouped ? 'on' : 'off');
  } catch {
    // storage unavailable: the choice still applies for this page view
  }
}

/** The remembered "Group chats" choice as state, for `/runs`. The editor's
 *  run drawer has no toggle: a crew's list there is always its conversations. */
export function useGroupChats(): [boolean, (grouped: boolean) => void] {
  const [grouped, setGroupedState] = useState(readGroupChats);
  const setGrouped = useCallback((next: boolean) => {
    setGroupedState(next);
    writeGroupChats(next);
  }, []);
  return [grouped, setGrouped];
}

function turnsWord(count: number): string {
  return count === 1 ? 'turn' : 'turns';
}

/** The conversation row's chip: `Chat · 12 turns`. */
export function chatTurnsLabel(turns: number): string {
  return `Chat · ${turns} ${turnsWord(turns)}`;
}

/** A conversation's crumb — the flow it runs, marked as the chat. The
 *  run page's trail and the conversation page's own title say it the same way. */
export function conversationCrumb(flowName: string | null | undefined): string {
  return flowName ? `${flowName} (conversation)` : 'Conversation';
}

/** A chat turn's own label: `Turn 3`, or nothing for a run outside a chat. */
export function turnLabel(turn: number | null | undefined): string | null {
  return turn ? `Turn ${turn}` : null;
}

/**
 * The match count, shown beside the latest turn's status while a status or
 * checks filter is on — otherwise a chat whose latest turn is Done looks wrong
 * under "Only runs that failed". `null` when nothing is filtered: every turn
 * matched, and saying so is noise.
 *
 * "failed" is the one status worth its own verb; every other filter "matches".
 */
export function matchCountLabel(
  group: { turns: number; matching_turns: number },
  filter: { status: string; trustStatus: string },
): string | null {
  if (!filter.status && !filter.trustStatus) return null;
  const verb = filter.status === 'failed' && !filter.trustStatus ? 'failed' : 'matched';
  return `${group.matching_turns} of ${group.turns} ${turnsWord(group.turns)} ${verb}`;
}

/** The most turns an expanded row loads — the API's page ceiling. A longer
 *  chat is read on its conversation page, which pages by turn. */
export const TURNS_LIMIT = 200;

const MOVING = new Set(['queued', 'running']);

/**
 * An expanded conversation's turns, **oldest first** — the API answers newest
 * first and a chat reads the other way. Every turn, not only the ones a filter
 * matched, so "3 of 4 failed" has its context underneath. One key for both run
 * lists, so expanding a chat on `/runs` and in the drawer is one fetch.
 * `truncated` says the chat has more than `TURNS_LIMIT` turns.
 */
export function useConversationTurns(conversationId: string) {
  const query = useQuery({
    queryKey: ['runs', 'conversation', conversationId],
    queryFn: () => listRuns({ conversationId, limit: TURNS_LIMIT }),
    refetchInterval: (state) => {
      const runs = state.state.data?.items ?? [];
      return runPollInterval(state, {
        moving: runs.some((run) => MOVING.has(run.status)),
        pages: 1,
        signature: runs.map((run) => `${run.id}:${run.status}`).join(','),
      });
    },
  });
  const turns: StudioRun[] = [...(query.data?.items ?? [])].reverse();
  return {
    turns,
    loading: query.isLoading,
    error: query.isError,
    truncated: Boolean(query.data?.next_cursor),
  };
}
