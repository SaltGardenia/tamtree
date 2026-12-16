import type { ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';

/* Meridian rule 05 — status is an edge.

   A 3px bar down the left of a card or row is what lets a list of forty records
   be scanned for trouble at a glance. The alternative, a badge on every row,
   costs forty badges competing for attention and still reads slower. With the
   edge carrying the state, the badge beside it is free to say something the
   colour cannot ("Quarantined", "Never synced").

   Rendered as a pseudo-element so it hugs the container's own rounded corner
   and needs no extra box in the layout. It is drawn as the *left border* of a
   pseudo stretched over the whole box, not as a 3px-wide filled bar: a bar has
   its own square corners, which cut straight across a 14px card radius and
   poke out of the card's silhouette at the top and bottom left. A border
   follows `border-radius` natively, so the edge tapers into the corner exactly
   where the card's own border does. `rounded-[inherit]` picks up whatever
   radius the container has — 0 for a table cell, which renders as before. */
export type EdgeTone = 'neutral' | 'good' | 'warn' | 'danger' | 'running' | 'live' | 'brand';

/* `neutral` is transparent. A grey bar on every
   card and row in a calm list read as a stray heavy border, not as a status,
   and it diluted the coloured edges that do mean something. The 3px is still
   reserved, so content does not shift when a record's tone changes. */
const TONE: Record<EdgeTone, string> = {
  neutral: 'before:border-l-transparent',
  good: 'before:border-l-good',
  warn: 'before:border-l-warn',
  danger: 'before:border-l-danger',
  running: 'before:border-l-running',
  live: 'before:border-l-live',
  brand: 'before:border-l-brand',
};

/** The class string, for callers that own their own element (a `<tr>`, a card
 *  that is already a link). Pair with `pl-[19px]` so content clears the bar. */
export function statusEdge(tone: EdgeTone = 'neutral'): string {
  return cn(
    'relative before:pointer-events-none before:absolute before:inset-0',
    'before:rounded-[inherit] before:border-l-[3px] before:content-[""]',
    TONE[tone],
  );
}

export interface StatusEdgeProps {
  tone?: EdgeTone;
  className?: string;
  children: ReactNode;
}

/** The wrapper form, for callers that just want a bordered block with an edge. */
export function StatusEdge({ tone = 'neutral', className, children }: StatusEdgeProps) {
  return <div className={cn(statusEdge(tone), className)}>{children}</div>;
}
