/**
 * Run Code — the "Run code" affordance and result strip under the
 * Code node's editor.
 *
 * `useCodeRun` owns the call so the ParamPanel can hand the same `run` to both
 * the button and the editor's `Cmd/Ctrl-Enter` keymap. Results render in three
 * plain-language tabs: Output (the items the next step would receive), Logs
 * (captured `print`), and Error (a plain first line with the detail behind a
 * disclosure). Logs are rendered as text, never HTML — the server already
 * strips control characters, and this keeps them inert on the way in.
 *
 * Under the tabs, `VarsNote` names the `$vars` the test resolved against.
 * Run Code has no run, so those are the flow's *declared starting values* —
 * what the first step of a real run would see — and the difference is the kind
 * a reader has to be told rather than left to infer.
 */

import { useCallback, useEffect, useRef, useState } from 'react';

import { runCode, type CodeInputRow, type CodeTestResult } from '../../lib/api/code';
import { inferOutputSchema, type SchemaInferResult } from '../../lib/api/codegen';
import { schemaFromItems } from '../params/schema-rows';
import { cn } from '../../lib/ui/utils';

type Tab = 'output' | 'logs' | 'error';

export interface CodeRunState {
  run: () => void;
  running: boolean;
  result: CodeTestResult | null;
  /** No flow id yet (an unsaved flow) — running is not possible. */
  disabled: boolean;
}

/**
 * The last run of this code, in the few words a status bar has room for.
 *
 * Deliberately says nothing at all before the first run. "Not run yet" under an
 * editor you have not run is a line that is true of every step, every time,
 * which makes it furniture rather than information — and this bar's other two
 * readouts (the caret, the language) are always worth the pixels.
 */
export function codeRunSummary(state: CodeRunState): string | undefined {
  if (state.running) return 'Running…';
  const result = state.result;
  if (!result) return undefined;
  if (!result.ok) {
    const where = result.error_line != null ? ` on line ${result.error_line}` : '';
    return `Failed${where} after ${result.duration_ms} ms`;
  }
  const count = result.items?.length ?? 0;
  return `Ran in ${result.duration_ms} ms · ${count} item${count === 1 ? '' : 's'}`;
}

/** One `$vars` value, short enough to sit in a sentence.
 *
 *  `null` renders as an em dash — the same rule the run surfaces use for a
 *  value that exists but holds nothing, and the reason `variable_defaults`
 *  keeps a `None` default rather than dropping the key: *declared but unset*
 *  and *not declared at all* are different facts, and only the first appears
 *  here. Everything else goes through `JSON.stringify` so a string is visibly
 *  a string, and a long one is clipped rather than pushing the line to wrap. */
function varValue(value: unknown): string {
  if (value === null || value === undefined) return '—';
  const text = JSON.stringify(value);
  if (text === undefined) return '—'; // a function or a symbol; not reachable from JSON
  return text.length > 40 ? `${text.slice(0, 39)}…` : text;
}

/**
 * What this test resolved `$vars` to, and why those values and not others.
 *
 * The pane it sits under runs the same sandbox a real run uses, which is what
 * makes it trustworthy and also what makes this line necessary: everything
 * else here *is* what a run would do, and `$vars` is the one thing that is an
 * approximation. Earlier, the approximation was `None` for every variable,
 * silently — the same expression answering differently in the editor and in a
 * run, with nothing on screen admitting it.
 *
 * Renders nothing when the flow declares no variables. A line saying "no
 * variables" would be true of most flows most of the time, which is the same
 * furniture argument `codeRunSummary` makes about "Not run yet".
 */
function VarsNote({ variables }: { variables?: Record<string, unknown> }) {
  const names = Object.keys(variables ?? {});
  if (names.length === 0) return null;
  return (
    <p className="text-sm text-ink-3">
      Ran with this flow’s starting values, not a live run —{' '}
      {names.map((name, i) => (
        <span key={name}>
          {i > 0 && ' · '}
          <code className="font-mono text-ink-2">{name}</code> {varValue(variables?.[name])}
        </span>
      ))}
    </p>
  );
}

/** Runs the selected Code node against sample input. Reads the node's params
 *  through a ref so the keyboard shortcut always sends what is on screen, not
 *  what was there when the handler was created. */
