/**
 * One search hit's shared marks — the palette's rows and the `/search` page
 * render a hit with the same snippet and the same pill.
 *
 * Snippets arrive HTML-escaped with `<mark>` as the only tag and are still
 * rendered as text nodes and `<mark>` elements, never as HTML.
 */

import { snippetParts, type RecentHit, type SearchHit } from '../lib/api/search';

export function metaPill(hit: SearchHit | RecentHit): string | null {
  if (hit.kind === 'run' && typeof hit.meta.status === 'string') return hit.meta.status;
  if (hit.kind === 'flow' && hit.meta.live === true) return 'Live';
  return null;
}

export function Snippet({ html }: { html: string }) {
  return (
    <>
      {snippetParts(html).map((part, i) =>
        part.marked ? (
          <mark key={i} className="rounded-sm bg-brand-soft px-[1px] text-brand-ink">
            {part.text}
          </mark>
        ) : (
          <span key={i}>{part.text}</span>
        ),
      )}
    </>
  );
}
