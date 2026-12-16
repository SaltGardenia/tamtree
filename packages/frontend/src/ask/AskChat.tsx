/**
 * Ask's conversation: the member's own assistant, in topics.
 *
 * A topic is a session on the server (`/api/assistant/sessions`), each one a
 * conversation on the assistant's crew, so the run stream, transcript, member
 * steps, approvals and queued messages are the same machinery as the editor's
 * Try-it chat (`CrewChatPanel`). What is Ask's own: the topic switcher, `/new`
 * and `/resume`, `@` completion from the roster, and the page the person is on
 * riding along with each message.
 */

import { useQuery, useQueryClient } from '@tanstack/react-query';
import { MessageCirclePlus, Send, Square } from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import { Button, Textarea } from '../components/ui';
import {
  ApprovalCard,
  AwaitingBanner,
  ChatMessageList,
  QueuedMessages,
} from '../editor/chat/ChatBubbles';
import { loadTurnTraces, reopenConversation } from '../editor/chat/history';
import {
  applyRunEventWith,
  continueRunProgress,
  idleChatProgress,
  newRunProgress,
  nextChatSeq,
  type ChatItem,
  type RunProgress,
} from '../editor/run';
import { useRunStream } from '../hooks/useRunStream';
import { runTriggerErrorMessage } from '../lib/api';
import {
  completeMention,
  createAssistantSession,
  getAssistant,
  listAssistantSessions,
  mentionAtCaret,
  postAssistantMessage,
  stripAskContext,
  type AssistantSession,
  type PageHint,
} from '../lib/assistant';
import {
  newClientMessageId,
  retryConversationTurn,
  type HumanDecision,
  type QueuedMessage,
} from '../lib/conversations';
import { cancelRun, getConversation } from '../lib/flows';
import { cn } from '../lib/utils';
import { AskErrorCard } from './AskErrorCard';
import { pullErrorCard } from './errors';
import { recentAgents, rememberMentions, starters } from './starters';

export interface AskChatProps {
  /** Typed into the composer each time it changes. */
  question?: string;
  /** Where the person is: sent with each message as a hint. */
  page?: PageHint;
}

const SESSIONS_KEY = ['assistant-sessions'];

/** The server adds its context lines to each message; the echo is matched
 *  with what the person typed, so they go before the match. */
const askRunOptions = { normalizeEcho: stripAskContext };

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

