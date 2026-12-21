import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import { codeDigest } from '../../lib/api/code';
import type { CodeTestResult } from '../../lib/api/code';
import type { NodeRunState } from '../run/run';
import type { NodeInstance } from '../types';

/** The line the Code step's code broke on, for its editor to mark, and the
 *  hook a control outside the editor uses to scroll to it. Moved out of
 *  `ParamPanel` unchanged. */
export function useCodeErrorMarker(
  instance: NodeInstance | null,
  codeRun: { result: CodeTestResult | null },
  runState: NodeRunState | undefined,
) {
  /* Where the Code step's code broke, from whichever of the two ways it fails
     here happened last: a Run Code test, or the step in a flow run. Both stay
     in state after the fact, so "most recent" is tracked rather than guessed. */
  const [lineSource, setLineSource] = useState<'test' | 'run'>('test');
  useEffect(() => {
    if (codeRun.result) setLineSource('test');
  }, [codeRun.result]);
  useEffect(() => {
    if (runState?.status === 'failed') setLineSource('run');
  }, [runState]);
  const codeText = typeof instance?.params?.code === 'string' ? instance.params.code : '';
  const codeHash = useMemo(() => codeDigest(codeText), [codeText]);
  const testLine = codeRun.result && !codeRun.result.ok ? (codeRun.result.error_line ?? null) : null;
  const runLine = runState?.status === 'failed' ? (runState.errorLine ?? null) : null;
  /* A flow run's line is a claim about the code *as it ran*. Painted
     only while the buffer still is that code; otherwise the banner says the
     number and nothing marks a line that may have moved. */
  const runLineIsCurrent = runLine != null && runState?.errorCodeHash === codeHash;
  const markedLine = lineSource === 'test' ? testLine : runLineIsCurrent ? runLine : null;
  /* A fresh object per report — `CodeEditor` watches identity, so a second run
     failing on the line an edit just cleared marks it again. */
  const codeErrorMarker = useMemo(
    () => (markedLine == null ? null : { line: markedLine }),
    [markedLine, codeRun.result, runState],
  );
  const codeRevealLineRef = useRef<((line: number) => void) | null>(null);
  const revealCodeLine = useCallback((line: number) => codeRevealLineRef.current?.(line), []);
  return { runLine, runLineIsCurrent, codeErrorMarker, codeRevealLineRef, revealCodeLine };
}
