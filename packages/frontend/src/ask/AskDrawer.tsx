/**
 * Ask entry points and an empty drawer (mockup's `<aside class="drawer">`,
 * scope-reduced 2026-07-26: the real Ask experience — thread, tools,
 * citations, proposals — is its own piece of work.
 * This ships only the shell that work builds on.
 *
 * Deliberately not `SlidePanel`: `SlidePanel` is modal-shaped (`aria-modal`,
 * closes the loop on the page behind it) and has three existing consumers
 * elsewhere in the app, so changing its behaviour to non-modal would move
 * their floor too. This drawer must stay non-modal — once citations land, a
 * click on the page behind it (e.g. jumping to a cited rule) has to keep
 * working — so it gets its own component, sharing only the focus-trap and
 * scroll-lock hooks `SlidePanel`/`Modal` already use.
 *
 * Mounted once at `AppShell`, not per-page, so it survives route changes —
 * the sidebar's whole reason for the mount-point contract.
 */

import { Send, Sparkles, X } from 'lucide-react';
import { useEffect, useLayoutEffect, useRef, useState } from 'react';

import { Button, Textarea } from '../components/ui';

import { useFocusTrap } from '../lib/focus-trap';
import { useBodyScrollLock } from '../lib/scroll-lock';
import type { AskRequest } from './request';

export interface AskDrawerProps {
  isOpen: boolean;
  onClose: () => void;
  /** What the opener asked for; a new object each time Ask is opened. */
  request?: AskRequest;
}

export function AskDrawer({ isOpen, onClose, request }: AskDrawerProps) {
  // The opener's question lands in the composer each time Ask is opened,
  // replacing whatever was left there, so "Ask about this" always shows
  // the question that was clicked.
  const [draft, setDraft] = useState('');
  useEffect(() => {
    if (isOpen) setDraft(request?.question ?? '');
  }, [isOpen, request]);
  const panelRef = useRef<HTMLDivElement>(null);
  const restoreFocusRef = useRef<HTMLElement | null>(null);
  useBodyScrollLock(isOpen);
  useFocusTrap(isOpen, panelRef);

  useEffect(() => {
    if (!isOpen) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [isOpen, onClose]);

  // Return focus to whatever opened the drawer when it closes (same intent
  // as SlidePanel/Modal's own version of this). Has to be a layout effect,
  // not a plain one: `useFocusTrap`'s auto-focus-first-element effect is
  // declared above this and also fires on the same `isOpen` transition, and
  // passive effects (`useEffect`) run in declaration order — a plain effect
  // here would read `document.activeElement` *after* the trap had already
  // moved focus onto the panel, saving the panel's own close button as the
  // thing to restore focus to instead of whatever really opened the drawer.
  // Layout effects run before passive ones regardless of declaration order,
  // so this captures the true opener first.
  useLayoutEffect(() => {
    if (!isOpen) return;
    restoreFocusRef.current = document.activeElement as HTMLElement | null;
    return () => restoreFocusRef.current?.focus?.();
  }, [isOpen]);

  if (!isOpen) return null;

  return (
    <>
      <div
        className="fixed inset-0 z-[69] bg-black/30 animate-[fadeIn_150ms_ease_forwards]"
        role="presentation"
        onClick={onClose}
      />
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="false"
        aria-label="Ask about Tamtree"
        className="fixed inset-y-0 right-0 z-[70] flex w-[min(486px,100vw)] flex-col border-l border-line-2 bg-surface shadow-pop animate-[slideInRight_250ms_ease_forwards]"
      >
        {/* Decision 0a: glass on floating layers only — here, just the header. */}
        <div className="glass flex items-start gap-2.5 border-b border-line px-4 py-3.5">
          <Sparkles className="mt-0.5 h-[18px] w-[18px] shrink-0 text-brand" aria-hidden />
          <div className="min-w-0 flex-1 text-base font-semibold text-ink">Ask</div>
          <button
            type="button"
            aria-label="Close"
            className="shrink-0 rounded-full p-1.5 text-ink-3 hover:bg-hover hover:text-ink"
            onClick={onClose}
          >
            <X className="h-4 w-4" aria-hidden />
          </button>
        </div>
        <div className="flex-1 overflow-y-auto p-4 text-sm text-ink-3">
          {request?.context && (
            <p className="mb-3 inline-flex rounded-full bg-brand-soft px-3 py-1 text-sm font-medium text-brand-ink">
              About: {request.context}
            </p>
          )}
          <p>Ask is coming soon.</p>
        </div>
        {/* The composer is real; sending waits for the assistant behind it,
            so Send stays off and says why rather than pretending to answer. */}
        <form
          className="border-t border-line p-3"
          onSubmit={(event) => event.preventDefault()}
        >
          <Textarea
            aria-label="Your question"
            placeholder="Ask anything about this workspace"
            rows={3}
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
          />
          <div className="mt-2 flex items-center justify-between gap-2">
            <span className="text-xs text-ink-3">Answers arrive when the assistant is switched on.</span>
            <Button type="submit" size="sm" disabled aria-label="Send">
              <Send className="h-4 w-4" aria-hidden />
            </Button>
          </div>
        </form>
      </div>
    </>
  );
}
