/**
 * Crew editor test chat: conversation-backed crew runs over SSE.
 * Approval gates post `decision` / `edited_args` to
 * `POST /api/conversations/{cid}/message`.
 *
 * Chat midturn message: the input stays open while the crew works. A
 * message sent then comes back `queued` under a run of its own; it waits
 * below the transcript, and when the turn in front of it ends the panel
 * follows its run. A queued message the running turn takes as the answer to
 * its question (`message_status: delivered`) joins the transcript there.
 */

import { useQuery } from '@tanstack/react-query';
import { useCallback, useEffect, useRef, useState } from 'react';

import { Clock, MessageCirclePlus, Search } from 'lucide-react';

import {
  Button,
  Input,
  Popover,
  PopoverContent,
  PopoverTrigger,
  Skeleton,
  Switch,
  Timestamp,
} from '../../components/ui';
import { useRunStream } from '../../hooks/useRunStream';
import { runTriggerErrorMessage } from '../../lib/api/api';
import { getConversation, listRunsGrouped } from '../../lib/api/flows';
import { cn } from '../../lib/ui/utils';
import {
  createConversation,
  newClientMessageId,
  postConversationMessage,
  retryConversationTurn,
  type HumanDecision,
  type QueuedMessage,
} from '../../lib/api/conversations';
import {
  ApprovalCard,
  AwaitingBanner,
  ChatInputBar,
  ChatMessageList,
  QueuedMessages,
  UsageFooter,
} from '../chat/ChatBubbles';
import {
  chatSummary,
  conversationName,
  editorChats,
  loadTurnTraces,
  matchesChat,
  reopenConversation,
} from '../chat/history';
import { useToolNames } from '../chat/tool-names';
import {
  applyRunEvent,
  continueRunProgress,
  idleChatProgress,
  newRunProgress,
  nextChatSeq,
  type ChatItem,
  type RunProgress,
} from '../run/run';

export interface CrewChatPanelProps {
  flowId: string;
  /** Bumped by the header's "Try your crew" control to focus the input. */
  focusSignal?: number;
  /** A crew member the author just pressed **Test this member** on.
   *  It names that member in the placeholder and **does nothing else**: a crew
   *  runs as one conversation, so the message still goes to the crew. There is
   *  no per-member run route on the server (deferred #3), and a placeholder is
   *  the honest size of what this can promise — the panel's own title attribute
   *  in `MemberInspector` says so in words. */
  testMember?: string | null;
  /** 0 or undefined means never published — the badge read this
   *  rather than hardcoding "Draft" regardless of publish state. */
  publishedVersion?: number;
  /** What this panel is running: its open conversation and the turn in
   *  flight, so the run list can mark that conversation as the one in Try it
   *  and show a new turn as soon as it starts. Called with nulls on unmount. */
  onLiveChange?: (live: CrewChatLive) => void;
}

export interface CrewChatLive {
  conversationId: string | null;
  runId: string | null;
}

function optimisticUserMessage(content: string, seq: number): ChatItem {
  return { id: `optimistic-${Date.now()}`, seq, type: 'user', content };
}

