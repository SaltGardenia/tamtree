/**
 * Ask's conversation: the member's own assistant, in topics.
 *
 * A topic is a session on the server (`/api/assistant/sessions`), each one a
 * conversation on the assistant's crew, so the run stream, transcript, member
 * steps, approvals and queued messages are the same machinery as the editor's
 * Try-it chat (`CrewChatPanel`). What is Ask's own: the topic switcher, the
 * `/` commands (`commands.ts`), `@` completion from the roster, and the page the person is on
 * riding along with each message.
 */

import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  AlertTriangle,
  ArrowDown,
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
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import {
  ApprovalCard,
  AwaitingBanner,
  ChatMessageList,
  QueuedMessages,
} from '../editor/chat/ChatBubbles';
import { loadTurnTraces, reopenConversation } from '../editor/chat/history';
import { useToolNames } from '../editor/chat/tool-names';
import {
  applyRunEventWith,
  continueRunProgress,
  idleChatProgress,
  newRunProgress,
  nextChatSeq,
  type ChatItem,
  type RunProgress,
} from '../editor/run/run';
import { useRunStream } from '../hooks/useRunStream';
import { runTriggerErrorMessage } from '../lib/api/api';
import {
  createAssistantSession,
  getAssistant,
  listAssistantSessions,
  postAssistantMessage,
  stripAskContext,
  type AssistantSession,
  type PageHint,
} from '../lib/api/assistant';
import {
  newClientMessageId,
  retryConversationTurn,
  type HumanDecision,
  type QueuedMessage,
} from '../lib/api/conversations';
import { cancelRun, getConversation } from '../lib/api/flows';
import { cn } from '../lib/ui/utils';
import { AskComposer } from './AskComposer';
import { AskErrorCard } from './AskErrorCard';
import { AskTopicMenu, TOPICS_KEY } from './AskTopicMenu';
import { SLASH_COMMANDS, exactCommand, type SlashCommandName } from './commands';
import { pullErrorCard } from './errors';
import { splitFollowUps } from './follow-ups';
import { recentAgents, rememberMentions, starters, type Starter } from './starters';

const STARTER_ICONS: Record<Starter['icon'], LucideIcon> = {
  run: PlayCircle,
  failed: XCircle,
  flow: GitBranch,
  changes: History,
  attention: AlertTriangle,
  help: CircleHelp,
};

/** How close to the bottom (px) still counts as "at the bottom". */
const STICK_PX = 80;

export interface AskChatProps {
  /** Typed into the composer each time it changes. */
  question?: string;
  /** Where the person is: sent with each message as a hint. */
  page?: PageHint;
  /** What the opener said Ask is about ("Run 3f2a… (Failed)"), shown as a chip. */
  context?: string;
  /** Closes the drawer; the header shows a close button when given. */
  onClose?: () => void;
}

/** The server adds its context lines to each message; the echo is matched
 *  with what the person typed, so they go before the match. */
const askRunOptions = { normalizeEcho: stripAskContext };

/** A stable empty list, so the tool-name lookup does not rerun each render. */
const NO_ITEMS: ChatItem[] = [];

function userItem(content: string, seq: number): ChatItem {
  return { id: `optimistic-${Date.now()}`, seq, type: 'user', content };
}

function withUser(current: RunProgress, content: string): RunProgress {
  return {
    ...current,
    messages: [...current.messages, userItem(content, nextChatSeq(current.messages))],
  };
}

function isDelivered(data: unknown): data is { message_id: string } {
  if (typeof data !== 'object' || data === null) return false;
  const event = data as { event?: unknown; status?: unknown; message_id?: unknown };
  return (
    event.event === 'message_status' &&
    event.status === 'delivered' &&
    typeof event.message_id === 'string'
  );
}