export function AskChat({ question, page }: AskChatProps) {
  const queryClient = useQueryClient();
  const assistant = useQuery({ queryKey: ['assistant'], queryFn: getAssistant, staleTime: 30_000 });
  const sessions = useQuery({ queryKey: SESSIONS_KEY, queryFn: listAssistantSessions });

  const [session, setSession] = useState<AssistantSession | null>(null);
  const [progress, setProgress] = useState<RunProgress | null>(null);
  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  const [queued, setQueued] = useState<QueuedMessage[]>([]);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [retrying, setRetrying] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [draft, setDraft] = useState(question ?? '');
  const [caret, setCaret] = useState(0);
  const [pick, setPick] = useState(0);
  const inputRef = useRef<HTMLTextAreaElement>(null);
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
    setCaret((question ?? '').length);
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

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    if (typeof el.scrollTo === 'function') el.scrollTo({ top: el.scrollHeight });
    else el.scrollTop = el.scrollHeight;
  }, [progress?.messages.length, progress?.awaitingHuman]);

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
        void queryClient.invalidateQueries({ queryKey: SESSIONS_KEY });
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
  const typing = mentionAtCaret(draft, caret);
  const matches = useMemo(
    () => (typing === null ? [] : roster.filter((agent) => agent.handle.startsWith(typing)).slice(0, 6)),
    [roster, typing],
  );

  const insert = (handle: string) => {
    const next = completeMention(draft, caret, handle);
    setDraft(next.text);
    setCaret(next.caret);
    setPick(0);
    requestAnimationFrame(() => {
      inputRef.current?.focus();
      inputRef.current?.setSelectionRange(next.caret, next.caret);
    });
  };

  const submit = () => {
    const text = draft.trim();
    if (!text || pending) return;
    setDraft('');
    setCaret(0);
    if (text === '/new') {
      startFresh();
      return;
    }
    if (text === '/resume') {
      const previous = (sessions.data ?? []).find((item) => item.id !== session?.id);
      if (previous) void open(previous);
      else setError('No earlier topic to go back to.');
      return;
    }
    void post({ content: text });
  };

  const onKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (matches.length > 0) {
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault();
        const step = event.key === 'ArrowDown' ? 1 : -1;
        setPick((index) => (index + step + matches.length) % matches.length);
        return;
      }
      if (event.key === 'Enter' || event.key === 'Tab') {
        event.preventDefault();
        insert(matches[Math.min(pick, matches.length - 1)].handle);
        return;
      }
    }
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      submit();
    }
  };

  const { items, card } = useMemo(
    () =>
      pullErrorCard(
        (progress?.messages ?? []).map((item) =>
          item.type === 'user' && typeof item.content === 'string'
            ? { ...item, content: stripAskContext(item.content) }
            : item,
        ),
      ),
    [progress?.messages],
  );
  const running = progress?.chatStatus === 'running' && activeRunId !== null;
  const recents = useMemo(() => recentAgents(roster), [roster]);
  const starterCards = useMemo(() => starters(page), [page]);
  const awaiting = progress?.awaitingHuman ?? null;
  const topics = sessions.data ?? [];

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex items-center gap-2 border-b border-line px-4 py-2">
        <label className="sr-only" htmlFor="ask-topic">
          Topic
        </label>
        <select
          id="ask-topic"
          className="min-w-0 flex-1 truncate rounded-btn border border-line-2 bg-surface px-2 py-1 text-sm text-ink"
          value={session?.id ?? ''}
          disabled={pending}
          onChange={(event) => {
            const target = topics.find((item) => item.id === event.target.value);
            if (target) void open(target);
            else startFresh();
          }}
        >
          <option value="">{session ? 'New topic' : 'New topic (not started)'}</option>
          {topics.map((item) => (
            <option key={item.id} value={item.id}>
              {item.title}
              {item.status === 'closed' ? ' (closed)' : ''}
            </option>
          ))}
        </select>
        <Button
          variant="ghost"
          size="sm"
          aria-label="New topic"
          title="New topic (or type /new)"
          onClick={startFresh}
        >
          <MessageCirclePlus className="size-4" aria-hidden />
        </Button>
      </div>

      <div ref={scrollRef} className="min-h-0 flex-1 overflow-y-auto px-4 py-3">
        {items.length || card ? (
          <>
            <ChatMessageList items={items} />
            <QueuedMessages items={queued} />
          </>
        ) : (
          <div className="flex flex-col gap-3 py-6 text-sm text-ink-3">
            <p className="font-semibold text-ink">Ask anything about this workspace.</p>
            <div className="flex flex-col gap-2">
              {starterCards.map((starter) => (
                <button
                  key={starter.label}
                  type="button"
                  className="rounded-md border border-line-2 px-3 py-2 text-left text-ink hover:bg-hover"
                  onClick={() => {
                    setDraft(starter.text);
                    setCaret(starter.text.length);
                    inputRef.current?.focus();
                  }}
                >
                  {starter.label}
                </button>
              ))}
            </div>
            {recents.length > 0 && (
              <div className="flex flex-wrap items-center gap-2">
                <span>Recently:</span>
                {recents.map((agent) => (
                  <button
                    key={agent.id}
                    type="button"
                    className="rounded-full bg-brand-soft px-2.5 py-0.5 font-mono text-xs text-brand-ink"
                    onClick={() => insert(agent.handle)}
                  >
                    @{agent.handle}
                  </button>
                ))}
              </div>
            )}
            <p>
              Type <span className="font-mono">@</span> to bring in an agent.{' '}
              <span className="font-mono">/new</span> starts a new topic,{' '}
              <span className="font-mono">/resume</span> goes back to the last one.
            </p>
          </div>
        )}
        {awaiting && (
          <div className="mt-2.5">
            <AwaitingBanner
              state={awaiting}
              disabled={pending}
              onChoose={(choice) => void post({ content: choice })}
            />
          </div>
        )}
        {awaiting?.kind === 'approval' && awaiting.pendingTool && (
          <div className="mt-2.5">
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
          <p role="alert" className="mt-2 text-sm text-danger-ink">
            {error}
          </p>
        )}
      </div>

      <form
        className="relative border-t border-line p-3"
        onSubmit={(event) => {
          event.preventDefault();
          submit();
        }}
      >
        {matches.length > 0 && (
          <ul
            role="listbox"
            aria-label="Agents"
            className="absolute right-3 bottom-full left-3 mb-1 overflow-hidden rounded-md border border-line-2 bg-surface shadow-pop"
          >
            {matches.map((agent, index) => (
              <li
                key={agent.id}
                role="option"
                aria-selected={index === pick}
                className={cn(
                  'flex cursor-pointer flex-col px-3 py-1.5 text-sm',
                  index === pick ? 'bg-hover' : 'hover:bg-hover',
                )}
                onMouseDown={(event) => {
                  event.preventDefault();
                  insert(agent.handle);
                }}
              >
                <span className="font-semibold text-ink">@{agent.handle}</span>
                {agent.description && (
                  <span className="truncate text-xs text-ink-3">{agent.description}</span>
                )}
              </li>
            ))}
          </ul>
        )}
        <Textarea
          ref={inputRef}
          aria-label="Your question"
          placeholder={
            progress?.chatStatus === 'running'
              ? 'Send a message: it waits until Ask finishes…'
              : 'Ask anything, or @ an agent'
          }
          rows={3}
          value={draft}
          onChange={(event) => {
            setDraft(event.target.value);
            setCaret(event.target.selectionStart ?? event.target.value.length);
            setPick(0);
          }}
          onSelect={(event) => setCaret(event.currentTarget.selectionStart ?? 0)}
          onKeyDown={onKeyDown}
        />
        <div className="mt-2 flex items-center justify-between gap-2">
          <span className="text-xs text-ink-3">Enter sends, Shift+Enter adds a line.</span>
          {running && !draft.trim() ? (
            <Button
              type="button"
              size="sm"
              variant="secondary"
              disabled={stopping}
              aria-label="Stop"
              title="Stop this turn"
              onClick={() => void stop()}
            >
              <Square className="h-4 w-4" aria-hidden />
            </Button>
          ) : (
            <Button type="submit" size="sm" disabled={pending || !draft.trim()} aria-label="Send">
              <Send className="h-4 w-4" aria-hidden />
            </Button>
          )}
        </div>
      </form>
    </div>
  );
}
