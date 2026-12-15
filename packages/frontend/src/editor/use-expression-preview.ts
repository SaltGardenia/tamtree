/**
 * Live preview of a step's `{{ }}` fields.
 *
 * Asks the server — the engine's own evaluator — what each expression field
 * resolves to against the current input item, so the value under a field is the
 * value a run would use. Debounced while the author types, and silent while
 * the window is not focused: a background tab never polls.
 */
import { useEffect, useMemo, useRef, useState } from 'react';

import { type FieldPreview, previewExpressions } from '../lib/api/flows';

export const PREVIEW_DEBOUNCE_MS = 350;

function hasExpression(value: unknown): boolean {
  if (typeof value === 'string') return value.includes('{{');
  if (Array.isArray(value)) return value.some(hasExpression);
  if (value && typeof value === 'object') return Object.values(value).some(hasExpression);
  return false;
}

/** Only the fields worth asking about: those holding an expression. */
export function expressionFields(params: Record<string, unknown>): Record<string, unknown> {
  return Object.fromEntries(Object.entries(params).filter(([, value]) => hasExpression(value)));
}

export function useExpressionPreview({
  flowId,
  nodeId,
  params,
  runId,
  item = 0,
  enabled = true,
}: {
  flowId?: string;
  nodeId?: string;
  params: Record<string, unknown>;
  runId?: string;
  item?: number;
  enabled?: boolean;
}): Record<string, FieldPreview> {
  const fields = useMemo(() => expressionFields(params), [params]);
  const key = useMemo(() => JSON.stringify(fields), [fields]);
  const [previews, setPreviews] = useState<Record<string, FieldPreview>>({});
  const seq = useRef(0);

  useEffect(() => {
    if (!enabled || !flowId || !nodeId || key === '{}') {
      setPreviews({});
      return undefined;
    }
    const mine = ++seq.current;
    const timer = window.setTimeout(() => {
      if (typeof document !== 'undefined' && !document.hasFocus()) return;
      previewExpressions(flowId, nodeId, {
        fields: JSON.parse(key) as Record<string, unknown>,
        ...(runId ? { run_id: runId } : {}),
        item,
      })
        .then((result) => {
          if (mine === seq.current) setPreviews(result.fields);
        })
        .catch(() => {
          if (mine === seq.current) setPreviews({});
        });
    }, PREVIEW_DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
  }, [enabled, flowId, nodeId, key, runId, item]);

  return previews;
}

/** The one-line text under a field: `= value`, or what is wrong. */
export function previewLine(preview: FieldPreview | undefined): string | null {
  if (!preview || preview.status === 'static') return null;
  if (preview.status === 'error') return preview.message ?? 'This expression does not resolve';
  const shown =
    typeof preview.value === 'string' ? preview.value : JSON.stringify(preview.value ?? null);
  const value = shown.length > 120 ? `${shown.slice(0, 120)}…` : shown;
  if (preview.status === 'warning') {
    const hint = preview.suggestion ? ` — did you mean \`${preview.suggestion}\`?` : '';
    return `${preview.message ?? 'Check this value'}${hint}`;
  }
  return `= ${value}`;
}
