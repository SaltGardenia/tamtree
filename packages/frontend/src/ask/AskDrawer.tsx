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

import { Sparkles, X } from 'lucide-react';
import { lazy, Suspense, useEffect, useLayoutEffect, useRef } from 'react';

import type { PageHint } from '../lib/assistant';

import { useFocusTrap } from '../lib/focus-trap';
import { useBodyScrollLock } from '../lib/scroll-lock';
import type { AskRequest } from './request';

// The chat brings the run stream and the transcript renderer with it: loaded
// when the drawer first opens, so it stays off every page's first load
// (`check-size`).
const AskChat = lazy(() => import('./AskChat').then((m) => ({ default: m.AskChat })));

export interface AskDrawerProps {
  isOpen: boolean;
  onClose: () => void;
  /** What the opener asked for; a new object each time Ask is opened. */
  request?: AskRequest;
  /** The page behind the drawer, sent with each message as a hint. */
  page?: PageHint;
}

export function AskDrawer({ isOpen, onClose, request, page }: AskDrawerProps) {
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
        {request?.context && (
          <p className="mx-4 mt-3 inline-flex self-start rounded-full bg-brand-soft px-3 py-1 text-sm font-medium text-brand-ink">
            About: {request.context}
          </p>
        )}
        <Suspense fallback={<div className="flex-1 p-4 text-sm text-ink-3">Opening Ask…</div>}>
          <AskChat
            question={request?.question}
            page={page ? { path: page.path, title: request?.context ?? page.title } : undefined}
          />
        </Suspense>
      </div>
    </>
  );
}
