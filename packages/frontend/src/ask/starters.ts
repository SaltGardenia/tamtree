/** What the empty Ask shows instead of a roster: starter questions built from
 *  the page, and the agents this person handed work to most recently. */

import type { PageHint, RosterAgent } from '../lib/api/assistant';

export interface Starter {
  label: string;
  /** What is sent when the chip is picked. */
  text: string;
  /** Which icon the chip shows. */
  icon: 'run' | 'failed' | 'flow' | 'changes' | 'attention' | 'help';
}

const RECENT_KEY = 'tamtree.ask.recent-agents';
const RECENT_MAX = 10;

function pageStarters(page: PageHint | undefined): Starter[] {
  const path = page?.path ?? '';
  const name = page?.title ? ` “${page.title}”` : '';
  if (/^\/runs\/[^/]+/.test(path)) {
    return [
      {
        label: 'Explain this run',
        icon: 'run',
        text: `Explain this run${name}: what happened, and why?`,
      },
      {
        label: 'Why did it fail?',
        icon: 'failed',
        text: `If this run${name} failed, what is the cause and the fix?`,
      },
    ];
  }
  if (/^\/flows\/[^/]+/.test(path)) {
    return [
      // Ask reads runs, not flow definitions yet, so it offers what it can
      // answer: how this flow's runs went.
      {
        label: 'How are its runs going?',
        icon: 'flow',
        text: `How have the recent runs of this flow${name} gone?`,
      },
      {
        label: 'Did any runs fail?',
        icon: 'failed',
        text: `Did any recent runs of this flow${name} fail, and why?`,
      },
    ];
  }
  return [
    {
      label: 'What needs my attention?',
        icon: 'attention',
      text: 'What needs my attention in this workspace right now?',
    },
    {
      label: 'What failed recently?',
        icon: 'failed',
      text: 'Which runs failed recently, and why?',
    },
  ];
}

export function starters(page: PageHint | undefined): Starter[] {
  return [
    ...pageStarters(page),
    {
      label: 'What can you do?',
        icon: 'help',
      text: 'What can you and my agents help me with here?',
    },
  ];
}

export function recentHandles(): string[] {
  try {
    const parsed: unknown = JSON.parse(
      localStorage.getItem(RECENT_KEY) ?? '[]',
    );
    return Array.isArray(parsed)
      ? parsed.filter((v): v is string => typeof v === 'string')
      : [];
  } catch {
    return [];
  }
}

/** Remember the `@handles` in a message just sent, most recent first. */
export function rememberMentions(content: string): void {
  const found = [...content.matchAll(/(?:^|[^\w@])@([a-z0-9-]+)/gi)].map((m) =>
    m[1].toLowerCase(),
  );
  if (!found.length) return;
  const next = [...new Set([...found, ...recentHandles()])].slice(
    0,
    RECENT_MAX,
  );
  try {
    localStorage.setItem(RECENT_KEY, JSON.stringify(next));
  } catch {
    /* private mode or full: recents are a nicety */
  }
}

/** The top `limit` roster agents by this person's recent use. Never-used
 *  agents are not suggested, so a fresh workspace shows none. */
export function recentAgents(roster: RosterAgent[], limit = 3): RosterAgent[] {
  const byHandle = new Map(roster.map((agent) => [agent.handle, agent]));
  return recentHandles()
    .map((handle) => byHandle.get(handle))
    .filter((agent): agent is RosterAgent => agent !== undefined)
    .slice(0, limit);
}