export function useCodeRun(
  flowId: string | undefined,
  nodeId: string,
  values: Record<string, unknown>,
  runId?: string,
): CodeRunState {
  const [running, setRunning] = useState(false);
  const [result, setResult] = useState<CodeTestResult | null>(null);
  const valuesRef = useRef(values);
  valuesRef.current = values;

  const run = useCallback(() => {
    if (!flowId) return;
    const current = valuesRef.current;
    setRunning(true);
    runCode(flowId, nodeId, {
      code: typeof current.code === 'string' ? current.code : '',
      language: current.language === 'javascript' ? 'javascript' : 'python',
      input_data: Array.isArray(current.input_data) ? (current.input_data as CodeInputRow[]) : [],
      network:
        current.network === 'allowlist' || current.network === 'full' ? current.network : 'off',
      network_hosts: Array.isArray(current.network_hosts) ? current.network_hosts : [],
      timeout_s: typeof current.timeout_s === 'number' ? current.timeout_s : 30,
      // The run the canvas has open, when it has one: testing a step against
      // anything but the run on screen is a surprise every time.
      run_id: runId,
    })
      .then(setResult)
      .catch((cause: unknown) =>
        setResult({
          ok: false,
          error: cause instanceof Error ? cause.message : 'Something went wrong.',
          duration_ms: 0,
        }),
      )
      .finally(() => setRunning(false));
  }, [flowId, nodeId, runId]);

  return { run, running, result, disabled: !flowId };
}

export interface SchemaInferState {
  infer: () => void;
  inferring: boolean;
  /** The last guess, or `null` before one has been asked for. */
  guess: SchemaInferResult | null;
  error: string | null;
  /** Cleared when the guess is applied or dismissed — it is about one snapshot
   *  of the code, so it must not outlive an edit. */
  dismiss: () => void;
  /** No flow id, or nothing written yet: there is nothing to read. */
  disabled: boolean;
}

/** The fallback half. Mirrors `useCodeRun` — including reading params
 *  through a ref, so what is sent is what is on screen. */
export function useSchemaInfer(
  flowId: string | undefined,
  nodeId: string,
  values: Record<string, unknown>,
): SchemaInferState {
  const [inferring, setInferring] = useState(false);
  const [guess, setGuess] = useState<SchemaInferResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const valuesRef = useRef(values);
  valuesRef.current = values;
  const code = typeof values.code === 'string' ? values.code : '';

  const infer = useCallback(() => {
    if (!flowId) return;
    const current = valuesRef.current;
    setInferring(true);
    setError(null);
    setGuess(null);
    inferOutputSchema(flowId, nodeId, {
      code: typeof current.code === 'string' ? current.code : '',
      language: current.language === 'javascript' ? 'javascript' : 'python',
    })
      .then(setGuess)
      .catch((cause: unknown) =>
        setError(cause instanceof Error ? cause.message : 'Something went wrong.'),
      )
      .finally(() => setInferring(false));
  }, [flowId, nodeId]);

  const dismiss = useCallback(() => {
    setGuess(null);
    setError(null);
  }, []);

  // A guess describes one snapshot of the code. Once that changes it is stale,
  // and a stale guess is the one genuinely harmful outcome here — it would be
  // applied as the contract for code that no longer exists.
  useEffect(() => {
    setGuess(null);
    setError(null);
  }, [code]);

  return { infer, inferring, guess, error, dismiss, disabled: !flowId || !code.trim() };
}

const PANEL_CLASS =
  'max-h-56 overflow-auto rounded-btn border border-line-2 bg-surface-2 p-2.5 font-mono text-sm leading-relaxed whitespace-pre-wrap break-words text-ink';

function TabButton({
  active,
  onClick,
  children,
}: {
  active: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      role="tab"
      aria-selected={active}
      onClick={onClick}
      className={cn(
        'rounded-sm px-2 py-[3px] text-sm font-semibold',
        active ? 'bg-brand-soft text-brand-ink' : 'text-ink-3 hover:bg-surface-2',
      )}
    >
      {children}
    </button>
  );
}

