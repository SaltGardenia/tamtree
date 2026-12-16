import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { CodeTestResult } from '../../lib/api/code';
import { CodeRunSection, codeRunSummary, useCodeRun, useSchemaInfer } from './CodeRunSection';

const idle = { run: vi.fn(), running: false, disabled: false, result: null };

function stubFetch(body: unknown, status = 200) {
  const fetchMock = vi.fn().mockResolvedValue(
    new Response(JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' },
    }),
  );
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

afterEach(() => vi.unstubAllGlobals());

describe('CodeRunSection — the failing line', () => {
  const failed: CodeTestResult = {
    ok: false,
    error: "KeyError: 'k'",
    error_line: 3,
    logs: [],
    duration_ms: 9,
  };

  it('says the line on the Error tab, and takes you there', () => {
    const onRevealLine = vi.fn();
    render(<CodeRunSection {...idle} result={failed} onRevealLine={onRevealLine} />);
    fireEvent.click(screen.getByRole('button', { name: 'Line 3 of your code' }));
    expect(onRevealLine).toHaveBeenCalledWith(3);
  });

  it('still says it, as text, with nowhere to take you', () => {
    render(<CodeRunSection {...idle} result={failed} />);
    expect(screen.getByText('Line 3 of your code')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /line 3/i })).toBeNull();
  });

  it('says nothing about a line it does not know', () => {
    render(<CodeRunSection {...idle} result={{ ...failed, error_line: null }} />);
    expect(screen.queryByText(/of your code/)).toBeNull();
  });

  it('puts the line in the status bar summary', () => {
    expect(codeRunSummary({ ...idle, result: failed })).toBe('Failed on line 3 after 9 ms');
    expect(codeRunSummary({ ...idle, result: { ...failed, error_line: undefined } })).toBe(
      'Failed after 9 ms',
    );
  });
});

