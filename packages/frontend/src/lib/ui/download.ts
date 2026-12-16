/**
 * Hand the browser a file, from data the page already has.
 *
 * The rule for the run detail page is that an action either moves *this*
 * execution along or takes a copy of what it produced — and this is how the
 * copies leave. No request: the items are already in memory (the pane fetched
 * them to draw them), so downloading them must not ask the server for them a
 * second time and must not fail when it is unreachable.
 *
 * `downloadFlowExport` in `templates.ts` does the anchor dance too, over a
 * response body rather than a value. Kept separate rather than generalised:
 * that one is a fetch with an error contract and a server-chosen filename,
 * this one is three lines over a blob the caller owns, and merging them would
 * give one function two error models.
 */

/** Serialise `data` and save it as `filename`. Silent where the browser has no
 *  object URLs (jsdom, an old WebView) rather than throwing at a click. */
export function downloadJson(filename: string, data: unknown): void {
  if (typeof URL?.createObjectURL !== 'function') return;
  const url = URL.createObjectURL(
    new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }),
  );
  try {
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = filename;
    anchor.click();
  } finally {
    URL.revokeObjectURL(url);
  }
}

/** A filename the file system will keep: no separators, no spaces, no case
 *  surprises. `fetch orders` and `fetch/orders` are both `fetch-orders`. */
export function fileSlug(text: string): string {
  return (
    text
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '-')
      .replace(/^-+|-+$/g, '') || 'output'
  );
}

/** Save text the page built (a transcript) as `filename`. Same anchor
 *  dance and the same silence without object URLs as `downloadJson`. */
export function downloadText(filename: string, body: string, type = 'text/markdown'): void {
  if (typeof URL?.createObjectURL !== 'function') return;
  const url = URL.createObjectURL(new Blob([body], { type: `${type};charset=utf-8` }));
  try {
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = filename;
    anchor.click();
  } finally {
    URL.revokeObjectURL(url);
  }
}
