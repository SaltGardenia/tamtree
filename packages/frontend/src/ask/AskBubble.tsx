/**
 * The always-there way into Ask: a round button pinned to the bottom-right
 * corner of every page. Before it, the drawer's only opener was the Trust
 * page's summary chips, so most people never found it.
 *
 * `AppShell` decides when it shows (not on the canvas, which keeps that
 * corner for its own controls, and not while the drawer is already open).
 * It sits under the sticky action bar (`z-40`) on purpose: a form's Save
 * button wins that corner.
 */

import { Sparkles } from 'lucide-react';

export interface AskBubbleProps {
  onOpen: () => void;
}

export function AskBubble({ onOpen }: AskBubbleProps) {
  return (
    <button
      type="button"
      aria-label="Open Ask"
      title="Ask"
      onClick={() => onOpen()}
      className="fixed right-6 bottom-6 z-30 flex h-14 w-14 items-center justify-center rounded-full bg-brand-solid text-ink-inv shadow-pop transition-colors hover:bg-brand-hover active:bg-brand-press focus-visible:ring-2 focus-visible:ring-brand focus-visible:ring-offset-2 focus-visible:outline-none"
    >
      <Sparkles className="h-6 w-6" aria-hidden />
    </button>
  );
}
