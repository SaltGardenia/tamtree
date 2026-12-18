/**
 * Widget builder: `/api/widgets` mirrors (`widgets_api.py`). A widget
 * is a workspace's embeddable entry point onto a crew flow — a name, the flow it
 * drives, the origins allowed to embed it (allowlist), and a secret-free
 * display `config` the runtime renders from. The embed snippet references the
 * server-served bundle by `widget_id`, so config edits go live without re-pasting.
 */

import { api } from './api';

/** Display keys the widget runtime reads (mirrors `@tamtree/widget` types). */
export interface WidgetDisplayConfig {
  mode?: 'bubble' | 'window' | 'fullscreen' | 'inline';
  greeting?: string;
  title?: string;
  accent?: string;
  position?: 'bottom-right' | 'bottom-left';
  placeholder?: string;
  /** How much of the crew's working is shown to the visitor.
   *  `minimal` (default) replies only; `grounded` also names the current step
   *  and flags a guardrail correction. Governs transparency only — the
   *  human-in-the-loop affordances (choice buttons, the approval wait + its
   *  cancel) ship the same at both tiers, and tool-approval authority never
   *  reaches the visitor at either. */
  transparency?: 'minimal' | 'grounded';
}

export interface Widget {
  id: string;
  name: string;
  flow_id: string;
  widget_type: string;
  allowed_origins: string[];
  config: WidgetDisplayConfig;
  rate_limit_rpm: number | null;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface WidgetCreate {
  name: string;
  flow_id: string;
  widget_type?: string;
  allowed_origins?: string[];
  config?: WidgetDisplayConfig;
  rate_limit_rpm?: number | null;
  is_active?: boolean;
}

export type WidgetUpdate = Partial<
  Pick<Widget, 'name' | 'allowed_origins' | 'config' | 'rate_limit_rpm' | 'is_active'>
>;

/** The display modes the runtime knows, with the sentence that says what each
 *  one does to the host page. Here rather than in a page because both
 *  `/widgets/new` and `/widgets/:id` render the same picker from it. */
export const WIDGET_MODES: {
  value: NonNullable<WidgetDisplayConfig['mode']>;
  name: string;
  description: string;
}[] = [
  { value: 'bubble', name: 'Bubble', description: 'A floating launcher in the corner. Opens into a panel when clicked.' },
  { value: 'window', name: 'Window', description: 'A larger docked panel. The same launcher, more room to read.' },
  { value: 'fullscreen', name: 'Fullscreen', description: 'Fills the screen once opened. For support pages that are the whole task.' },
  { value: 'inline', name: 'Inline', description: 'Sits in the page where you paste it, with no launcher at all.' },
];

/** The transparency tiers the widget runtime knows, with the sentence that
 *  says what each one shows a visitor — mirrors `WIDGET_MODES` above, and
 *  lives here for the same reason (both `/widgets/new` and `/widgets/:id`
 *  render the same picker from it). */
export const WIDGET_TRANSPARENCY_TIERS: {
  value: NonNullable<WidgetDisplayConfig['transparency']>;
  name: string;
  description: string;
}[] = [
  {
    value: 'minimal',
    name: 'Minimal',
    description: 'Replies only. A typing indicator covers the gaps while the crew works.',
  },
  {
    value: 'grounded',
    name: 'Grounded',
    description:
      'Names the current step while the crew works (e.g. "Using knowledge_search"), and notes when a reply was reviewed and corrected.',
  },
];

/** The accent a widget starts on — the Tamtree green, as data rather than as a
 *  theme token. It is the *customer's* colour to change, and it ships into
 *  someone else's stylesheet, so it cannot follow this app's theme. */
export const DEFAULT_ACCENT = '#1f6f43';

/** Split the origins field (newline- or comma-separated) into a clean list. */
export function parseOrigins(raw: string): string[] {
  return raw
    .split(/[\n,]/)
    .map((line) => line.trim())
    .filter((line) => line !== '');
}

export const listWidgets = () => api<Widget[]>('/api/widgets');

export const getWidget = (id: string) => api<Widget>(`/api/widgets/${id}`);

export const createWidget = (body: WidgetCreate) =>
  api<Widget>('/api/widgets', { method: 'POST', body });

export const updateWidget = (id: string, body: WidgetUpdate) =>
  api<Widget>(`/api/widgets/${id}`, { method: 'PATCH', body });

export const deleteWidget = (id: string) =>
  api<void>(`/api/widgets/${id}`, { method: 'DELETE' });

/** The Tamtree host that serves the widget bundle + API. In the co-served prod
 * topology the studio, API, and `/widget.js` share this origin. */
export function widgetHostOrigin(): string {
  return typeof window === 'undefined' ? '' : window.location.origin;
}

export type EmbedVariant = 'script' | 'react' | 'iframe';

/**
 * The copy-paste embed snippet for a widget. `script` is the drop-in `<script>`
 * (bubble/window/fullscreen/inline per the widget's config); `react` mounts the
 * same loader from a component; `iframe` embeds the first-party hosted page for
 * hosts that can't run arbitrary scripts.
 */
export function embedSnippet(variant: EmbedVariant, widgetId: string, origin: string): string {
  const host = origin.replace(/\/$/, '');
  if (variant === 'react') {
    return `import { useEffect } from 'react';

export function TamtreeWidget() {
  useEffect(() => {
    const s = document.createElement('script');
    s.src = '${host}/widget.js';
    s.dataset.widgetId = '${widgetId}';
    s.dataset.apiBase = '${host}';
    s.defer = true;
    document.body.appendChild(s);
    return () => s.remove();
  }, []);
  return null;
}`;
  }
  if (variant === 'iframe') {
    return `<iframe
  src="${host}/widget/${widgetId}/embed"
  title="Chat"
  style="border:0;width:400px;height:600px;max-width:100%"
></iframe>`;
  }
  return `<script
  src="${host}/widget.js"
  data-widget-id="${widgetId}"
  data-api-base="${host}"
  defer
></script>`;
}