/** The transcript with `content` appended as the person's next message. */
function withUserMessage(current: RunProgress, content: string): RunProgress {
  return {
    ...current,
    messages: [...current.messages, optimisticUserMessage(content, nextChatSeq(current.messages))],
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

/** A stable empty list, so the tool-name lookup does not rerun each render. */
const NO_ITEMS: ChatItem[] = [];

export function CrewChatPanel({
  flowId,
  focusSignal,
  testMember,
  publishedVersion,
  onLiveChange,
}: CrewChatPanelProps) {
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [progress, setProgress] = useState<RunProgress | null>(null);
  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [asCustomer, setAsCustomer] = useState(false);
  const [queued, setQueued] = useState<QueuedMessage[]>([]);
  const queuedRef = useRef<QueuedMessage[]>([]);
  queuedRef.current = queued;
  const scrollRef = useRef<HTMLDivElement>(null);
  const progressRef = useRef<RunProgress | null>(null);
  progressRef.current = progress;
  const activeRunIdRef = useRef<string | null>(null);
  activeRunIdRef.current = activeRunId;
  const asCustomerRef = useRef(false);
  asCustomerRef.current = asCustomer;

  const onLiveChangeRef = useRef(onLiveChange);
  onLiveChangeRef.current = onLiveChange;
  useEffect(() => {
    onLiveChangeRef.current?.({ conversationId, runId: activeRunId });
  }, [conversationId, activeRunId]);
  useEffect(() => () => onLiveChangeRef.current?.({ conversationId: null, runId: null }), []);

  // Created lazily on the first message so the channel toggle below is honoured
  // (a thread's trusted/untrusted channel is fixed at creation).
  const ensureConversation = useCallback(async () => {
    if (conversationId) return conversationId;
    // Preview: an untrusted-channel thread routes side-effecting tools
    // through the approval gate, so the builder sees the customer's experience.
    const conversation = await createConversation(flowId, asCustomerRef.current);
    setConversationId(conversation.id);
    return conversation.id;
  }, [conversationId, flowId]);

  useRunStream(activeRunId, {
    onEvent: (data) => {
      if (isDelivered(data)) {
        // The running turn took a queued message as the answer to its
        // question: it belongs in the transcript now, at this point.
        const taken = queuedRef.current.find((item) => item.messageId === data.message_id);
        if (taken) {
          setQueued((items) => items.filter((item) => item !== taken));
          setProgress((current) => (current ? withUserMessage(current, taken.content) : current));
        }
        return;
      }
      setProgress((current) => {
        if (!current || current.runId !== activeRunIdRef.current) return current;
        return applyRunEvent(current, data);
      });
    },
    onTerminal: () => {
      // The turn in front of the queue ended, so the server is starting the
      // next one: follow it. Its `human_message` echo replaces this copy.
      const [next, ...rest] = queuedRef.current;
      if (!next) {
        setActiveRunId(null);
        return;
      }
      setQueued(rest);
      setProgress((current) =>
        current ? continueRunProgress(next.runId, withUserMessage(current, next.content)) : current,
      );
      setActiveRunId(next.runId);
    },
  });

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    if (typeof el.scrollTo === 'function') {
      el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' });
    } else {
      el.scrollTop = el.scrollHeight;
    }
  }, [progress?.messages.length, progress?.awaitingHuman]);

  const postMessage = useCallback(
    async (body: {
      content?: string;
      decision?: HumanDecision;
      edited_args?: Record<string, unknown>;
    }) => {
      setPending(true);
      setError(null);
      const content = body.content?.trim() ?? '';
      // Mid-turn, the crew can't take it yet: it will most likely be queued,
      // so it isn't put into the transcript until the server says where it went.
      const midTurn = Boolean(content) && progressRef.current?.chatStatus === 'running';
      try {
        const cid = await ensureConversation();
        if (content && !midTurn) {
          setProgress((current) => {
            if (current) return withUserMessage(current, content);
            return {
              ...idleChatProgress(),
              chatStatus: 'running',
              messages: [optimisticUserMessage(content, 1)],
            };
          });
        }
        const accepted = await postConversationMessage(cid, {
          ...body,
          client_message_id: newClientMessageId(),
        });
        const disposition = accepted.disposition ?? 'started';
        if (disposition !== 'started' && disposition !== 'resumed') {
          // `queued`, or a disposition this panel doesn't know yet.
          setQueued((items) => [
            ...items,
            { messageId: accepted.message_id ?? accepted.run_id, runId: accepted.run_id, content },
          ]);
          return;
        }
        if (midTurn) setProgress((current) => (current ? withUserMessage(current, content) : current));
        setActiveRunId(accepted.run_id);
        setProgress((current) => {
          if (!current) return newRunProgress(accepted.run_id);
          if (current.runId === accepted.run_id) return current;
          return continueRunProgress(accepted.run_id, current);
        });
      } catch (cause: unknown) {
        setError(runTriggerErrorMessage(cause));
      } finally {
        setPending(false);
      }
    },
    [ensureConversation],
  );

  // Answer delivery: the failed turn resumes from its last checkpoint as a
  // new run, followed here exactly like a turn a message started.
  const [retrying, setRetrying] = useState(false);
  const retryFailedTurn = useCallback(async () => {
    const current = progressRef.current;
    if (!conversationId || !current) return;
    setRetrying(true);
    setError(null);
    try {
      const accepted = await retryConversationTurn(conversationId, current.runId);
      setActiveRunId(accepted.run_id);
      setProgress((was) => (was ? continueRunProgress(accepted.run_id, was) : was));
    } catch (cause: unknown) {
      setError(runTriggerErrorMessage(cause));
    } finally {
      setRetrying(false);
    }
  }, [conversationId]);

  const restart = useCallback(() => {
    setConversationId(null);
    setProgress(null);
    setActiveRunId(null);
    setQueued([]);
    setError(null);
  }, []);

  // The history picker: ↻ leaves a chat behind, this goes back to one. The
  // list is fetched when the menu opens, so it is never stale on open.
  const [historyOpen, setHistoryOpen] = useState(false);
  const [historyQuery, setHistoryQuery] = useState('');
  const history = useQuery({
    queryKey: ['crew-chat-history', flowId],
    queryFn: () => listRunsGrouped({ flowId, limit: 50 }),
    enabled: historyOpen,
    staleTime: 0,
  });
  const chats = history.data ? editorChats(history.data.items) : [];
  const found = chats.filter((chat) => matchesChat(chat, historyQuery));
  const reopen = useCallback(
    async (id: string) => {
      setPending(true);
      setError(null);
      try {
        const conversation = await getConversation(id);
        // Each finished turn's model steps come back from its stored trace.
        const traces = await loadTurnTraces(conversation);
        const { progress: reopened, liveRunId } = reopenConversation(conversation, traces);
        restart();
        // The channel is the chat's own, fixed when it began.
        setAsCustomer(Boolean(conversation.preview_untrusted));
        setConversationId(id);
        setProgress(reopened);
        setActiveRunId(liveRunId);
      } catch (cause: unknown) {
        setError(runTriggerErrorMessage(cause));
      } finally {
        setPending(false);
      }
    },
    [restart],
  );

  const toggleAsCustomer = useCallback(() => {
    // A thread's channel is fixed at creation, so switching starts a fresh one.
    setAsCustomer((value) => !value);
    restart();
  }, [restart]);

  const awaiting = progress?.awaitingHuman ?? null;
  // Always open. Mid-turn a message waits behind the turn (queued) rather
  // than being refused; `pending` alone guards a double send.
  const working = progress?.chatStatus === 'running';
  const canStart = !progress || progress.messages.length === 0;
  const shownMessages = useToolNames(progress?.messages ?? NO_ITEMS);

  return (
    /* `h-full` for the same reason the Composer carries it: a block child of
       the dock's stretched cell stops at its own content, and the column's grey
       showed below the foot. */
    <aside
      aria-label="Try your crew"
      className="flex h-full min-h-0 flex-col border-l border-line bg-surface"
    >
      {/* No heading: the Try it tab above already names this panel. */}
      <div className="flex items-center gap-2 border-b border-line px-3.5 py-2">
        {/* This used to say "Draft" unconditionally, even once the
            crew had a published version — the badge now reflects reality. */}
        <span className="rounded-full bg-surface-2 px-2 py-0.5 text-xs font-medium text-ink-3">
          {publishedVersion ? `Published v${publishedVersion}` : 'Draft'}
        </span>
        <label
          className="ml-auto flex cursor-pointer items-center gap-2 text-sm text-ink-3"
          title="Run as an untrusted customer channel — side-effecting tools ask for your approval"
        >
          <Switch
            checked={asCustomer}
            onCheckedChange={toggleAsCustomer}
            aria-label="Chat as a customer"
          />
          Chat as a customer
        </label>
        <Popover
          open={historyOpen}
          onOpenChange={(open) => {
            setHistoryOpen(open);
            if (!open) setHistoryQuery('');
          }}
        >
          <PopoverTrigger asChild>
            <Button
              variant="ghost"
              size="sm"
              title="Earlier conversations"
              aria-label="Earlier conversations"
              disabled={pending}
            >
              <Clock className="size-4" aria-hidden />
            </Button>
          </PopoverTrigger>
          <PopoverContent align="end" className="w-80 p-2">
            {/* The design system's search field (foundations, Navigation). */}
            <span className="relative block">
              <Search
                size={14}
                aria-hidden
                className="pointer-events-none absolute top-1/2 left-2.5 -translate-y-1/2 text-ink-3"
              />
              <Input
                type="search"
                autoFocus
                value={historyQuery}
                onChange={(event) => setHistoryQuery(event.target.value)}
                placeholder="Search conversations…"
                aria-label="Search conversations"
                className="pl-8"
              />
            </span>
            <ul aria-label="Earlier conversations" className="mt-1.5 max-h-80 overflow-y-auto">
              {history.isLoading && (
                <li
                  role="status"
                  aria-label="Loading earlier conversations"
                  className="flex flex-col gap-2 px-3 py-2"
                >
                  <Skeleton className="h-4 w-48" />
                  <Skeleton className="h-4 w-40" />
                </li>
              )}
              {history.isError && (
                <li className="px-3 py-2 text-sm text-danger-ink">
                  Couldn’t load earlier conversations.
                </li>
              )}
              {history.isSuccess && found.length === 0 && (
                <li className="px-3 py-2 text-sm text-ink-3">
                  {historyQuery ? 'No conversation matches.' : 'No earlier conversations yet.'}
                </li>
              )}
              {found.map((chat) => {
                const current = chat.conversation_id === conversationId;
                return (
                  <li key={chat.conversation_id}>
                    <button
                      type="button"
                      aria-current={current ? 'true' : undefined}
                      title={chatSummary(chat)}
                      onClick={() => {
                        setHistoryOpen(false);
                        void reopen(chat.conversation_id);
                      }}
                      className={cn(
                        'flex w-full items-center gap-3 rounded-btn px-3 py-2 text-left text-sm text-ink hover:bg-hover',
                        current && 'bg-hover font-semibold',
                      )}
                    >
                      <span className="min-w-0 flex-1 truncate">{conversationName(chat)}</span>
                      <span className="shrink-0 text-xs tabular-nums text-ink-3">
                        <Timestamp iso={chat.last_active_at} format="compact" />
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
          </PopoverContent>
        </Popover>
        <Button
          variant="ghost"
          size="sm"
          title="New conversation"
          aria-label="New conversation"
          onClick={restart}
        >
          <MessageCirclePlus className="size-4" aria-hidden />
        </Button>
      </div>
      <div ref={scrollRef} className="min-h-0 flex-1 overflow-y-auto px-3.5 py-3">
        {progress?.messages.length ? (
          <>
            <ChatMessageList
              items={shownMessages}
              onRetry={
                progress.status === 'failed' && conversationId && queued.length === 0
                  ? () => void retryFailedTurn()
                  : undefined
              }
              retrying={retrying}
            />
            <QueuedMessages items={queued} />
          </>
        ) : (
          <div className="flex flex-col items-center gap-3 px-4 py-8 text-center">
            <h2 className="text-sm font-semibold text-ink">Talk to your draft crew</h2>
            <p className="text-sm text-ink-3">
              Replies and each member&apos;s steps stream in here as they happen.
            </p>
            <Button
              size="sm"
              disabled={pending || !canStart}
              onClick={() => void postMessage({ content: 'Hello' })}
            >
              Say hello
            </Button>
          </div>
        )}
        {awaiting && (
          <div className="mt-2.5">
            <AwaitingBanner
              state={awaiting}
              disabled={pending}
              onChoose={(choice) => void postMessage({ content: choice })}
            />
          </div>
        )}
        {awaiting?.kind === 'approval' && awaiting.pendingTool && (
          <div className="mt-2.5">
            <ApprovalCard
              pendingTool={awaiting.pendingTool}
              disabled={pending}
              onApprove={() => void postMessage({ decision: 'approve' })}
              onReject={(message) =>
                void postMessage({ decision: 'reject', content: message || 'Rejected.' })
              }
              onEdit={(edited_args) => void postMessage({ decision: 'edit', edited_args })}
            />
          </div>
        )}
        {error && <p className="mt-2 text-sm text-danger-ink">{error}</p>}
      </div>
      <div className="border-t border-line px-3.5 py-3">
        <ChatInputBar
          enabled
          pending={pending}
          focusSignal={focusSignal}
          /* The member named only in the resting slot. Mid-conversation the
             prompt is answering the agent in front of you, and overwriting
             that with a member's name would be the panel talking about itself
             while somebody is waiting on a question. */
          placeholder={
            progress?.chatStatus === 'awaiting_human'
              ? 'Reply as the customer, or answer the agent…'
              : working
                ? 'Send a message — it waits until the crew finishes…'
                : testMember
                  ? `Ask the crew to put ${testMember} to work…`
                  : 'Send a message…'
          }
          onSend={(content) => void postMessage({ content })}
        />
        <UsageFooter usage={progress?.usage ?? null} />
      </div>
    </aside>
  );
}
