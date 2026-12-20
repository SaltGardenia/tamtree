/** The pieces of Ask's conversation around the thread: its header, the
 *  empty state with starter questions, and the suggested next questions. */

import {
  AlertTriangle,
  CircleHelp,
  GitBranch,
  History,
  PlayCircle,
  SquarePen,
  Sparkles,
  X,
  XCircle,
  type LucideIcon,
} from 'lucide-react';
import { useMemo } from 'react';

import type { AssistantSession, PageHint, RosterAgent } from '../lib/api/assistant';
import { AskTopicMenu } from './AskTopicMenu';
import { recentAgents, starters, type Starter } from './starters';

const STARTER_ICONS: Record<Starter['icon'], LucideIcon> = {
  run: PlayCircle,
  failed: XCircle,
  flow: GitBranch,
  changes: History,
  attention: AlertTriangle,
  help: CircleHelp,
};

export function AskChatHeader({
  session,
  pending,
  topicsSignal,
  onPick,
  onNew,
  onReset,
  onClose,
}: {
  session: AssistantSession | null;
  pending: boolean;
  topicsSignal: number;
  onPick: (topic: AssistantSession) => void;
  onNew: () => void;
  onReset?: () => void;
  onClose?: () => void;
}) {
  return (
    <header className="glass flex items-center gap-1 border-b border-line px-3 py-2.5">
      <Sparkles className="ml-1 size-[18px] shrink-0 text-brand" aria-hidden />
      <AskTopicMenu
        current={session}
        disabled={pending}
        onPick={onPick}
        openSignal={topicsSignal}
        onReset={onReset}
      />
      <button
        type="button"
        aria-label="New chat"
        title="New chat (or type /new)"
        onClick={onNew}
        className="flex h-8 shrink-0 items-center gap-1.5 rounded-lg px-2.5 text-sm font-medium text-ink-2 transition hover:bg-hover hover:text-ink"
      >
        <SquarePen className="size-4" aria-hidden />
        <span className="max-[400px]:sr-only">New chat</span>
      </button>
      {onClose && (
        <button
          type="button"
          aria-label="Close"
          title="Close (Esc)"
          onClick={onClose}
          className="flex size-8 shrink-0 items-center justify-center rounded-lg text-ink-3 transition hover:bg-hover hover:text-ink"
        >
          <X className="size-4" aria-hidden />
        </button>
      )}
    </header>
  );
}

/** The last answer's suggested next questions; a click sends one as is. */
export function FollowUpChips({
  followUps,
  pending,
  onPick,
}: {
  followUps: string[];
  pending: boolean;
  onPick: (text: string) => void;
}) {
  return (
    <div className="mt-3 flex flex-wrap gap-1.5 pl-10" aria-label="Ask next">
      {followUps.map((followUp) => (
        <button
          key={followUp}
          type="button"
          disabled={pending}
          onClick={() => onPick(followUp)}
          className="rounded-full border border-line bg-surface px-3 py-1.5 text-left text-sm text-ink-2 transition hover:border-brand/40 hover:text-brand-ink disabled:opacity-60"
        >
          {followUp}
        </button>
      ))}
    </div>
  );
}

/** An empty topic: starter questions for the page, and recently used agents. */
export function AskEmptyState({
  page,
  context,
  roster,
  pending,
  onSend,
  onMention,
}: {
  page?: PageHint;
  context?: string;
  roster: RosterAgent[];
  pending: boolean;
  onSend: (text: string) => void;
  onMention: (handle: string) => void;
}) {
  const recents = useMemo(() => recentAgents(roster), [roster]);
  const starterCards = useMemo(() => starters(page), [page]);
  return (
    <div className="flex min-h-full flex-col justify-center gap-6 py-4">
      <div className="flex flex-col items-center gap-3 text-center">
        <span className="flex size-12 items-center justify-center rounded-2xl bg-brand-soft text-brand">
          <Sparkles className="size-6" aria-hidden />
        </span>
        <div>
          <p className="text-lg font-semibold text-ink">How can I help?</p>
          <p className="mt-1 text-sm text-ink-3">
            {context || page?.title
              ? `Ask about ${context ?? page?.title}, or anything in this workspace.`
              : 'Ask about your flows, runs and agents.'}
          </p>
        </div>
      </div>
      <div className="grid grid-cols-1 gap-2 min-[420px]:grid-cols-2">
        {starterCards.map((starter) => {
          const Icon = STARTER_ICONS[starter.icon];
          return (
            <button
              key={starter.label}
              type="button"
              disabled={pending}
              onClick={() => onSend(starter.text)}
              className="group flex items-start gap-2.5 rounded-xl border min-[420px]:last:odd:col-span-2 border-line bg-surface px-3.5 py-3 text-left text-sm text-ink transition hover:border-line-2 hover:bg-hover disabled:opacity-60"
            >
              <Icon className="mt-0.5 size-4 shrink-0 text-ink-3 group-hover:text-brand" aria-hidden />
              <span>{starter.label}</span>
            </button>
          );
        })}
      </div>
      {recents.length > 0 && (
        <div className="flex flex-wrap items-center justify-center gap-1.5 text-xs text-ink-3">
          <span>Recent agents</span>
          {recents.map((agent) => (
            <button
              key={agent.id}
              type="button"
              className="rounded-full border border-line px-2.5 py-1 font-medium text-ink-2 transition hover:border-brand/40 hover:text-brand-ink"
              onClick={() => onMention(agent.handle)}
            >
              @{agent.handle}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
