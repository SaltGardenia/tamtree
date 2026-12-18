/**
 * The drawer's geometry and pane layout, as pure
 * functions the component and the canvas share.
 *
 * The drawer covers 88 % of the editor's width (at least 960 px), and the whole
 * width below 1100 px. The canvas keeps the strip on the left, where the open
 * step's tile is framed so you stay oriented while you work.
 */

import { makePathRef } from '../params/expression-pills';
import { refKey } from '../params/pill-types';
import { fieldDragKey } from '../insertpicker/catalog';

export const WORKBENCH_SHARE = 0.88;
export const WORKBENCH_MIN_PX = 960;
export const WORKBENCH_FULL_BELOW_PX = 1100;
/** A collapsed pane's spine. */
export const PANE_SPINE_PX = 40;

export function workbenchWidthPx(editorWidth: number): number {
  if (editorWidth < WORKBENCH_FULL_BELOW_PX) return editorWidth;
  return Math.min(editorWidth, Math.max(WORKBENCH_MIN_PX, Math.round(editorWidth * WORKBENCH_SHARE)));
}

/** The canvas strip left beside the drawer. */
export function workbenchStripPx(editorWidth: number): number {
  return Math.max(0, editorWidth - workbenchWidthPx(editorWidth));
}

/** The viewport that puts a tile's centre in the middle of the strip, keeping
 *  the zoom. With no strip (a narrow editor) the tile is centred at the left
 *  edge's quarter, which is behind the drawer — and the drawer is all there is. */
export function stripViewport(
  node: { x: number; y: number; width: number; height: number },
  editor: { width: number; height: number },
  zoom: number,
): { x: number; y: number; zoom: number } {
  const strip = workbenchStripPx(editor.width);
  const targetX = strip > 0 ? strip / 2 : editor.width / 4;
  const centreX = node.x + node.width / 2;
  const centreY = node.y + node.height / 2;
  return { x: targetX - centreX * zoom, y: editor.height / 2 - centreY * zoom, zoom };
}

export type PaneId = 'input' | 'settings' | 'output';
export type PaneLayout = Record<PaneId, boolean>;

export const PANES: readonly PaneId[] = ['input', 'settings', 'output'];
export const DEFAULT_LAYOUT: PaneLayout = { input: true, settings: true, output: true };
export const WORKBENCH_LAYOUT_KEY = 'tamtree.editor.workbenchPanes';

/** Toggle one pane, keeping at least one open. */
export function togglePane(layout: PaneLayout, pane: PaneId): PaneLayout {
  const next = { ...layout, [pane]: !layout[pane] };
  return PANES.some((id) => next[id]) ? next : layout;
}

export function readPaneLayout(): PaneLayout {
  try {
    const raw = localStorage.getItem(WORKBENCH_LAYOUT_KEY);
    if (!raw) return DEFAULT_LAYOUT;
    const parsed = JSON.parse(raw) as Partial<PaneLayout>;
    const layout = { ...DEFAULT_LAYOUT, ...parsed };
    return PANES.some((id) => layout[id]) ? layout : DEFAULT_LAYOUT;
  } catch {
    return DEFAULT_LAYOUT;
  }
}

export function writePaneLayout(layout: PaneLayout): void {
  try {
    localStorage.setItem(WORKBENCH_LAYOUT_KEY, JSON.stringify(layout));
  } catch {
    // storage unavailable: the layout lasts for this visit
  }
}

/** ⌘1 / ⌘2 / ⌘3 (Ctrl on other platforms) → the pane it toggles. */
export function paneForShortcut(event: {
  key: string;
  metaKey: boolean;
  ctrlKey: boolean;
  altKey: boolean;
  shiftKey: boolean;
}): PaneId | null {
  if (!(event.metaKey || event.ctrlKey) || event.altKey || event.shiftKey) return null;
  return event.key === '1' ? 'input' : event.key === '2' ? 'settings' : event.key === '3' ? 'output' : null;
}

