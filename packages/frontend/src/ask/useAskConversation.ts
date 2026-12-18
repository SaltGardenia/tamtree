/**
 * Ask's conversation state: the assistant and its latest topics, the open
 * topic and its run stream, queued messages, and what can be done to it (open a
 * topic, start a fresh one, post, retry, stop). `AskChat` renders it.
 */

import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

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
import { TOPICS_KEY } from './AskTopicMenu';
import { pullErrorCard } from './errors';
import { splitFollowUps } from './follow-ups';
import { rememberMentions } from './starters';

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

export function useAskConversation(page: PageHint | undefined) {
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
  const queuedRef = useRef(queued);
  queuedRef.current = queued;
  const progressRef = useRef(progress);
  progressRef.current = progress;
  const activeRunIdRef = useRef(activeRunId);
  activeRunIdRef.current = activeRunId;
  const resumed = useRef(false);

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

  return {
    assistant,
    sessions,
    session,
    progress,
    activeRunId,
    queued,
    pending,
    error,
    setError,
    retrying,
    stopping,
    startFresh,
    open,
    post,
    retry,
    stop,
  };
}

/** A stable empty list, so the tool-name lookup does not rerun each render. */
const NO_ITEMS: ChatItem[] = [];

/** The transcript as Ask shows it: tool names, the server's context lines and
 *  the follow-up tail stripped, a known failure pulled out as a card, and the
 *  finished last answer's suggested next questions. */
export function useAskTranscript(messages: ChatItem[] | undefined, running: boolean) {
  const named = useToolNames(messages ?? NO_ITEMS);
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
  // The last answer's suggested next questions, once it has finished.
  const followUps = useMemo(() => {
    // A finished turn ends with a success banner the list hides; look past it.
    const last = [...named]
      .reverse()
      .find((item) => item.type !== 'banner' || item.status !== 'succeeded');
    if (running || last?.type !== 'assistant' || last.streaming) return [];
    return splitFollowUps(last.content).followUps;
  }, [named, running]);
  return { items, card, followUps };
}