export function CodeRunSection({
  running,
  result,
  onFixWithAi,
  onAdoptShape,
  schemaInfer,
  onRevealLine,
}: CodeRunState & {
  onFixWithAi?: () => void;
  /** Scroll the code editor to a line and put the caret on it — what the
   *  Error tab's "Line N" does. Omitted, the line is still said, as text. */
  onRevealLine?: (line: number) => void;
  /** Write this run's shape into the step's output contract. */
  onAdoptShape?: (schema: unknown) => void;
  /** The AI fallback, for a step with no run to adopt a shape from. */
  schemaInfer?: SchemaInferState;
}) {
  // The tab the user picked; until then the result decides (an error opens on
  // Error, a success on Output) so the interesting pane is always in front.
  const [picked, setPicked] = useState<Tab | null>(null);
  const active: Tab = picked ?? (result && !result.ok ? 'error' : 'output');
  const logs = result?.logs ?? [];
  /* Whether the step ran at all. The server sends a `logs` list on every path
     that reached the sandbox — empty when the code printed nothing — and none
     at all when it failed before the sandbox existed (a bad Inputs expression,
     a duplicate row name). Keyed on the list's absence rather than on
     `duration_ms === 0`, which a fast failure *inside* the sandbox also
     satisfies and which would then get the wrong copy. */
  const neverRan = result != null && !result.ok && result.logs == null;
  // Review: the panel above (language, Input Data, code, timeout,
  // internet access) is taller than the viewport, so a result rendered at the
  // bottom lands below the fold and the run looks like it did nothing.
  const strip = useRef<HTMLElement | null>(null);
  useEffect(() => {
    // Optional call: jsdom has no scrollIntoView, and this is a nicety — it
    // must never take the result strip down with it.
    if (result) strip.current?.scrollIntoView?.({ block: 'end', behavior: 'smooth' });
  }, [result]);

  // A finished run with items is the exact answer, free. The AI guess is
  // offered only where that answer does not exist — no run yet, a run that
  // failed, or one that produced nothing. Putting a paid guess beside a free
  // certainty would only invite people to pick the worse one.
  const canAdopt = Boolean(result?.ok && (result.items?.length ?? 0) > 0);

  return (
    <section ref={strip} className="flex flex-col gap-2">
      <hr className="border-line" />
      {/* The `▶ Run code` trigger itself moved to the Code card's title bar
       *  (`CodeRunButton` in `ParamPanel`) — this section is the results, not
       *  the button, so the one line worth keeping here is when the last run
       *  finished. */}
      {result && !running && (
        <p className="text-sm text-ink-3">Finished in {result.duration_ms} ms</p>
      )}

      {!result && !running && (
        <p className="text-sm text-ink-3">Run your code to see its output here.</p>
      )}

      {result && (
        <>
          <div role="tablist" className="flex items-center gap-1">
            <TabButton active={active === 'output'} onClick={() => setPicked('output')}>
              Output
            </TabButton>
            <TabButton active={active === 'logs'} onClick={() => setPicked('logs')}>
              Logs{logs.length > 0 ? ` (${logs.length})` : ''}
            </TabButton>
            {!result.ok && (
              <TabButton active={active === 'error'} onClick={() => setPicked('error')}>
                Error
              </TabButton>
            )}
          </div>

          {active === 'output' &&
            (result.ok ? (
              <>
                <pre className={PANEL_CLASS}>{JSON.stringify(result.items ?? [], null, 2)}</pre>
                {onAdoptShape && (result.items?.length ?? 0) > 0 && (
                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      onClick={() => onAdoptShape(schemaFromItems(result.items ?? []))}
                      className="rounded-btn border border-line-2 px-2.5 py-1.5 text-sm font-semibold text-ink-2 hover:bg-surface-2"
                    >
                      Use this shape
                    </button>
                    {/* Windmill infers a code step's *inputs* from its
                        signature; no orchestrator infers its outputs, so a
                        substring step's downstream fields are a mystery
                        everywhere. One click closes that, and the result is
                        editable rows — a statement the author has seen, not a
                        guess the product made silently. */}
                    <span className="text-sm text-ink-3">
                      Fills “What this step produces”, so later steps can offer these fields.
                    </span>
                  </div>
                )}
              </>
            ) : (
              <p className="text-sm text-ink-3">
                This run didn’t finish, so there’s no output. See the Error tab.
              </p>
            ))}

          {active === 'logs' &&
            (logs.length > 0 ? (
              <pre className={PANEL_CLASS}>{logs.join('\n')}</pre>
            ) : neverRan ? (
              <p className="text-sm text-ink-3">
                This step failed before your code started, so nothing could be logged. Fix the
                error on the Error tab and run again.
              </p>
            ) : (
              <p className="text-sm text-ink-3">
                Nothing logged. Add <code className="font-mono text-ink-2">print()</code> to your
                code to see output here.
              </p>
            ))}

          {active === 'error' && !result.ok && (
            <div className="flex flex-col gap-1.5">
              <p className="text-sm font-[650] text-danger-ink">
                {result.error ?? 'Something went wrong.'}
              </p>
              {/* Where, as well as what: the same close-the-loop move as the
                  run banner's "Open the failing field". The editor has already
                  painted the line; this takes you to it. */}
              {result.error_line != null &&
                (onRevealLine ? (
                  <button
                    type="button"
                    onClick={() => onRevealLine(result.error_line as number)}
                    className="self-start rounded-sm px-1 text-sm font-semibold text-danger-ink underline underline-offset-2 hover:bg-danger-soft"
                  >
                    Line {result.error_line} of your code
                  </button>
                ) : (
                  <p className="text-sm text-danger-ink">Line {result.error_line} of your code</p>
                ))}
              {/* Offered only on a failure, and only ever as a
                  proposal — it opens the same preview-then-Apply flow. */}
              {onFixWithAi && (
                <button
                  type="button"
                  onClick={onFixWithAi}
                  className="self-start rounded-sm border border-line-2 px-2 py-[3px] text-sm font-semibold text-brand-ink hover:bg-brand-soft"
                >
                  ✦ Fix with AI
                </button>
              )}
              {result.detail && result.detail !== result.error && (
                <details>
                  <summary className="cursor-pointer text-sm text-ink-3">Show details</summary>
                  <pre className={cn(PANEL_CLASS, 'mt-1.5')}>{result.detail}</pre>
                </details>
              )}
            </div>
          )}

          {/* Under every tab, not just Output: the question "which starting
              values did this run against" is asked hardest when the code
              failed, which is the tab it fails on. */}
          <VarsNote variables={result.variables} />
        </>
      )}

      {schemaInfer && onAdoptShape && !canAdopt && (
        <InferShapeBlock state={schemaInfer} onAdoptShape={onAdoptShape} />
      )}
    </section>
  );
}