describe('CodeRunSection', () => {
  it('shows a plain-language empty state before the first run', () => {
    render(<CodeRunSection {...idle} />);
    expect(screen.getByText(/run your code to see its output here/i)).toBeInTheDocument();
  });

  it('renders the returned items on the Output tab', () => {
    const result: CodeTestResult = { ok: true, items: [{ json: { n: 6 } }], duration_ms: 12 };
    render(<CodeRunSection {...idle} result={result} />);
    expect(screen.getByText(/"n": 6/)).toBeInTheDocument();
    expect(screen.getByText(/finished in 12 ms/i)).toBeInTheDocument();
  });

  it('says the step never started when it failed before the sandbox', () => {
    // No `logs` key at all is the server's signal that resolution failed and
    // the sandbox was never created — a bad Inputs expression, a duplicate row
    // name. Telling an author whose `print()` is on line 1 to "add print()" is
    // the one instruction guaranteed not to help.
    const result: CodeTestResult = {
      ok: false,
      error: "couldn't read your Inputs",
      duration_ms: 0,
    };
    render(<CodeRunSection {...idle} result={result} />);
    fireEvent.click(screen.getByRole('tab', { name: /logs/i }));
    expect(screen.getByText(/failed before your code started/i)).toBeInTheDocument();
    expect(screen.queryByText(/Nothing logged/i)).not.toBeInTheDocument();
  });

  it('still says "nothing logged" when the code ran and printed nothing', () => {
    // An empty list is not the same signal: the sandbox existed and produced no
    // output, so `print()` is exactly the right advice.
    const result: CodeTestResult = { ok: false, error: 'boom', logs: [], duration_ms: 4 };
    render(<CodeRunSection {...idle} result={result} />);
    fireEvent.click(screen.getByRole('tab', { name: /logs/i }));
    expect(screen.getByText(/Nothing logged/i)).toBeInTheDocument();
  });

  it('renders captured logs on the Logs tab', () => {
    const result: CodeTestResult = { ok: true, items: [], logs: ['hi', 'there'], duration_ms: 3 };
    render(<CodeRunSection {...idle} result={result} />);
    fireEvent.click(screen.getByRole('tab', { name: /logs/i }));
    // Rendered as text in a <pre> — one line per captured log.
    expect(screen.getByText(/hi/).closest('pre')?.textContent).toBe('hi\nthere');
  });

  it('opens on the Error tab and shows the sanitized message with details', () => {
    const result: CodeTestResult = {
      ok: false,
      error: "ValueError: boom",
      detail: 'Traceback (most recent call last): …',
      duration_ms: 4,
    };
    render(<CodeRunSection {...idle} result={result} />);
    expect(screen.getByText('ValueError: boom')).toBeInTheDocument();
    fireEvent.click(screen.getByText(/show details/i));
    expect(screen.getByText(/traceback/i)).toBeInTheDocument();
  });

  /* Run Code has no run, so `$vars` is the flow's declared starting
     values. Everything else in this pane is what a real run would do; this is
     the one approximation, so it is stated rather than left to be inferred. */
  describe('the $vars note', () => {
    it('names the starting values the test resolved against', () => {
      const result: CodeTestResult = {
        ok: true,
        items: [],
        duration_ms: 5,
        variables: { retries: 3, label: 'draft' },
      };
      render(<CodeRunSection {...idle} result={result} />);
      const note = screen.getByText(/starting values, not a live run/i);
      expect(note).toBeInTheDocument();
      expect(note.textContent).toContain('retries 3');
      expect(note.textContent).toContain('label "draft"');
    });

    it('shows a declared-but-unset variable as — rather than omitting it', () => {
      // "unset" and "not declared at all" are different facts and only the
      // first appears here, which is why the server keeps the null key.
      const result: CodeTestResult = {
        ok: true,
        items: [],
        duration_ms: 5,
        variables: { unset: null },
      };
      render(<CodeRunSection {...idle} result={result} />);
      expect(screen.getByText(/starting values/i).textContent).toContain('unset —');
    });

    it('says it on a failed run too', () => {
      // The tab a failure opens on, and where the question is asked hardest.
      const result: CodeTestResult = {
        ok: false,
        error: 'ValueError: boom',
        duration_ms: 4,
        variables: { retries: 3 },
      };
      render(<CodeRunSection {...idle} result={result} />);
      expect(screen.getByText(/starting values, not a live run/i)).toBeInTheDocument();
    });

    it('says nothing when the flow declares no variables', () => {
      const result: CodeTestResult = { ok: true, items: [], duration_ms: 5, variables: {} };
      render(<CodeRunSection {...idle} result={result} />);
      expect(screen.queryByText(/starting values/i)).not.toBeInTheDocument();
    });

    it('says nothing when the server predates the field', () => {
      const result: CodeTestResult = { ok: true, items: [], duration_ms: 5 };
      render(<CodeRunSection {...idle} result={result} />);
      expect(screen.queryByText(/starting values/i)).not.toBeInTheDocument();
    });
  });

});

// The `▶ Run` trigger itself lives on the Code card title bar now (its own
// tests cover click/disabled) — `CodeRunSection` only renders results. This
// harness exercises `useCodeRun` the way `CodeRunButton` really does:
// calling `run()` directly, not through a DOM button this component no
// longer has.
function Harness({ values }: { values: Record<string, unknown> }) {
  const state = useCodeRun('flow-1', 'node-1', values);
  return (
    <>
      <button onClick={state.run}>trigger run</button>
      <CodeRunSection {...state} />
    </>
  );
}

describe('useCodeRun', () => {
  it('posts the node params to the test-code endpoint and renders the result', async () => {
    const fetchMock = stubFetch({ ok: true, items: [{ json: { n: 6 } }], logs: ['hi'], duration_ms: 9 });
    render(
      <Harness
        values={{
          code: 'items = items',
          language: 'python',
          input_data: [{ key: 'x', value: 5 }],
          timeout_s: 12,
        }}
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: 'trigger run' }));

    expect(await screen.findByText(/"n": 6/)).toBeInTheDocument();
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe('/api/flows/flow-1/nodes/node-1/test-code');
    expect(init.method).toBe('POST');
    expect(JSON.parse(String(init.body))).toEqual({
      code: 'items = items',
      language: 'python',
      input_data: [{ key: 'x', value: 5 }],
      network: 'off',
      network_hosts: [],
      timeout_s: 12,
    });
  });

  it('surfaces a failed request as an error result', async () => {
    stubFetch({ error: { code: 'rate_limited', message: 'too many runs — slow down' } }, 429);
    render(<Harness values={{ code: 'items = items' }} />);
    fireEvent.click(screen.getByRole('button', { name: 'trigger run' }));
    expect(await screen.findByText(/too many runs/i)).toBeInTheDocument();
  });
});

