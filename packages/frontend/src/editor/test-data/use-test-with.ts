/**
 * The one Test with selection that drives the
 * workbench, Test step, Continue from here and Run all.
 *
 * Kept in the URL, beside the pinned run: `?case=<id>` is a test case of the
 * flow's own suite, `?run=<id>` a past run. Choosing one clears the other, so
 * the editor never has two answers to "what data am I testing with".
 *
 * Choosing a run here is *editing with its data* (run view modes): the
 * draft stays on the canvas, editable, so it writes `?mode=edit` too. Opening
 * a run anywhere else views it read-only.
 */
import { useCallback, useMemo } from 'react';

import { MODE_PARAM, RUN_PARAM, runParams, useEditorParams } from '../run/use-editor-run';

export const CASE_PARAM = 'case';

export type TestWithSelection =
  | { kind: 'case'; caseId: string }
  | { kind: 'run'; runId: string }
  | { kind: 'none' };

export function selectionFrom(params: URLSearchParams): TestWithSelection {
  const caseId = params.get(CASE_PARAM);
  if (caseId) return { kind: 'case', caseId };
  const runId = params.get(RUN_PARAM);
  if (runId) return { kind: 'run', runId };
  return { kind: 'none' };
}

export function useTestWith() {
  const { params, setParams } = useEditorParams();
  const selection = useMemo(() => selectionFrom(params), [params]);
  const chooseCase = useCallback(
    (caseId: string) => setParams({ [CASE_PARAM]: caseId, [RUN_PARAM]: null, [MODE_PARAM]: null }),
    [setParams],
  );
  const chooseRun = useCallback(
    (runId: string) => setParams({ ...runParams(runId, 'edit'), [CASE_PARAM]: null }),
    [setParams],
  );
  const clear = useCallback(() => setParams({ ...runParams(null), [CASE_PARAM]: null }), [setParams]);
  return { selection, chooseCase, chooseRun, clear };
}
