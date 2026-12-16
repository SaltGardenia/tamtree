/**
 * Composer-only input bar (workflow-composer-redesign). Deliberately not the
 * shared `chat/ChatBubbles.tsx` `ChatInputBar` — that one is a single input +
 * "Send" button shared by `CrewChatPanel`/`SkillRefinePanel`, and this bar's
 * attach/mention affordances and Stop treatment are Composer-specific.
 */

import { AtSign, CornerDownLeft, Paperclip, Square } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';

import { Textarea } from '../../components/ui';
import { cn } from '../../lib/ui/utils';

export interface ComposerInputBarProps {
  enabled: boolean;
  placeholder: string;
  onSend: (content: string) => void;
  pending?: boolean;
  busy?: boolean;
  onStop?: () => void;
  prefill?: { text: string; nonce: number };
}

export function ComposerInputBar({
  enabled,
  placeholder,
  onSend,
  pending,
  busy,
  onStop,
  prefill,
}: ComposerInputBarProps) {
  const [draft, setDraft] = useState('');
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const prefillNonce = prefill?.nonce ?? 0;
  const prefillText = prefill?.text ?? '';

  useEffect(() => {
    if (!prefillNonce) return;
    setDraft(prefillText);
    inputRef.current?.focus();
    // `prefillText` deliberately excluded — the nonce is the signal, so a
    // re-click of the same example does not overwrite what the user typed.
  }, [prefillNonce]);

  const submit = () => {
    const text = draft.trim();
    if (!text || !enabled || pending) return;
    onSend(text);
    setDraft('');
  };

  return (
    /* The field sits on --surface, not the filled --surface-2 well it used to:
       against the panel's own surface the grey read as a disabled block rather
       than something to type into. What says "field" is the hairline, which is
       why it stays --line-2 (the 3:1 border WCAG 1.4.11 asks of a control) and
       firms on hover; the caret then takes it to violet with a ring.
       `focus-within`, not `focus`: the target is the textarea inside. */
    <div
      className={cn(
        'rounded-lg border bg-surface transition-all',
        'focus-within:border-compose focus-within:ring-[3px] focus-within:ring-compose-ring',
        busy ? 'border-compose-soft-2' : 'border-line-2 hover:border-line-strong',
        !enabled && 'opacity-55',
      )}
    >
      <Textarea
        ref={inputRef}
        rows={3}
        className="max-h-48 min-h-[76px] w-full resize-none rounded-none border-0 bg-transparent px-3.5 pt-3.5 pb-1.5 text-sm leading-relaxed shadow-none placeholder:text-ink-3 focus:border-0 focus:shadow-none disabled:cursor-not-allowed disabled:bg-transparent disabled:text-ink-3"
        placeholder={placeholder}
        value={draft}
        onChange={(event) => setDraft(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === 'Enter' && !event.shiftKey) {
            event.preventDefault();
            submit();
          }
        }}
        disabled={!enabled || pending}
      />
      <div className="flex items-center gap-1 px-2 pb-2">
        <button
          type="button"
          title="Attach"
          disabled={!enabled}
          className="grid h-8 w-8 shrink-0 place-items-center rounded-md text-ink-3 hover:bg-surface-2 disabled:pointer-events-none"
        >
          <Paperclip className="h-[17px] w-[17px]" />
        </button>
        <button
          type="button"
          title="Reference a node"
          disabled={!enabled}
          className="flex h-8 shrink-0 items-center gap-1 rounded-md px-2 text-xs font-bold text-ink-3 hover:bg-surface-2 disabled:pointer-events-none"
        >
          <AtSign className="h-4 w-4" />
          Mention
        </button>
        <div className="flex-1" />
        {busy ? (
          <>
            <span aria-hidden className="mr-1 flex items-center gap-1">
              {[0, 1, 2].map((dot) => (
                <span
                  key={dot}
                  className="h-[5px] w-[5px] animate-bounce rounded-full bg-ink-3"
                  style={{ animationDelay: `${dot * 0.15}s` }}
                />
              ))}
            </span>
            <button
              type="button"
              aria-label="Stop"
              title="Stop"
              onClick={onStop}
              className="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-ink shadow-sm hover:bg-ink-2"
            >
              <Square className="h-3 w-3 fill-white text-white" />
            </button>
          </>
        ) : (
          /* Labelled, not a bare arrow. This is the one committing action in
             the panel and the only one that spends a model call; an icon-only
             circle made the primary indistinguishable in weight from the two
             quiet controls beside it. The `↵` is the shortcut, shown where the
             shortcut applies. */
          <button
            type="button"
            onClick={submit}
            disabled={!enabled || pending || !draft.trim()}
            className="flex h-8 shrink-0 items-center gap-1.5 rounded-lg bg-compose-solid px-3 text-xs font-bold text-white hover:bg-compose-hover disabled:pointer-events-none disabled:opacity-45"
          >
            Send
            <CornerDownLeft className="h-3.5 w-3.5" strokeWidth={2.5} aria-hidden />
          </button>
        )}
      </div>
    </div>
  );
}