describe('Fix with AI', () => {
  const failed: CodeTestResult = { ok: false, error: 'KeyError: amount', duration_ms: 4 };

  it('offers a fix only when the run failed', () => {
    const onFixWithAi = vi.fn();
    render(<CodeRunSection {...idle} result={failed} onFixWithAi={onFixWithAi} />);
    fireEvent.click(screen.getByRole('button', { name: /fix with ai/i }));
    expect(onFixWithAi).toHaveBeenCalled();
  });

  it('shows no fix button on a successful run', () => {
    const ok: CodeTestResult = { ok: true, items: [], duration_ms: 3 };
    render(<CodeRunSection {...idle} result={ok} onFixWithAi={vi.fn()} />);
    expect(screen.queryByRole('button', { name: /fix with ai/i })).not.toBeInTheDocument();
  });

  it('stays out of the way when generation is unavailable', () => {
    render(<CodeRunSection {...idle} result={failed} />);
    expect(screen.queryByRole('button', { name: /fix with ai/i })).not.toBeInTheDocument();
  });
});

describe('adopt the run’s shape', () => {
  const ran: CodeTestResult = {
    ok: true,
    items: [{ json: { title: 'A', words: 3 } }, { json: { title: 'B', words: 5, draft: true } }],
    duration_ms: 7,
  };

  it('promotes the whole run’s shape, merged across items', () => {
    const onAdoptShape = vi.fn();
    render(<CodeRunSection {...idle} result={ran} onAdoptShape={onAdoptShape} />);
    fireEvent.click(screen.getByRole('button', { name: /use this shape/i }));
    expect(onAdoptShape).toHaveBeenCalledWith({
      type: 'object',
      properties: {
        title: { type: 'string', examples: ['A'] },
        words: { type: 'integer', examples: [3] },
        draft: { type: 'boolean', examples: [true] },
      },
    });
  });

  it('offers nothing to adopt when the run produced no items', () => {
    render(
      <CodeRunSection
        {...idle}
        result={{ ok: true, items: [], duration_ms: 2 }}
        onAdoptShape={vi.fn()}
      />,
    );
    expect(screen.queryByRole('button', { name: /use this shape/i })).not.toBeInTheDocument();
  });

  it('offers nothing to adopt from a failed run', () => {
    render(
      <CodeRunSection
        {...idle}
        result={{ ok: false, error: 'boom', duration_ms: 1 }}
        onAdoptShape={vi.fn()}
      />,
    );
    expect(screen.queryByRole('button', { name: /use this shape/i })).not.toBeInTheDocument();
  });
});

/**
 * The AI fallback. The rules being asserted are product rules, not
 * rendering details: the guess is offered only where the free exact answer does
 * not exist, it is labelled a guess, and an empty answer is an answer.
 */
