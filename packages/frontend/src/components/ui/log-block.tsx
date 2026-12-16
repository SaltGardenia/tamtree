import type { ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';

/* The raw-log surface: mono --t-sm on the inset --nested with --r.

   Scrolls horizontally by default rather than wrapping. A wrapped log line
   silently changes the shape of the output you are trying to read —
   indentation stops meaning nesting, and a stack trace stops looking like one.

   `wrap` is the opt-out, for prose-shaped payloads where a horizontal scroll
   is the worse trade: a model's answer, an error message, a one-line
   expression. Structure is what earns `whitespace-pre`; a paragraph has none
   to protect. */
export function LogBlock({
  wrap,
  className,
  children,
}: {
  wrap?: boolean;
  className?: string;
  children: ReactNode;
}) {
  return (
    <pre
      className={cn(
        'rounded-md bg-nested px-4 py-3 font-mono text-sm leading-[1.65] text-ink-2',
        wrap ? 'break-words whitespace-pre-wrap' : 'overflow-x-auto whitespace-pre',
        className,
      )}
    >
      {children}
    </pre>
  );
}

/** Spans for use inside a `LogBlock` — timestamp, success, failure, and the
 *  key/identifier the line is about. */
export const logSpan = {
  time: 'text-ink-3',
  ok: 'text-good-ink',
  bad: 'text-danger-ink',
  key: 'text-brand-ink',
} as const;