/** One field of the input's shape: its type(s), how many items carry it, and a
 *  sample. "seen in 4 of 5 items" is what tells an optional field apart. */
export interface ShapeField {
  name: string;
  types: string[];
  seen: number;
  sample: unknown;
  length?: number;
}

function typeOf(value: unknown): string {
  if (value === null) return 'null';
  if (Array.isArray(value)) return 'array';
  return typeof value === 'object' ? 'object' : typeof value;
}

export function inputShape(items: ReadonlyArray<{ json?: Record<string, unknown> }>): ShapeField[] {
  const fields = new Map<string, ShapeField>();
  for (const item of items) {
    for (const [name, value] of Object.entries(item.json ?? {})) {
      const field = fields.get(name) ?? { name, types: [], seen: 0, sample: value };
      field.seen += 1;
      const kind = typeOf(value);
      if (!field.types.includes(kind)) field.types.push(kind);
      if (Array.isArray(value)) field.length = Math.max(field.length ?? 0, value.length);
      fields.set(name, field);
    }
  }
  return [...fields.values()];
}

/** 3.4: one cell's sample, short. A field holding a large object is
 *  stringified once here, not on every render, and cut to `max` characters. */
export function samplePreview(value: unknown, max = 120): string {
  const text = typeof value === 'string' ? value : (JSON.stringify(value) ?? String(value));
  return text.length > max ? `${text.slice(0, max)}…` : text;
}

/** 3.4: the JSON tab's text. Past `limit` characters it is cut, so a 5 MB
 *  item stays responsive; `full` is the size the "Show all" button names. */
export const JSON_PREVIEW_LIMIT = 200_000;

export function jsonPreview(
  value: unknown,
  limit: number = JSON_PREVIEW_LIMIT,
): { text: string; truncated: boolean; full: number } {
  const text = JSON.stringify(value ?? {}, null, 2) ?? '';
  return text.length > limit
    ? { text: text.slice(0, limit), truncated: true, full: text.length }
    : { text, truncated: false, full: text.length };
}

/** 3.4: what dragging (or clicking) an input field carries — the insert
 *  picker's drag key, so an expression field resolves it against its own
 *  catalogue, and the `{{ $node(...) }}` reference it spells, for the
 *  `text/plain` fallback and the clipboard. */
export function inputFieldRef(
  sourceId: string,
  port: string | undefined,
  name: string,
): { key: string; text: string } {
  const expression = `[${JSON.stringify(name)}]`;
  return {
    key: fieldDragKey(refKey(sourceId, port), expression),
    text: makePathRef(sourceId, expression, port).raw,
  };
}

/** How a step reshapes its items — the fields it adds,
 *  passes through, and drops — from the first input item and the first
 *  output item. */
export interface ShapeDelta {
  added: string[];
  passed: string[];
  dropped: string[];
}

export function shapeDelta(
  input: ReadonlyArray<{ json?: Record<string, unknown> }>,
  output: ReadonlyArray<{ json?: Record<string, unknown> }>,
): ShapeDelta | null {
  if (input.length === 0 || output.length === 0) return null;
  const before = new Set(input.flatMap((item) => Object.keys(item.json ?? {})));
  const after = new Set(output.flatMap((item) => Object.keys(item.json ?? {})));
  return {
    added: [...after].filter((name) => !before.has(name)),
    passed: [...after].filter((name) => before.has(name)),
    dropped: [...before].filter((name) => !after.has(name)),
  };
}

export function describeDelta(delta: ShapeDelta): string {
  const list = (names: string[]) => names.map((name) => `\`${name}\``).join(', ');
  return [
    delta.added.length > 0 ? `adds ${list(delta.added)}` : 'adds nothing',
    `passes ${delta.passed.length} through`,
    delta.dropped.length > 0 ? `drops ${list(delta.dropped)}` : 'drops none',
  ].join(' · ');
}
