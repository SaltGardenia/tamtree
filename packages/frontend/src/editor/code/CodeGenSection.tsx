/**
 * "Generate with AI" and "Fix with AI".
 *
 * The one rule this component exists to enforce: **generated code is never
 * applied and never run on the model's say-so.** The result is shown as a diff
 * (or, for an empty step, as plain code) and the user presses Apply. Apply
 * writes through the same param `onChange` a keystroke uses, so it is one undo
 * entry — Cmd-Z restores what was there before.
 *
 * Labelled Beta, because there is no eval evidence behind the output yet.
 */

import { Sparkles } from 'lucide-react';
import { useCallback, useRef, useState } from 'react';

import { diffLines, generateCode, type CodeGenMode, type DiffLine } from '../../lib/api/codegen';
import { cn } from '../../lib/ui/utils';

export interface CodeGenState {
  /** Open the prompt bar. `fix` pre-fills from the failed run. */
  start: (mode: CodeGenMode) => void;
  open: boolean;
  busy: boolean;
  error: string | null;
  result: { code: string; summary: string } | null;
}

interface Params {
  code?: unknown;
  language?: unknown;
}

export function useCodeGen(
  flowId: string | undefined,
  nodeId: string,
  values: Params,
  onApply: (code: string) => void,
  lastError?: { error?: string | null; logs?: string[] | null },
  /** Called after Apply, with the mode that produced the code. `fix` uses it to
   *  move focus to the Run code button — a nudge to re-test, never an auto-run
   *  (decision 3). */
  onApplied?: (mode: CodeGenMode) => void,
) {
  const [open, setOpen] = useState(false);
  const [mode, setMode] = useState<CodeGenMode>('write');
  const [prompt, setPrompt] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<{ code: string; summary: string } | null>(null);
  // Read params through a ref so a generation sends what is on screen now, not
  // what was there when the handler was built (the useCodeRun precedent).
  const valuesRef = useRef(values);
  valuesRef.current = values;
  const errorRef = useRef(lastError);
  errorRef.current = lastError;

  const start = useCallback((next: CodeGenMode) => {
    setMode(next);
    setOpen(true);
    setResult(null);
    setError(null);
    if (next === 'fix') setPrompt('Fix the error.');
  }, []);

  const close = useCallback(() => {
    setOpen(false);
    setResult(null);
    setError(null);
    setPrompt('');
  }, []);

  const submit = useCallback(() => {
    if (!flowId || !prompt.trim()) return;
    const current = valuesRef.current;
    const currentCode = typeof current.code === 'string' ? current.code : '';
    setBusy(true);
    setError(null);
    generateCode(flowId, nodeId, {
      prompt,
      language: current.language === 'javascript' ? 'javascript' : 'python',
      // An empty step is a `write`; anything else edits what is already there.
      mode: mode === 'fix' ? 'fix' : currentCode.trim() ? 'modify' : 'write',
      current_code: currentCode || undefined,
      error: mode === 'fix' ? (errorRef.current?.error ?? undefined) : undefined,
      logs: mode === 'fix' ? (errorRef.current?.logs ?? undefined) : undefined,
    })
      .then(setResult)
      .catch((cause: unknown) =>
        setError(cause instanceof Error ? cause.message : 'Something went wrong.'),
      )
      .finally(() => setBusy(false));
  }, [flowId, nodeId, mode, prompt]);

  const apply = useCallback(() => {
    if (!result) return;
    onApply(result.code);
    close();
    onApplied?.(mode);
  }, [result, onApply, close, onApplied, mode]);

  const currentCode = typeof values.code === 'string' ? values.code : '';
  return {
    open,
    mode,
    prompt,
    setPrompt,
    busy,
    error,
    result,
    start,
    close,
    submit,
    apply,
    currentCode,
    disabled: !flowId,
  };
}

export type CodeGenController = ReturnType<typeof useCodeGen>;

const LINE_CLASS: Record<DiffLine['kind'], string> = {
  same: 'text-ink-3',
  add: 'bg-good-soft text-ink',
  remove: 'bg-danger-soft text-ink-2 line-through decoration-ink-3/60',
};