export function AskChat({ question, page, context, onClose }: AskChatProps) {
  const queryClient = useQueryClient();
  const assistant = useQuery({ queryKey: ['assistant'], queryFn: getAssistant, staleTime: 30_000 });
  // The latest topics, for picking the last one back up and `/resume`; the
  // topic menu pages and searches on its own.
  const sessions = useQuery({
    queryKey: [...TOPICS_KEY, 'latest'],
    queryFn: () => listAssistantSessions({ limit: 10 }),
    select: (page) => page.items,
  });

  const [session, setSession] = useState<AssistantSession | null>(null);
  const [progress, setProgress] = useState<RunProgress | null>(null);
  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  const [queued, setQueued] = useState<QueuedMessage[]>([]);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [retrying, setRetrying] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [draft, setDraft] = useState(question ?? '');
  const [focusSignal, setFocusSignal] = useState(0);
  const [topicsSignal, setTopicsSignal] = useState(0);
  const [atBottom, setAtBottom] = useState(true);
  const scrollRef = useRef<HTMLDivElement>(null);
  const queuedRef = useRef(queued);
  queuedRef.current = queued;
  const progressRef = useRef(progress);
  progressRef.current = progress;
  const activeRunIdRef = useRef(activeRunId);
  activeRunIdRef.current = activeRunId;
  const resumed = useRef(false);

  useEffect(() => {
    setDraft(question ?? '');
    if (question) setFocusSignal((n) => n + 1);
  }, [question]);

  useRunStream(activeRunId, {
    onEvent: (data) => {
      if (isDelivered(data)) {
        const taken = queuedRef.current.find((item) => item.messageId === data.message_id);
        if (taken) {
          setQueued((items) => items.filter((item) => item !== taken));
          setProgress((current) => (current ? withUser(current, taken.content) : current));
        }
        return;
      }
      setProgress((current) =>
        current && current.runId === activeRunIdRef.current
          ? applyRunEventWith(current, data, askRunOptions)
          : current,
      );
    },
    onTerminal: () => {
      const [next, ...rest] = queuedRef.current;
      if (!next) {
        setActiveRunId(null);
        return;
      }
      setQueued(rest);
      setProgress((current) =>
        current ? continueRunProgress(next.runId, withUser(current, next.content)) : current,
      );
      setActiveRunId(next.runId);
    },
  });

  const toBottom = useCallback((smooth = false) => {
    const el = scrollRef.current;
    if (!el) return;
    if (typeof el.scrollTo === 'function') {
      el.scrollTo({ top: el.scrollHeight, behavior: smooth ? 'smooth' : 'auto' });
    } else el.scrollTop = el.scrollHeight;
  }, []);

  // Follow new output only while the person is at the bottom: someone
  // reading back up the thread is not yanked down by each event.
  const atBottomRef = useRef(atBottom);
  atBottomRef.current = atBottom;
  const lastItem = progress?.messages.at(-1);
  const lastText = lastItem?.type === 'assistant' ? lastItem.content.length : 0;
  useEffect(() => {
    if (atBottomRef.current) toBottom();
  }, [progress?.messages.length, lastText, progress?.awaitingHuman, toBottom]);

  const startFresh = useCallback(() => {
    resumed.current = true;
    setSession(null);
    setProgress(null);
    setActiveRunId(null);
    setQueued([]);
    setError(null);
  }, []);

  const open = useCallback(
    async (target: AssistantSession) => {
      setPending(true);
      setError(null);
      try {
        const conversation = await getConversation(target.conversation_id);
        const traces = await loadTurnTraces(conversation);
        const { progress: reopened, liveRunId } = reopenConversation(conversation, traces);
        startFresh();
        setSession(target);
        setProgress(reopened);
        setActiveRunId(liveRunId);
      } catch (cause: unknown) {
        setError(runTriggerErrorMessage(cause));
      } finally {
        setPending(false);
      }
    },
    [startFresh],
  );

  // Reopening the drawer picks the latest open topic back up, once: after
  // that, the person's own choice (a topic, or a new one) stands.
  useEffect(() => {
    if (resumed.current || !sessions.data) return;
    resumed.current = true;
    const latest = sessions.data.find((item) => item.status === 'open');
    if (latest) void open(latest);
  }, [sessions.data, open]);

  const post = useCallback(
    async (body: { content?: string; decision?: HumanDecision; edited_args?: Record<string, unknown> }) => {
      setPending(true);
      setError(null);
      const content = body.content?.trim() ?? '';
      const midTurn = Boolean(content) && progressRef.current?.chatStatus === 'running';
      try {
        let current = session;
        if (!current) {
          current = await createAssistantSession();
          setSession(current);
        }
        if (content && !midTurn && !body.decision) {
          setProgress((was) =>
            was
              ? withUser(was, content)
              : { ...idleChatProgress(), chatStatus: 'running', messages: [userItem(content, 1)] },
          );
        }
        if (content) rememberMentions(content);
        const accepted = await postAssistantMessage(current.id, {
          ...body,
          client_message_id: newClientMessageId(),
          page,
        });
        setSession(accepted.session);
        void queryClient.invalidateQueries({ queryKey: TOPICS_KEY });
        const disposition = accepted.disposition ?? 'started';
        if (disposition !== 'started' && disposition !== 'resumed') {
          setQueued((items) => [
            ...items,
            { messageId: accepted.message_id ?? accepted.run_id, runId: accepted.run_id, content },
          ]);
          return;
        }
        if (midTurn) setProgress((was) => (was ? withUser(was, content) : was));
        setActiveRunId(accepted.run_id);
        setProgress((was) => {
          if (!was) return newRunProgress(accepted.run_id);
          if (was.runId === accepted.run_id) return was;
          return continueRunProgress(accepted.run_id, was);
        });
      } catch (cause: unknown) {
        setError(runTriggerErrorMessage(cause));
      } finally {
        setPending(false);
      }
    },
    [page, queryClient, session],
  );

  const retry = async () => {
    const runId = progressRef.current?.runId;
    if (!session || !runId || retrying) return;
    setRetrying(true);
    setError(null);
    try {
      const resumed = await retryConversationTurn(session.conversation_id, runId);
      setProgress((was) => (was ? continueRunProgress(resumed.run_id, was) : was));
      setActiveRunId(resumed.run_id);
    } catch (cause: unknown) {
      setError(runTriggerErrorMessage(cause));
    } finally {
      setRetrying(false);
    }
  };

  const stop = async () => {
    const runId = activeRunIdRef.current;
    if (!runId || stopping) return;
    setStopping(true);
    try {
      await cancelRun(runId);
    } catch (cause: unknown) {
      setError(runTriggerErrorMessage(cause));
    } finally {
      setStopping(false);
    }
  };

  const roster = assistant.data?.agents ?? [];

  const runCommand = (name: SlashCommandName) => {
    setDraft('');
    if (name === 'new') {
      startFresh();
      setFocusSignal((n) => n + 1);
    } else if (name === 'resume') {
      const previous = (sessions.data ?? []).find((item) => item.id !== session?.id);
      if (previous) void open(previous);
      else setError('No earlier topic to go back to.');
    } else if (name === 'topics') {
      setTopicsSignal((n) => n + 1);
    } else if (name === 'stop') {
      void stop();
    }
  };

  const submit = (text = draft.trim()) => {
    if (!text || pending) return;
    const command = exactCommand(text);
    if (command) {
      runCommand(command);
      return;
    }
    setDraft('');
    setAtBottom(true);
    atBottomRef.current = true;
    void post({ content: text });
  };

  const named = useToolNames(progress?.messages ?? NO_ITEMS);
  const { items, card } = useMemo(
    () =>
      pullErrorCard(
        named.map((item) => {
          if (item.type === 'user' && typeof item.content === 'string') {
            return { ...item, content: stripAskContext(item.content) };
          }
          if (item.type === 'assistant') return { ...item, content: splitFollowUps(item.content).text };
          return item;
        }),
      ),
    [named],
  );
  const running = progress?.chatStatus === 'running' && activeRunId !== null;
  // The last answer's suggested next questions, once it has finished.
  const followUps = useMemo(() => {
    // A finished turn ends with a success banner the list hides; look past it.
    const last = [...named]
      .reverse()
      .find((item) => item.type !== 'banner' || item.status !== 'succeeded');
    if (running || last?.type !== 'assistant' || last.streaming) return [];
    return splitFollowUps(last.content).followUps;
  }, [named, running]);
  const commands = useMemo(
    () => SLASH_COMMANDS.filter((command) => command.name !== 'stop' || running),
    [running],
  );
  const recents = useMemo(() => recentAgents(roster), [roster]);
  const starterCards = useMemo(() => starters(page), [page]);
  const awaiting = progress?.awaitingHuman ?? null;
  const lastQuestion = [...items].reverse().find((item) => item.type === 'user');

  const editLast = (content: string) => {
    setDraft(content);
    setFocusSignal((n) => n + 1);
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <header className="glass flex items-center gap-1 border-b border-line px-3 py-2.5">
        <Sparkles className="ml-1 size-[18px] shrink-0 text-brand" aria-hidden />
        <AskTopicMenu
          current={session}
          disabled={pending}
          onPick={(topic) => void open(topic)}
          openSignal={topicsSignal}
        />
        <button
          type="button"
          aria-label="New chat"
          title="New chat (or type /new)"
          onClick={() => {
            startFresh();
            setFocusSignal((n) => n + 1);
          }}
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

      <div className="relative min-h-0 flex-1">
        <div
          ref={scrollRef}
          onScroll={(event) => {
            const el = event.currentTarget;
            setAtBottom(el.scrollHeight - el.scrollTop - el.clientHeight < STICK_PX);
          }}
          className="h-full overflow-y-auto px-4 py-5"
        >
          {items.length || card ? (
            <>
              <ChatMessageList
                items={items}
                variant="ask"
                thinking={running}
                onEditLast={editLast}
              />
              <QueuedMessages items={queued} />
              {followUps.length > 0 && !awaiting && (
                <div className="mt-3 flex flex-wrap gap-1.5 pl-10" aria-label="Ask next">
                  {followUps.map((followUp) => (
                    <button
                      key={followUp}
                      type="button"
                      disabled={pending}
                      onClick={() => submit(followUp)}
                      className="rounded-full border border-line bg-surface px-3 py-1.5 text-left text-sm text-ink-2 transition hover:border-brand/40 hover:text-brand-ink disabled:opacity-60"
                    >
                      {followUp}
                    </button>
                  ))}
                </div>
              )}
            </>
          ) : (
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
                      onClick={() => submit(starter.text)}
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
                      onClick={() => {
                        setDraft(`@${agent.handle} `);
                        setFocusSignal((n) => n + 1);
                      }}
                    >
                      @{agent.handle}
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}
          {awaiting && (
            <div className="mt-4">
              <AwaitingBanner
                state={awaiting}
                disabled={pending}
                onChoose={(choice) => void post({ content: choice })}
              />
            </div>
          )}
          {awaiting?.kind === 'approval' && awaiting.pendingTool && (
            <div className="mt-4">
              <ApprovalCard
                pendingTool={awaiting.pendingTool}
                disabled={pending}
                onApprove={() => void post({ decision: 'approve' })}
                onReject={(message) => void post({ decision: 'reject', content: message || 'Rejected.' })}
                onEdit={(edited_args) => void post({ decision: 'edit', edited_args })}
              />
            </div>
          )}
          {card && (
            <AskErrorCard
              advice={card.advice}
              message={card.message}
              retrying={retrying}
              onRetry={() => void retry()}
            />
          )}
          {error && (
            <p role="alert" className="mt-3 text-sm text-danger-ink">
              {error}
            </p>
          )}
        </div>
        {!atBottom && (
          <button
            type="button"
            aria-label="Jump to latest"
            onClick={() => {
              setAtBottom(true);
              toBottom(true);
            }}
            className="absolute bottom-3 left-1/2 flex size-9 -translate-x-1/2 items-center justify-center rounded-full border border-line bg-surface text-ink-2 shadow-pop transition hover:text-ink"
          >
            <ArrowDown className="size-4" aria-hidden />
          </button>
        )}
      </div>

      <div className="px-3 pt-1 pb-3">
        {context && (
          <p className="mb-2 inline-flex max-w-full items-center gap-1.5 truncate rounded-full bg-brand-soft px-2.5 py-1 text-xs font-medium text-brand-ink">
            About: {context}
          </p>
        )}
        <AskComposer
          value={draft}
          onChange={setDraft}
          onSend={() => submit()}
          onStop={() => void stop()}
          onEditLast={
            lastQuestion?.type === 'user' ? () => editLast(lastQuestion.content) : undefined
          }
          roster={roster}
          commands={commands}
          onCommand={runCommand}
          placeholder={running ? 'Reply… it waits until Ask finishes' : 'Ask anything, or @ an agent'}
          running={running}
          pending={pending}
          stopping={stopping}
          focusSignal={focusSignal}
        />
        <p className={cn('mt-1.5 px-2 text-center text-[11px] text-ink-3')}>
          Ask can make mistakes. Check what it does before you rely on it.
        </p>
      </div>
    </div>
  );
}
