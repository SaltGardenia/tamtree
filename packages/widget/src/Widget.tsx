import { useCallback, useEffect, useMemo, useRef, useState } from 'preact/hooks';

import {
  cancelRun,
  createSession,
  mintStreamTicket,
  openConversation,
  sendMessage,
  streamUrl,
  uploadFile,
  WidgetApiError,
} from './api';
import {
  appendUserMessage,
  applyWidgetEvent,
  followNextRun,
  initialChatState,
  resolveInterrupt,
  settleUserMessage,
  unqueueMessage,
  type WidgetChatMessage,
  type WidgetChatState,
  type WidgetInterrupt,
  type WidgetStep,
  citationLabel,
} from './chat';
import { renderMarkdown } from './markdown';

/** One key per send, so a retried POST is the same message to the server. */
function newClientMessageId(): string {
  return typeof crypto !== 'undefined' && 'randomUUID' in crypto
    ? crypto.randomUUID()
    : `msg-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}
import { followRun, type RunFollower } from './stream';
import type { AttachmentRef, WidgetConfig, WidgetMode, WidgetTransparency } from './types';
import { loadVisitorId, saveVisitorId } from './visitor';

interface WidgetProps {
  config: WidgetConfig;
  apiBase: string;
}

/** How long the panel stays mounted after a close so its exit animation can
 *  play. Must match `--tt-exit` in `styles.ts`. Under
 *  `prefers-reduced-motion: reduce` nothing animates and this is just an
 *  imperceptible delay before the unmount. */
const PANEL_EXIT_MS = 140;

/** The full P8.2 chat: a launcher + panel (or an inline region) that mints a
 * visitor session, opens the crew thread, and streams replies over SSE. The
 * transcript, composer, streaming, markdown, and the display modes all live
 * here; the mount/theming seam is set up in `bootstrap.tsx`. */
export function Widget({ config, apiBase }: WidgetProps) {
  const widgetId = config.widget_id;
  const mode: WidgetMode = config.config.mode ?? 'bubble';
  const inline = mode === 'inline';
  const title = config.config.title || config.name;
  const greeting = config.config.greeting || 'How can we help?';
  const placeholder = config.config.placeholder || 'Type a message…';
  // T3.4: the only reader of `transparency` (declared since T0.1, unused
  // until Phase 3). Phases 1-2 stay unconditional at both tiers — only the
  // Phase 3 pieces (StepIndicator, GuardrailNotice) gate on this.
  const transparency: WidgetTransparency = config.config.transparency ?? 'minimal';

  const [open, setOpen] = useState(inline);
  const [expanded, setExpanded] = useState(false);
  // The panel stays mounted for `PANEL_EXIT_MS` after a close so its exit
  // animation has something to animate; without this the unmount is a
  // jump-cut. Same shape as `expanded` — pure presentation, no session effect.
  const [closing, setClosing] = useState(false);
  const [unread, setUnread] = useState(0);
  const [cancelling, setCancelling] = useState(false);
  const [chat, setChat] = useState<WidgetChatState>(initialChatState);
  const [sending, setSending] = useState(false);
  const [sessionError, setSessionError] = useState<string | null>(null);

  // Session state is mutable and off the render path (a token roll must not
  // re-render); the follower ref lets a new turn replace the previous stream.
  const tokenRef = useRef<string | null>(null);
  const conversationRef = useRef<string | null>(null);
  const followerRef = useRef<RunFollower | null>(null);
  // The run currently being streamed, so the visitor's "stop" has something to
  // cancel. Off the render path like the rest of the session state.
  const runIdRef = useRef<string | null>(null);
  // Chat midturn message B6: messages sent while the assistant was still
  // answering, each waiting behind that turn under a run of its own, oldest
  // first. The followed run's end moves on to the next.
  const queueRef = useRef<{ runId: string; messageId: string }[]>([]);
  // Set by "New chat" (below); consumed by the next `ensureSession` call so
  // the reopened thread is genuinely new rather than the visitor's latest.
  const forceNewConversationRef = useRef(false);
  // Bumped by "New chat". A turn's async chain (session mint, conversation
  // open, message send, SSE stream) captures the epoch it started under and
  // checks it after every await: a turn that was in flight when "New chat"
  // reset the transcript must not write a stale token/conversation/reply
  // into the fresh thread once its now-irrelevant network calls resolve.
  const chatEpochRef = useRef(0);
  const closeTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => () => followerRef.current?.close(), []);
  useEffect(() => () => { if (closeTimerRef.current) clearTimeout(closeTimerRef.current); }, []);

  // Unread badge: an assistant turn finished while the panel was closed. Keyed
  // off the identity of the newest *finished* assistant bubble rather than off
  // a raw `run_complete` — a replayed or duplicated event folds into the same
  // message and so cannot inflate the count, and a status edge would be missed
  // entirely when several SSE events land in one render batch. Streaming
  // bubbles are excluded so the badge appears once, when the turn is actually
  // readable, not on its first token.
  const lastFinishedRef = useRef<string | null>(null);
  useEffect(() => {
    let finishedId: string | null = null;
    for (let i = chat.messages.length - 1; i >= 0; i -= 1) {
      const message = chat.messages[i];
      if (message.role === 'assistant' && !message.streaming) {
        finishedId = message.id;
        break;
      }
    }
    if (finishedId === lastFinishedRef.current) return;
    lastFinishedRef.current = finishedId;
    if (!open && finishedId !== null) setUnread((n) => n + 1);
  }, [chat.messages, open]);

  const openPanel = useCallback(() => {
    if (closeTimerRef.current) {
      clearTimeout(closeTimerRef.current);
      closeTimerRef.current = null;
    }
    setClosing(false);
    setUnread(0);
    setOpen(true);
  }, []);

  const closePanel = useCallback(() => {
    if (closeTimerRef.current) return; // a close is already animating out
    setClosing(true);
    closeTimerRef.current = setTimeout(() => {
      closeTimerRef.current = null;
      setClosing(false);
      setOpen(false);
      setExpanded(false);
    }, PANEL_EXIT_MS);
  }, []);

  const ensureSession = useCallback(async (): Promise<{ token: string; conversationId: string }> => {
    if (tokenRef.current && conversationRef.current) {
      return { token: tokenRef.current, conversationId: conversationRef.current };
    }
    const epoch = chatEpochRef.current;
    const forceNew = forceNewConversationRef.current;
    forceNewConversationRef.current = false;
    const session = await createSession(apiBase, widgetId, loadVisitorId(widgetId));
    const conversationId = await openConversation(apiBase, widgetId, session.token, forceNew);
    // Only adopt this session/conversation as "current" if no "New chat"
    // superseded it while these requests were in flight — otherwise a slow
    // pre-reset turn would resurrect the old thread right after the reset.
    if (chatEpochRef.current === epoch) {
      tokenRef.current = session.token;
      saveVisitorId(widgetId, session.visitorId);
      conversationRef.current = conversationId;
    }
    return { token: session.token, conversationId };
  }, [apiBase, widgetId]);

  // Widget expand button + new chat button, shipped by default for every
  // widget (not a builder config option): "expand" toggles the panel to a
  // fullscreen overlay regardless of the configured mode; "new chat" clears
  // the visible transcript and hands the visitor a genuinely fresh thread on
  // their next message instead of the one the widget would otherwise reuse.
  const toggleExpand = useCallback(() => setExpanded((v) => !v), []);

  const startNewChat = useCallback(() => {
    chatEpochRef.current += 1;
    followerRef.current?.close();
    followerRef.current = null;
    conversationRef.current = null;
    runIdRef.current = null;
    queueRef.current = [];
    forceNewConversationRef.current = true;
    setSending(false);
    setSessionError(null);
    setChat(initialChatState());
  }, []);

  // Stream one turn's run. When it ends, the server is starting the next
  // queued turn, if any: follow that one, with its message joining the
  // transcript. A message the running turn took as its reply leaves the queue.
  const follow = useCallback(
    (runId: string, epoch: number): void => {
      runIdRef.current = runId;
      followerRef.current?.close();
      setChat((current) => followNextRun(current));
      followerRef.current = followRun(
        async (after) =>
          streamUrl(
            apiBase,
            widgetId,
            await mintStreamTicket(apiBase, widgetId, tokenRef.current ?? '', runId),
            runId,
            after,
          ),
        {
          onEvent: (data) => {
            if (chatEpochRef.current !== epoch) return;
            const status = data as { event?: string; status?: string; message_id?: string };
            if (status.event === 'message_status' && status.status === 'delivered') {
              queueRef.current = queueRef.current.filter((q) => q.messageId !== status.message_id);
            }
            setChat((current) => applyWidgetEvent(current, data, transparency));
          },
          onTerminal: () => {
            if (chatEpochRef.current !== epoch) return;
            const [next, ...rest] = queueRef.current;
            if (!next) return;
            queueRef.current = rest;
            setChat((current) => ({ ...unqueueMessage(current, next.messageId), status: 'running' }));
            followRef.current(next.runId, epoch);
          },
        },
      );
    },
    [apiBase, widgetId, transparency],
  );
  // `follow` calls itself from a turn's end; the ref breaks the cycle.
  const followRef = useRef(follow);
  followRef.current = follow;

  const send = useCallback(
    async (raw: string, attachments: AttachmentRef[]) => {
      const content = raw.trim();
      if ((!content && attachments.length === 0) || sending) return;
      const epoch = chatEpochRef.current;
      setSessionError(null);
      const names = attachments.map((a) => a.name);
      setChat((current) => appendUserMessage(current, content, names));
      setSending(true);
      try {
        const { token, conversationId } = await ensureSession();
        if (chatEpochRef.current !== epoch) return; // superseded by "New chat"
        const result = await sendMessage(
          apiBase,
          widgetId,
          token,
          conversationId,
          content,
          attachments,
          newClientMessageId(),
        );
        if (chatEpochRef.current !== epoch) return; // superseded by "New chat"
        if (result.token) tokenRef.current = result.token;
        const messageId = result.messageId ?? result.runId;
        const disposition = result.disposition ?? 'started';
        if (disposition !== 'started' && disposition !== 'resumed') {
          // Queued behind the turn still answering: keep following that one.
          queueRef.current = [...queueRef.current, { runId: result.runId, messageId }];
          setChat((current) => settleUserMessage(current, content, messageId, true));
          return;
        }
        setChat((current) => settleUserMessage(current, content, messageId, false));
        if (result.runId !== runIdRef.current) follow(result.runId, epoch);
      } catch {
        if (chatEpochRef.current === epoch) {
          setSessionError('Sorry — the assistant is unavailable right now. Please try again.');
          setChat((current) => ({ ...current, status: 'error' }));
        }
      } finally {
        if (chatEpochRef.current === epoch) setSending(false);
      }
    },
    [apiBase, widgetId, ensureSession, sending, follow],
  );

  // Upload one file for the next turn (P8.7): mint/reuse the session, then hand
  // the ref back to the composer for its chip list. A rejected upload throws a
  // `WidgetApiError` carrying the server's plain-language reason.
  const upload = useCallback(
    async (file: File): Promise<AttachmentRef> => {
      const { token } = await ensureSession();
      return uploadFile(apiBase, widgetId, token, file);
    },
    [apiBase, widgetId, ensureSession],
  );

  // Answering an `input` interrupt by tapping a choice: retire the buttons
  // first so a double-tap cannot fire twice, then send the choice down the
  // ordinary path — it is a real message on the run, no different from the
  // visitor having typed those words themselves.
  const chooseAnswer = useCallback(
    (choice: string) => {
      setChat((current) => resolveInterrupt(current, choice));
      void send(choice, []);
    },
    [send],
  );

  // The visitor's "stop". Withdrawing their own request is an authority they
  // genuinely hold, unlike approving the tool call the run may be parked on.
  const cancel = useCallback(async () => {
    const token = tokenRef.current;
    const runId = runIdRef.current;
    if (!token || !runId) return;
    setCancelling(true);
    try {
      await cancelRun(apiBase, widgetId, token, runId);
    } catch {
      // The run keeps streaming and `run_complete` will land normally; a failed
      // stop is not worth an error bubble the visitor cannot act on.
    } finally {
      setCancelling(false);
    }
  }, [apiBase, widgetId]);

  const last = chat.messages[chat.messages.length - 1];
  const streamingAssistant = last?.role === 'assistant' && last.streaming === true;
  const showTyping =
    !sessionError &&
    !chat.interrupt &&
    (sending || chat.status === 'running' || chat.status === 'awaiting') &&
    !streamingAssistant;

  if (inline) {
    return (
      <Panel
        mode={mode}
        title={title}
        greeting={greeting}
        placeholder={placeholder}
        messages={chat.messages}
        showTyping={showTyping}
        transparency={transparency}
        step={chat.step}
        notice={chat.notice}
        error={sessionError ?? chat.error}
        sending={sending}
        onSend={send}
        onUpload={upload}
        interrupt={chat.interrupt}
        onChoose={chooseAnswer}
        onCancel={cancel}
        cancelling={cancelling}
        onClose={null}
        closing={false}
        expanded={expanded}
        onToggleExpand={toggleExpand}
        onNewChat={startNewChat}
      />
    );
  }

  return (
    <>
      {open && (
        <Panel
          mode={mode}
          title={title}
          greeting={greeting}
          placeholder={placeholder}
          messages={chat.messages}
          showTyping={showTyping}
          transparency={transparency}
          step={chat.step}
          notice={chat.notice}
          error={sessionError ?? chat.error}
          sending={sending}
          onSend={send}
          onUpload={upload}
          interrupt={chat.interrupt}
          onChoose={chooseAnswer}
          onCancel={cancel}
          cancelling={cancelling}
          onClose={closePanel}
          closing={closing}
          expanded={expanded}
          onToggleExpand={toggleExpand}
          onNewChat={startNewChat}
        />
      )}
      <button
        class="tt-launcher"
        aria-label={open ? 'Close chat' : `Open ${title}`}
        aria-expanded={open}
        onClick={() => (open && !closing ? closePanel() : openPanel())}
      >
        <ChatIcon />
        {!open && unread > 0 && (
          <span class="tt-unread" aria-label={`${unread} new ${unread === 1 ? 'message' : 'messages'}`}>
            {unread > 9 ? '9+' : unread}
          </span>
        )}
      </button>
    </>
  );
}

interface PanelProps {
  mode: WidgetMode;
  title: string;
  greeting: string;
  placeholder: string;
  messages: WidgetChatMessage[];
  showTyping: boolean;
  transparency: WidgetTransparency;
  step: WidgetStep | null;
  notice: string | null;
  error: string | null;
  sending: boolean;
  onSend: (content: string, attachments: AttachmentRef[]) => void;
  onUpload: (file: File) => Promise<AttachmentRef>;
  interrupt: WidgetInterrupt | null;
  onChoose: (choice: string) => void;
  onCancel: () => void;
  cancelling: boolean;
  onClose: (() => void) | null;
  closing: boolean;
  expanded: boolean;
  onToggleExpand: () => void;
  onNewChat: () => void;
}

function Panel(props: PanelProps) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const panelClass =
    `tt-panel tt-${props.mode}` +
    (props.expanded ? ' tt-expanded' : '') +
    (props.closing ? ' tt-closing' : '');

  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [props.messages, props.showTyping, props.step, props.notice]);

  return (
    <div class={panelClass} role="dialog" aria-label={props.title}>
      <div class="tt-header">
        <span class="tt-title">{props.title}</span>
        <div class="tt-header-actions">
          <button class="tt-newchat" aria-label="Start a new chat" title="New chat" onClick={props.onNewChat}>
            <NewChatIcon />
          </button>
          {props.mode !== 'fullscreen' && (
            <button
              class="tt-expand"
              aria-label={props.expanded ? 'Collapse' : 'Expand'}
              aria-pressed={props.expanded}
              title={props.expanded ? 'Collapse' : 'Expand'}
              onClick={props.onToggleExpand}
            >
              {props.expanded ? <CollapseIcon /> : <ExpandIcon />}
            </button>
          )}
          {props.onClose && (
            <button class="tt-close" aria-label="Close" onClick={props.onClose}>
              ×
            </button>
          )}
        </div>
      </div>
      <div class="tt-body" ref={scrollRef}>
        {props.messages.length === 0 ? (
          <p class="tt-greeting">{props.greeting}</p>
        ) : (
          <div class="tt-messages">
            {props.messages.map((message) =>
              message.role === 'user' ? (
                <div
                  key={message.id}
                  class={`tt-msg tt-msg-user${message.queued ? ' tt-msg-queued' : ''}`}
                >
                  {message.content && <span>{message.content}</span>}
                  {message.queued && <span class="tt-queued">Queued</span>}
                  {message.attachments && message.attachments.length > 0 && (
                    <div class="tt-msg-files">
                      {message.attachments.map((name, i) => (
                        <span key={i} class="tt-file-chip">
                          <PaperclipIcon />
                          {name}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              ) : (
                <AssistantMessage key={message.id} message={message} />
              ),
            )}
          </div>
        )}
        {props.transparency === 'grounded' && props.notice && (
          <GuardrailNotice text={props.notice} />
        )}
        {props.interrupt && (
          <InterruptView
            interrupt={props.interrupt}
            onChoose={props.onChoose}
            onCancel={props.onCancel}
            cancelling={props.cancelling}
          />
        )}
        {props.showTyping &&
          (props.transparency === 'grounded' && props.step ? (
            <StepIndicator step={props.step} />
          ) : (
            <TypingIndicator />
          ))}
        {props.error && <p class="tt-error">{props.error}</p>}
      </div>
      <Composer
        placeholder={props.placeholder}
        disabled={props.sending}
        onSend={props.onSend}
        onUpload={props.onUpload}
      />
    </div>
  );
}

function AssistantMessage({ message }: { message: WidgetChatMessage }) {
  // Assistant replies render as sanitized markdown (SEC-E4). A still-streaming
  // bubble shows the caret via CSS. E2: cited `[n]` markers name their source.
  const citations = message.citations;
  const html = useMemo(
    () =>
      renderMarkdown(
        message.content,
        citations?.length ? new Map(citations.map((c) => [c.n, citationLabel(c)])) : undefined,
      ),
    [message.content, citations],
  );
  // 5.7: the cited source a marker click opened, shown under the answer.
  const [opened, setOpened] = useState<number | null>(null);
  const shown = opened === null ? undefined : citations?.find((c) => c.n === opened);
  const body = (
    <div
      class={`tt-msg tt-msg-assistant${message.streaming ? ' tt-streaming' : ''}`}
      dangerouslySetInnerHTML={{ __html: html }}
      onClick={(event) => {
        const marker = (event.target as Element | null)?.closest?.('[data-cite]');
        if (!marker) return;
        const n = Number(marker.getAttribute('data-cite'));
        setOpened((current) => (current === n ? null : n));
      }}
    />
  );
  if (!citations?.length) return body;
  return (
    <div class="tt-cited">
      {body}
      {shown ? (
        <div class="tt-cite-pop" role="note" aria-label={`Source ${shown.n}`}>
          {safeLink(shown.uri) ? (
            <a href={shown.uri} target="_blank" rel="noopener noreferrer nofollow">
              {citationLabel(shown)}
            </a>
          ) : (
            <strong>{citationLabel(shown)}</strong>
          )}
          {shown.snippet ? <p class="tt-source-snippet">{shown.snippet}</p> : null}
          <button type="button" class="tt-cite-close" onClick={() => setOpened(null)}>
            Close
          </button>
        </div>
      ) : null}
      <details class="tt-sources">
        <summary>
          {citations.length === 1 ? '1 source' : `${citations.length} sources`}
        </summary>
        <ol>
          {citations.map((c) => (
            <li key={c.n} value={c.n}>
              {safeLink(c.uri) ? (
                <a href={c.uri} target="_blank" rel="noopener noreferrer nofollow">
                  {citationLabel(c)}
                </a>
              ) : (
                <span>{citationLabel(c)}</span>
              )}
              {safeLink(c.image_ref) ? (
                <>
                  {' · '}
                  <a href={c.image_ref} target="_blank" rel="noopener noreferrer nofollow">
                    View page
                  </a>
                </>
              ) : null}
              {c.snippet ? <p class="tt-source-snippet">{c.snippet}</p> : null}
            </li>
          ))}
        </ol>
      </details>
    </div>
  );
}

/** Only http(s) links leave the widget; anything else renders as text. */
function safeLink(url: string | undefined): url is string {
  return typeof url === 'string' && /^https?:\/\//i.test(url);
}

interface InterruptViewProps {
  interrupt: WidgetInterrupt;
  onChoose: (choice: string) => void;
  onCancel: () => void;
  cancelling: boolean;
}

/** What a parked run looks like to a visitor. Both kinds get an honest,
 *  specific affordance instead of the generic typing dot they shared before —
 *  but only the `input` kind gets a way to *answer*. An `approval` gate is an
 *  operator reviewing a side-effecting tool call that this visitor's own
 *  message triggered; letting them wave it through would defeat the control
 *  (SEC-F3), so there is deliberately no approve/reject/edit affordance here
 *  at any transparency tier. What they do get is the truth about the wait and
 *  a way out of it. */
function InterruptView({ interrupt, onChoose, onCancel, cancelling }: InterruptViewProps) {
  if (interrupt.kind === 'approval') {
    return (
      <div class="tt-notice" role="status">
        <span class="tt-notice-text">Checking with our team before going ahead — this may take a moment.</span>
        <button type="button" class="tt-cancel" disabled={cancelling} onClick={onCancel}>
          {cancelling ? 'Cancelling…' : 'Cancel this request'}
        </button>
      </div>
    );
  }
  if (interrupt.chosen !== undefined) {
    return <div class="tt-chosen">You chose: {interrupt.chosen}</div>;
  }
  if (!interrupt.choices) return null; // free-text answer; the composer has it
  return (
    <div class="tt-choices">
      {interrupt.choices.map((choice) => (
        <button key={choice} type="button" class="tt-choice" onClick={() => onChoose(choice)}>
          {choice}
        </button>
      ))}
    </div>
  );
}

function TypingIndicator() {
  return (
    <div class="tt-typing" aria-label="Assistant is typing">
      <span></span>
      <span></span>
      <span></span>
    </div>
  );
}

/** T3.1, `'grounded'` tier only: replaces `TypingIndicator` with the crew's
 *  current step. Not a trace log — one line, current presence only. The
 *  `key` forces Preact to remount the label on every change so its entrance
 *  animation (`tt-step-label`'s `tt-msg-in`, the same CSS-only pattern every
 *  other "something happened" affordance uses) replays as a crossfade
 *  between successive steps rather than a jump-cut — no JS animation. */
function StepIndicator({ step }: { step: WidgetStep }) {
  return (
    <div class="tt-step" role="status" aria-label={step.label}>
      <span class="tt-step-dot"></span>
      <span key={step.label} class="tt-step-label">
        {step.label}
      </span>
    </div>
  );
}

/** T3.2, `'grounded'` tier only: the async-guardrail swap made visible,
 *  one non-alarming line, using the same entrance pattern as the approval
 *  banner (`tt-notice`'s `tt-msg-in`) for consistency across every
 *  "something happened" affordance. */
function GuardrailNotice({ text }: { text: string }) {
  return (
    <div class="tt-guardrail-notice" role="status">
      {text}
    </div>
  );
}

interface ComposerProps {
  placeholder: string;
  disabled: boolean;
  onSend: (content: string, attachments: AttachmentRef[]) => void;
  onUpload: (file: File) => Promise<AttachmentRef>;
}

// The upload allowlist mirrors the server (P8.7); it just narrows the native
// file picker — the server is the authority and rejects anything else (415).
const UPLOAD_ACCEPT =
  'image/png,image/jpeg,image/gif,image/webp,text/plain,text/markdown,text/csv,.md,.csv,application/pdf';

function Composer({ placeholder, disabled, onUpload, onSend }: ComposerProps) {
  const [value, setValue] = useState('');
  const [attachments, setAttachments] = useState<AttachmentRef[]>([]);
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  const submit = () => {
    const content = value.trim();
    if ((!content && attachments.length === 0) || uploading) return;
    onSend(content, attachments);
    setValue('');
    setAttachments([]);
    setUploadError(null);
  };

  const pickFiles = async (files: FileList | null) => {
    if (!files || files.length === 0) return;
    setUploadError(null);
    setUploading(true);
    try {
      for (const file of Array.from(files)) {
        const ref = await onUpload(file);
        setAttachments((current) => [...current, ref]);
      }
    } catch (error) {
      setUploadError(
        error instanceof WidgetApiError ? error.message : 'That file could not be attached.',
      );
    } finally {
      setUploading(false);
      if (fileRef.current) fileRef.current.value = '';
    }
  };

  return (
    <form
      class="tt-composer"
      onSubmit={(event) => {
        event.preventDefault();
        submit();
      }}
    >
      {(attachments.length > 0 || uploadError) && (
        <div class="tt-attachments">
          {attachments.map((att) => (
            <span key={att.id} class="tt-file-chip">
              <PaperclipIcon />
              {att.name}
              <button
                type="button"
                class="tt-file-remove"
                aria-label={`Remove ${att.name}`}
                onClick={() => setAttachments((current) => current.filter((a) => a.id !== att.id))}
              >
                ×
              </button>
            </span>
          ))}
          {uploadError && <span class="tt-file-error">{uploadError}</span>}
        </div>
      )}
      <div class="tt-composer-row">
        <input
          ref={fileRef}
          type="file"
          class="tt-file-input"
          accept={UPLOAD_ACCEPT}
          multiple
          onChange={(event) => void pickFiles((event.target as HTMLInputElement).files)}
        />
        <button
          type="button"
          class="tt-attach"
          aria-label="Attach a file"
          disabled={disabled || uploading}
          onClick={() => fileRef.current?.click()}
        >
          <PaperclipIcon />
        </button>
        <textarea
          class="tt-input"
          rows={1}
          placeholder={placeholder}
          value={value}
          onInput={(event) => setValue((event.target as HTMLTextAreaElement).value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter' && !event.shiftKey) {
              event.preventDefault();
              submit();
            }
          }}
        />
        <button
          class="tt-send"
          type="submit"
          aria-label="Send"
          disabled={disabled || uploading || (value.trim() === '' && attachments.length === 0)}
        >
          <SendIcon />
        </button>
      </div>
    </form>
  );
}

function ChatIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
      <path
        d="M21 11.5a8.38 8.38 0 0 1-8.5 8.5 8.5 8.5 0 0 1-3.8-.9L3 21l1.9-5.7A8.38 8.38 0 0 1 4 11.5 8.5 8.5 0 0 1 12.5 3 8.38 8.38 0 0 1 21 11.5z"
        stroke-linecap="round"
        stroke-linejoin="round"
      />
    </svg>
  );
}

function PaperclipIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
      <path
        d="M21.44 11.05 12.25 20.24a5.5 5.5 0 0 1-7.78-7.78l9.19-9.19a3.5 3.5 0 0 1 4.95 4.95l-9.2 9.19a1.5 1.5 0 0 1-2.12-2.12l8.49-8.49"
        stroke-linecap="round"
        stroke-linejoin="round"
      />
    </svg>
  );
}

function SendIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
      <path d="M22 2 11 13M22 2l-7 20-4-9-9-4 20-7z" stroke-linecap="round" stroke-linejoin="round" />
    </svg>
  );
}

function NewChatIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
      <path d="M12 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7" stroke-linecap="round" stroke-linejoin="round" />
      <path
        d="M18.375 2.625a1.917 1.917 0 0 1 2.712 2.712l-8.577 8.577a2 2 0 0 1-.844.503l-2.834.81a.5.5 0 0 1-.62-.62l.81-2.834a2 2 0 0 1 .503-.844z"
        stroke-linecap="round"
        stroke-linejoin="round"
      />
    </svg>
  );
}

function ExpandIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
      <polyline points="15 3 21 3 21 9" stroke-linecap="round" stroke-linejoin="round" />
      <polyline points="9 21 3 21 3 15" stroke-linecap="round" stroke-linejoin="round" />
      <line x1="21" y1="3" x2="14" y2="10" stroke-linecap="round" />
      <line x1="3" y1="21" x2="10" y2="14" stroke-linecap="round" />
    </svg>
  );
}

function CollapseIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
      <polyline points="4 14 10 14 10 20" stroke-linecap="round" stroke-linejoin="round" />
      <polyline points="20 10 14 10 14 4" stroke-linecap="round" stroke-linejoin="round" />
      <line x1="14" y1="10" x2="21" y2="3" stroke-linecap="round" />
      <line x1="3" y1="21" x2="10" y2="14" stroke-linecap="round" />
    </svg>
  );
}
