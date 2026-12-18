import type { ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';

/* Page-local chrome for the foundations page — the brand-book register.
 *
 * Deliberately NOT in `components/ui`: the oversized numbered section heads and
 * display type exist to present the system, not to be part of it. A component
 * that only ever appears on one page is not a primitive, and putting it in the
 * shared library would be the first crack in the rule that library enforces.
 */

export function Eyebrow({ muted, children }: { muted?: boolean; children: ReactNode }) {
  return (
    <div
      className={cn(
        'text-xs font-bold tracking-[0.14em] uppercase',
        muted ? 'text-ink-3' : 'text-brand',
      )}
    >
      {children}
    </div>
  );
}

export interface SectionProps {
  id: string;
  /** Two digits — the page is a numbered document, and the numbers are the index. */
  num: string;
  kicker: string;
  eyebrow: string;
  title: string;
  lede: ReactNode;
  children: ReactNode;
}

export function FSection({ id, num, kicker, eyebrow, title, lede, children }: SectionProps) {
  return (
    <section
      id={id}
      /* The command bar is sticky, so a jump-nav link that scrolls a section
         flush to the top of the viewport would otherwise put the heading
         underneath it. */
      className="mt-16 scroll-mt-[calc(var(--bar-h)+20px)] first:mt-0"
    >
      <div className="mb-6 grid grid-cols-[64px_minmax(0,1fr)] gap-6 border-b border-line pb-4 sm:grid-cols-[96px_minmax(0,1fr)]">
        <div className="pt-1 text-right">
          <div className="text-[clamp(40px,5vw,64px)] leading-none font-bold tracking-[-0.04em] tabular-nums text-brand">
            {num}
          </div>
          <div className="mt-1.5 text-xs font-bold tracking-[0.14em] text-ink-3 uppercase">
            {kicker}
          </div>
        </div>
        <div>
          <Eyebrow muted>{eyebrow}</Eyebrow>
          <h2 className="mt-1.5 mb-2.5 text-[clamp(24px,3vw,32px)] leading-[1.12] font-[680] tracking-[-0.022em] text-ink">
            {title}
          </h2>
          <p className="max-w-[64ch] text-base leading-[1.55] text-ink-2">{lede}</p>
        </div>
      </div>
      {children}
    </section>
  );
}

/** A named specimen block within a section. */
export function Specimen({
  title,
  code,
  note,
  children,
}: {
  title: string;
  code?: string;
  note?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className="mt-8 first:mt-0">
      <div className="mb-4 flex flex-wrap items-baseline gap-3.5">
        <h3 className="text-lg font-[640] tracking-[-0.01em] text-ink">{title}</h3>
        {code && <span className="font-mono text-xs text-ink-3">{code}</span>}
        {note && (
          <span className="ml-auto max-w-[42ch] text-right text-xs text-ink-3">{note}</span>
        )}
      </div>
      {children}
    </div>
  );
}

/** The surface a specimen is shown on. */
export function Stage({
  tint,
  flush,
  className,
  children,
}: {
  tint?: boolean;
  flush?: boolean;
  className?: string;
  children: ReactNode;
}) {
  return (
    <div
      className={cn(
        'rounded border border-line',
        tint ? 'bg-nested' : 'bg-surface',
        flush ? 'p-0' : 'p-7',
        className,
      )}
    >
      {children}
    </div>
  );
}

/** The footnote under a stage — why the thing above is shaped the way it is. */
export function StageNote({ children }: { children: ReactNode }) {
  return (
    <div className="mt-4 rounded border border-line bg-nested px-5 py-4 text-sm leading-[1.55] text-ink-2">
      {children}
    </div>
  );
}

export function Row({ className, children }: { className?: string; children: ReactNode }) {
  return <div className={cn('flex flex-wrap items-center gap-3', className)}>{children}</div>;
}
