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

import { ArrowDown } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';

import {
  ApprovalCard,
  AwaitingBanner,
  ChatMessageList,
  QueuedMessages,
} from '../editor/chat/ChatBubbles';
import type { PageHint } from '../lib/api/assistant';
import { cn } from '../lib/ui/utils';
import { AskChatHeader, AskEmptyState, FollowUpChips } from './AskChatParts';
import { AskComposer } from './AskComposer';
import { AskErrorCard } from './AskErrorCard';
import { useAskReset } from './AskResetCard';
import { AskSetupCard, ModerationNote, useAskReadiness } from './AskSetupCard';
import { SLASH_COMMANDS, exactCommand, type SlashCommandName } from './commands';
import { useAskConversation, useAskTranscript } from './useAskConversation';
import { useStickToBottom } from './useStickToBottom';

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

export function AskChat({ question, page, context, onClose }: AskChatProps) {
  const {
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
  } = useAskConversation(page);
  const [draft, setDraft] = useState(question ?? '');
  const [focusSignal, setFocusSignal] = useState(0);
  const [topicsSignal, setTopicsSignal] = useState(0);
  const { scrollRef, atBottom, onScroll, stick } = useStickToBottom(progress);

  useEffect(() => {
    setDraft(question ?? '');
    if (question) setFocusSignal((n) => n + 1);
  }, [question]);

  const roster = assistant.data?.agents ?? [];
  const reset = useAskReset(startFresh);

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
    } else if (name === 'reset') {
      reset.open();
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
    reset.clearNotice();
    stick();
    void post({ content: text });
  };

  const running = progress?.chatStatus === 'running' && activeRunId !== null;
  const { items, card, followUps } = useAskTranscript(progress?.messages, running);
  const { readiness, blocked } = useAskReadiness(card !== null);
  const commands = useMemo(
    () => SLASH_COMMANDS.filter((command) => command.name !== 'stop' || running),
    [running],
  );
  const awaiting = progress?.awaitingHuman ?? null;
  const lastQuestion = [...items].reverse().find((item) => item.type === 'user');

  const editLast = (content: string) => {
    setDraft(content);
    setFocusSignal((n) => n + 1);
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <AskChatHeader
        session={session}
        pending={pending}
        topicsSignal={topicsSignal}
        onPick={(topic) => void open(topic)}
        onNew={() => {
          startFresh();
          setFocusSignal((n) => n + 1);
        }}
        onReset={reset.open}
        onClose={onClose}
      />

      <div className="relative min-h-0 flex-1">
        <div
          ref={scrollRef}
          onScroll={onScroll}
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
                <FollowUpChips followUps={followUps} pending={pending} onPick={(text) => submit(text)} />
              )}
            </>
          ) : (
            <AskEmptyState
              page={page}
              context={context}
              roster={roster}
              pending={pending}
              onSend={(text) => submit(text)}
              onMention={(handle) => {
                setDraft(`@${handle} `);
                setFocusSignal((n) => n + 1);
              }}
            />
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
          {reset.panel}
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
            onClick={() => stick(true)}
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
        <ModerationNote readiness={readiness} />
        {blocked && readiness ? (
          <AskSetupCard readiness={readiness} />
        ) : (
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
        )}
        <p className={cn('mt-1.5 px-2 text-center text-[11px] text-ink-3')}>
          Ask can make mistakes. Check what it does before you rely on it.
        </p>
      </div>
    </div>
  );
}