/**
 * "Work it out from the code" — the fallback for a step whose shape cannot be
 * observed: one needing a credential nobody has wired, one with side effects,
 * one written before its upstream exists. Those are exactly the steps whose
 * downstream mapping is otherwise done blind.
 *
 * Everything here is written to say *guess*. It lands in the same param as the
 * observed shape but resolves at the `inferred` provenance — below what the
 * author typed and below what the node declared — so applying it can never
 * overrule a person, and the rows it produces stay editable.
 */
function InferShapeBlock({
  state,
  onAdoptShape,
}: {
  state: SchemaInferState;
  onAdoptShape: (schema: unknown) => void;
}) {
  const { infer, inferring, guess, error, dismiss, disabled } = state;

  return (
    <div className="flex flex-col gap-2 rounded-btn border border-dashed border-line-2 p-2.5">
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={infer}
          disabled={inferring || disabled}
          title={disabled ? 'Write some code first' : 'Read the code and guess what it produces'}
          className="rounded-btn border border-line-2 px-2.5 py-1.5 text-sm font-semibold text-brand-ink hover:bg-brand-soft disabled:opacity-50"
        >
          {inferring ? 'Reading your code…' : '✦ Work out the shape from the code'}
        </button>
        <span className="text-sm text-ink-3">
          For a step you can’t run yet. Running it gives the real answer.
        </span>
      </div>

      {error && <p className="text-sm text-danger-ink">{error}</p>}

      {guess &&
        (guess.json_schema ? (
          <>
            <p className="text-sm font-[650] text-ink-2">
              A guess from your code — check it before you rely on it.
            </p>
            {guess.summary && <p className="text-sm text-ink-3">{guess.summary}</p>}
            <pre className={PANEL_CLASS}>{JSON.stringify(guess.json_schema, null, 2)}</pre>
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={() => {
                  onAdoptShape(guess.json_schema);
                  dismiss();
                }}
                className="rounded-btn bg-brand px-2.5 py-1.5 text-sm font-semibold text-white hover:bg-brand-hover"
              >
                Use this shape
              </button>
              <button
                type="button"
                onClick={dismiss}
                className="rounded-btn border border-line-2 px-2.5 py-1.5 text-sm font-semibold text-ink-2 hover:bg-surface-2"
              >
                Discard
              </button>
              {/* No field is marked required: reading code cannot tell you
                  whether one is always there, and a guess presented as a
                  promise is worse than no guess. */}
              <span className="text-sm text-ink-3">
                Fills “What this step produces”. Nothing is marked required.
              </span>
            </div>
          </>
        ) : (
          <p className="text-sm text-ink-3">
            Couldn’t work out a shape from this code. Run the step and use its output instead, or
            fill the fields in by hand.
          </p>
        ))}
    </div>
  );
}