const PREFIX: Record<DiffLine['kind'], string> = { same: '  ', add: '+ ', remove: '- ' };

function DiffPreview({ before, after }: { before: string; after: string }) {
  const lines = diffLines(before, after);
  return (
    <pre
      aria-label="Proposed changes"
      className="max-h-56 overflow-auto rounded-btn border border-line-2 bg-surface-2 font-mono text-sm leading-relaxed"
    >
      {lines.map((line, index) => (
        <div key={index} className={cn('px-2.5 whitespace-pre-wrap', LINE_CLASS[line.kind])}>
          {PREFIX[line.kind]}
          {line.text}
        </div>
      ))}
    </pre>
  );
}

export function CodeGenSection({ gen }: { gen: CodeGenController }) {
  if (!gen.open) return null;
  const isNewCode = !gen.currentCode.trim();

  return (
    <section className="flex flex-col gap-2 border-b border-compose-ink/20 bg-compose-soft p-2.5">
      <div className="flex items-center gap-2">
        <Sparkles className="size-3.5 shrink-0 text-compose-ink" aria-hidden />
        <span className="text-sm font-[650] text-compose-ink">
          {gen.mode === 'fix'
            ? 'Fix with AI'
            : gen.result
              ? 'Generated code'
              : 'Describe what this step should do'}
        </span>
        <span className="rounded-sm bg-surface px-1.5 py-[1px] text-xs font-bold tracking-wide text-compose-ink uppercase">
          Beta
        </span>
        <span className="flex-1" />
        {/* Said once, truthfully: nothing is written until Apply. */}
        {!gen.result && !isNewCode && (
          <span className="text-xs text-ink-3">You review the changes before they apply</span>
        )}
      </div>

      {!gen.result && (
        <>
          <textarea
            autoFocus
            rows={3}
            value={gen.prompt}
            onChange={(event) => gen.setPrompt(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) gen.submit();
              if (event.key === 'Escape') {
                /* `preventDefault` is how a field claims Escape. Without it
                   the press closes this section *and* carries on into the
                   editor's chain (`keyboard.ts`), collapsing the run drawer
                   behind it — one press, two layers. */
                event.preventDefault();
                gen.close();
              }
            }}
            placeholder="e.g. Add the two numbers from the trigger and return the sum as one item"
            aria-label="Describe what this step should do"
            className="rounded-btn border border-compose-ink/30 bg-surface p-2 text-sm text-ink placeholder:text-ink-3"
          />
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={gen.submit}
              disabled={gen.busy || !gen.prompt.trim()}
              className="rounded-btn bg-compose-ink px-3 py-1.5 text-sm font-semibold text-white hover:opacity-90 disabled:opacity-50"
            >
              {gen.busy ? 'Writing…' : 'Generate'}
            </button>
            <button
              type="button"
              onClick={gen.close}
              className="text-sm text-ink-3 hover:text-ink"
            >
              Cancel
            </button>
          </div>
        </>
      )}

      {gen.error && <p className="text-sm text-danger-ink">{gen.error}</p>}

      {gen.result && (
        <>
          {gen.result.summary && <p className="text-sm text-ink-2">{gen.result.summary}</p>}
          {isNewCode ? (
            <pre className="max-h-56 overflow-auto rounded-btn border border-line-2 bg-surface p-2.5 font-mono text-sm leading-relaxed whitespace-pre-wrap text-ink">
              {gen.result.code}
            </pre>
          ) : (
            <DiffPreview before={gen.currentCode} after={gen.result.code} />
          )}
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={gen.apply}
              className="rounded-btn bg-compose-ink px-3 py-1.5 text-sm font-semibold text-white hover:opacity-90"
            >
              {isNewCode ? 'Insert' : 'Apply'}
            </button>
            <button
              type="button"
              onClick={gen.close}
              className="text-sm text-ink-3 hover:text-ink"
            >
              Discard
            </button>
            <span className="text-sm text-ink-3">
              {/* Never auto-run: a confidently wrong fix should cost a click. */}
              Check it, then run it.
            </span>
          </div>
        </>
      )}
    </section>
  );
}
