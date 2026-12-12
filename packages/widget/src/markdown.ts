// A tiny, allowlist-only markdown renderer for assistant replies (P8.2 /
// SEC-E4). The widget renders model output as HTML, so this is the sanitizer:
// it NEVER passes host/model markup through. Every path escapes the source
// first, then re-introduces only a fixed set of safe tags (`strong`, `em`,
// `code`, `pre`, `a`, `ul`/`ol`/`li`, `br`) with validated attributes — so
// there is no way for `<script>`, an `onerror=` attribute, or a `javascript:`
// URL to reach the DOM. Deliberately small (no external markdown dependency)
// to keep the bundle under the P8.6 budget.

const SAFE_LINK = /^(https?:|mailto:)/i;
// A control-char sentinel that cannot occur in escaped source text, so pulling
// inline-code spans out and restoring them never collides with real content
// (e.g. a bare number in a sentence).
const MARK = String.fromCharCode(0);

/** Escape the five HTML-significant characters. Runs before any formatting, so
 * nothing the model emits can become live markup. */
function escapeHtml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

/** Inline formatting on an already-escaped line. Inline code spans are pulled
 * out first (so `*`/`_`/`[` inside them stay literal) and restored last. */
function inline(escaped: string, citations?: ReadonlyMap<number, string>): string {
  const codeSpans: string[] = [];
  let text = escaped.replace(/`([^`]+)`/g, (_m, code: string) => {
    codeSpans.push(`<code>${code}</code>`);
    return `${MARK}${codeSpans.length - 1}${MARK}`;
  });

  // Links: the label is already escaped; the URL is validated against a
  // protocol allowlist, else the whole thing renders as its literal text.
  text = text.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (whole, label: string, url: string) => {
    if (!SAFE_LINK.test(url)) return whole;
    return `<a href="${url}" target="_blank" rel="noopener noreferrer nofollow">${label}</a>`;
  });

  // E2: `[n]` markers the run actually cited become superscripts naming their
  // source. The label is escaped here (it comes from documents); a number the
  // run did not cite stays literal text.
  if (citations?.size) {
    text = text.replace(/\[(\d{1,3})\](?!\()/g, (whole, n: string) => {
      const label = citations.get(Number(n));
      if (label === undefined) return whole;
      // 5.7: a button, so a click (or Enter) opens the source; the widget
      // reads `data-cite` by event delegation.
      const safe = escapeHtml(label);
      return `<button type="button" class="tt-cite" data-cite="${n}" title="${safe}" aria-label="Source ${n}: ${safe}">[${n}]</button>`;
    });
  }

  text = text
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/(^|[^*])\*([^*]+)\*/g, '$1<em>$2</em>')
    .replace(/(^|[^_])_([^_]+)_/g, '$1<em>$2</em>');

  const restore = new RegExp(`${MARK}(\\d+)${MARK}`, 'g');
  return text.replace(restore, (_m, i: string) => codeSpans[Number(i)]);
}

type Block =
  | { kind: 'p'; lines: string[] }
  | { kind: 'code'; lines: string[] }
  | { kind: 'ul' | 'ol'; items: string[] };

/** Render a markdown string to sanitized HTML. Safe to pass to
 * `dangerouslySetInnerHTML` — the output contains only allowlisted tags. */
export function renderMarkdown(
  source: string,
  citations?: ReadonlyMap<number, string>,
): string {
  const lines = source.replace(/\r\n?/g, '\n').split('\n');
  const blocks: Block[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    // Fenced code block — content is escaped but never formatted.
    if (/^\s*```/.test(line)) {
      const body: string[] = [];
      i += 1;
      while (i < lines.length && !/^\s*```/.test(lines[i])) {
        body.push(lines[i]);
        i += 1;
      }
      i += 1; // consume the closing fence (or run off the end)
      blocks.push({ kind: 'code', lines: body });
      continue;
    }

    const isBullet = /^\s*[-*]\s+(.*)$/.test(line);
    const isNumbered = /^\s*\d+\.\s+(.*)$/.test(line);
    if (isBullet || isNumbered) {
      const kind: 'ul' | 'ol' = isBullet ? 'ul' : 'ol';
      const pattern = isBullet ? /^\s*[-*]\s+(.*)$/ : /^\s*\d+\.\s+(.*)$/;
      const items: string[] = [];
      let m: RegExpExecArray | null;
      while (i < lines.length && (m = pattern.exec(lines[i])) !== null) {
        items.push(m[1]);
        i += 1;
      }
      blocks.push({ kind, items });
      continue;
    }

    if (line.trim() === '') {
      i += 1;
      continue;
    }

    // Paragraph — consecutive non-blank, non-list, non-fence lines.
    const para: string[] = [];
    while (
      i < lines.length &&
      lines[i].trim() !== '' &&
      !/^\s*```/.test(lines[i]) &&
      !/^\s*[-*]\s+/.test(lines[i]) &&
      !/^\s*\d+\.\s+/.test(lines[i])
    ) {
      para.push(lines[i]);
      i += 1;
    }
    blocks.push({ kind: 'p', lines: para });
  }

  return blocks
    .map((block): string => {
      switch (block.kind) {
        case 'code':
          return `<pre><code>${escapeHtml(block.lines.join('\n'))}</code></pre>`;
        case 'ul':
        case 'ol': {
          const items = block.items.map((item) => `<li>${inline(escapeHtml(item), citations)}</li>`).join('');
          return `<${block.kind}>${items}</${block.kind}>`;
        }
        case 'p':
          return `<p>${block.lines.map((l) => inline(escapeHtml(l), citations)).join('<br>')}</p>`;
      }
    })
    .join('');
}