describe('work out the shape from the code (AI half)', () => {
  const ran: CodeTestResult = {
    ok: true,
    items: [{ json: { title: 'A' } }],
    duration_ms: 7,
  };

  function InferHarness({ values, result }: { values: Record<string, unknown>; result?: CodeTestResult }) {
    return (
      <CodeRunSection
        {...idle}
        result={result ?? null}
        onAdoptShape={vi.fn()}
        schemaInfer={useSchemaInfer('flow-1', 'node-1', values)}
      />
    );
  }

  it('is offered before any run, when there is nothing to observe', () => {
    render(<InferHarness values={{ code: 'items = fetch_orders()' }} />);
    expect(screen.getByRole('button', { name: /work out the shape/i })).toBeEnabled();
  });

  it('stays hidden when a successful run already gives the exact answer', () => {
    // The deterministic half is free and correct. Offering a paid guess beside
    // it would only invite people to pick the worse one.
    render(<InferHarness values={{ code: 'items = items' }} result={ran} />);
    expect(screen.queryByRole('button', { name: /work out the shape/i })).not.toBeInTheDocument();
  });

  it('is still offered when the run failed — that is the case it exists for', () => {
    render(
      <InferHarness
        values={{ code: 'items = call_the_api()' }}
        result={{ ok: false, error: 'no credential', duration_ms: 1 }}
      />,
    );
    expect(screen.getByRole('button', { name: /work out the shape/i })).toBeInTheDocument();
  });

  it('has nothing to read until some code is written', () => {
    render(<InferHarness values={{ code: '   ' }} />);
    expect(screen.getByRole('button', { name: /work out the shape/i })).toBeDisabled();
  });

  it('sends the editor buffer and labels what comes back as a guess', async () => {
    const fetchMock = stubFetch({
      json_schema: { type: 'object', properties: { total: { type: 'number' } } },
      summary: 'Emits one row holding the total.',
    });
    render(<InferHarness values={{ code: 'items = total()', language: 'javascript' }} />);
    fireEvent.click(screen.getByRole('button', { name: /work out the shape/i }));

    expect(await screen.findByText(/a guess from your code/i)).toBeInTheDocument();
    expect(screen.getByText(/emits one row holding the total/i)).toBeInTheDocument();
    // Rule 2, said out loud where the author decides whether to trust it.
    expect(screen.getByText(/nothing is marked required/i)).toBeInTheDocument();

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe('/api/flows/flow-1/nodes/node-1/infer-output-schema');
    expect(JSON.parse(String(init.body))).toEqual({
      code: 'items = total()',
      language: 'javascript',
    });
  });

  it('applies the guess through the ordinary param change', async () => {
    stubFetch({ json_schema: { type: 'object', properties: { total: { type: 'number' } } }, summary: '' });
    const onAdoptShape = vi.fn();
    function Applied() {
      return (
        <CodeRunSection
          {...idle}
          onAdoptShape={onAdoptShape}
          schemaInfer={useSchemaInfer('flow-1', 'node-1', { code: 'items = total()' })}
        />
      );
    }
    render(<Applied />);
    fireEvent.click(screen.getByRole('button', { name: /work out the shape/i }));
    fireEvent.click(await screen.findByRole('button', { name: /use this shape/i }));

    expect(onAdoptShape).toHaveBeenCalledWith({
      type: 'object',
      properties: { total: { type: 'number' } },
    });
    // The preview is about one snapshot of the code, so it does not outlive
    // the decision.
    expect(screen.queryByText(/a guess from your code/i)).not.toBeInTheDocument();
  });

  it('drops the guess as soon as the code changes under it', async () => {
    stubFetch({ json_schema: { type: 'object', properties: { a: { type: 'string' } } }, summary: '' });
    const { rerender } = render(<InferHarness values={{ code: 'items = one()' }} />);
    fireEvent.click(screen.getByRole('button', { name: /work out the shape/i }));
    expect(await screen.findByText(/a guess from your code/i)).toBeInTheDocument();

    // A guess applied to code that no longer exists is the one genuinely
    // harmful outcome, so an edit retires it rather than leaving it applyable.
    rerender(<InferHarness values={{ code: 'items = something_else()' }} />);
    expect(screen.queryByText(/a guess from your code/i)).not.toBeInTheDocument();
  });

  it('says so plainly when the model could not work it out', async () => {
    // `output_schema` is allowed to stay empty — an assist that found nothing
    // has nothing to apologise for, and must not read as a broken step.
    stubFetch({ json_schema: null, summary: '' });
    render(<InferHarness values={{ code: 'do_something()' }} />);
    fireEvent.click(screen.getByRole('button', { name: /work out the shape/i }));
    expect(await screen.findByText(/couldn’t work out a shape/i)).toBeInTheDocument();
  });

  it('surfaces a refused request instead of a silent nothing', async () => {
    stubFetch({ error: { code: 'rate_limited', message: 'too many requests — slow down' } }, 429);
    render(<InferHarness values={{ code: 'items = items' }} />);
    fireEvent.click(screen.getByRole('button', { name: /work out the shape/i }));
    expect(await screen.findByText(/too many requests/i)).toBeInTheDocument();
  });
});
