/**
 * The one gate between an untrusted URL and an attribute that navigates.
 *
 * React does not sanitise `href`, and `window.open` will run a `javascript:`
 * URL in this origin. Every URL the app did not write itself — a README link,
 * knowledge-search metadata, a template index entry, an MCP server's OAuth
 * discovery, a trace-link preset — passes through `safeHref` before it reaches
 * an anchor or a new window. A `null` result means "render the label as plain
 * text" (or disable the button); never fall back to the raw value.
 */

/**
 * The only schemes an untrusted link may carry.
 *
 * An allowlist, not a `javascript:` blocklist — blocklists lose to encoding
 * tricks (a tab inside the scheme, mixed case, a leading NUL) and this one does
 * not have to enumerate them. Relative and protocol-relative targets are
 * rejected too: a README's `./docs/x.md` points inside the package, which is
 * not a URL this app can serve, and `//host` is an absolute link wearing a
 * relative coat.
 */
const SAFE_SCHEME = /^(?:https?|mailto):/i;

/** Everything, space, and DEL — stripped before the scheme is tested. */
const CONTROL_CHARS = /[\u0000- \u007f]/g;

/**
 * The link target, if it is one we are willing to render as an anchor — else
 * `null`, and the caller renders the label as plain text instead.
 *
 * Control characters and whitespace are stripped *before* the scheme is
 * tested, which is what defeats a scheme split by an embedded tab or newline;
 * a markdown title (`[x](url "title")`) is dropped by taking only the first
 * whitespace-delimited run.
 */
export function safeHref(raw: string | null | undefined): string | null {
  if (!raw) return null;
  const target = raw.trim().split(/\s+/)[0] ?? '';
  const unwrapped = target.startsWith('<') && target.endsWith('>') ? target.slice(1, -1) : target;
  const stripped = unwrapped.replace(CONTROL_CHARS, '');
  return SAFE_SCHEME.test(stripped) ? stripped : null;
}
