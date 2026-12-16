import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { diffLines } from '../../lib/api/codegen';
import { CodeGenSection, useCodeGen } from './CodeGenSection';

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

/** A host that drives the hook the way ParamPanel does. */
function Host({
  code = '',
  onApply = vi.fn(),
  lastError,
  mode = 'write' as const,
  onApplied,
}: {
  code?: string;
  onApply?: (code: string) => void;
  lastError?: { error?: string | null; logs?: string[] | null };
  mode?: 'write' | 'fix';
  onApplied?: (mode: 'write' | 'modify' | 'fix') => void;
}) {
  const gen = useCodeGen(
    'flow-1',
    'node-1',
    { code, language: 'python' },
    onApply,
    lastError,
    onApplied,
  );
  return (
    <>
      <button type="button" onClick={() => gen.start(mode)}>
        open
      </button>
      <CodeGenSection gen={gen} />
    </>
  );
}

async function openAndGenerate(reply: { code: string; summary: string }) {
  const fetchMock = stubFetch(reply);
  fireEvent.click(screen.getByRole('button', { name: 'open' }));
  fireEvent.change(screen.getByLabelText(/describe what this step should do/i), {
    target: { value: 'double the amounts' },
  });
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: /generate/i }));
  });
  return fetchMock;
}

describe('diffLines', () => {
  it('marks only the changed lines', () => {
    const lines = diffLines('a\nb\nc', 'a\nB\nc');
    expect(lines.filter((l) => l.kind === 'same').map((l) => l.text)).toEqual(['a', 'c']);
    expect(lines.filter((l) => l.kind === 'add').map((l) => l.text)).toEqual(['B']);
    expect(lines.filter((l) => l.kind === 'remove').map((l) => l.text)).toEqual(['b']);
  });

  it('treats an empty original as all additions', () => {
    expect(diffLines('', 'x = 1')).toEqual([{ kind: 'add', text: 'x = 1' }]);
  });
});

describe('CodeGenSection', () => {
  it('is closed until the user asks for it', () => {
    render(<Host />);
    expect(screen.queryByLabelText(/describe what this step should do/i)).not.toBeInTheDocument();
  });

  it('carries the Beta label', () => {
    render(<Host />);
    fireEvent.click(screen.getByRole('button', { name: 'open' }));
    expect(screen.getByText('Beta')).toBeInTheDocument();
  });

  it('shows generated code for an empty step and inserts it on confirm', async () => {
    const onApply = vi.fn();
    render(<Host onApply={onApply} />);
    await openAndGenerate({ code: 'items = []', summary: 'Empties the list.' });

    expect(await screen.findByText(/empties the list/i)).toBeInTheDocument();
    // An empty step skips the diff — there is nothing to compare against.
    expect(screen.queryByLabelText('Proposed changes')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /insert/i }));
    expect(onApply).toHaveBeenCalledWith('items = []');
  });

  it('shows a diff when the step already has code', async () => {
    render(<Host code={'x = 1\ny = 2'} />);
    await openAndGenerate({ code: 'x = 1\ny = 3', summary: 'Bumps y.' });

    const diff = await screen.findByLabelText('Proposed changes');
    expect(diff).toHaveTextContent('- y = 2');
    expect(diff).toHaveTextContent('+ y = 3');
    expect(screen.getByRole('button', { name: /apply/i })).toBeInTheDocument();
  });

  it('applies nothing when the user discards', async () => {
    const onApply = vi.fn();
    render(<Host code="x = 1" onApply={onApply} />);
    await openAndGenerate({ code: 'x = 2', summary: '' });

    fireEvent.click(await screen.findByRole('button', { name: /discard/i }));
    expect(onApply).not.toHaveBeenCalled();
    expect(screen.queryByLabelText('Proposed changes')).not.toBeInTheDocument();
  });

  it('sends modify — not write — when the step already has code', async () => {
    render(<Host code="x = 1" />);
    const fetchMock = await openAndGenerate({ code: 'x = 2', summary: '' });
    const body = JSON.parse(String(fetchMock.mock.calls[0][1].body));
    expect(body.mode).toBe('modify');
    expect(body.current_code).toBe('x = 1');
  });

  it('threads the failed run’s error and logs in fix mode', async () => {
    render(
      <Host
        mode="fix"
        code="items = items['x']"
        lastError={{ error: 'TypeError: bad index', logs: ['before the crash'] }}
      />,
    );
    const fetchMock = await openAndGenerate({ code: 'items = items', summary: 'Fixed.' });
    const body = JSON.parse(String(fetchMock.mock.calls[0][1].body));
    expect(body.mode).toBe('fix');
    expect(body.error).toBe('TypeError: bad index');
    expect(body.logs).toEqual(['before the crash']);
  });

  it('calls onApplied with the mode after applying (the fix focus nudge)', async () => {
    const onApplied = vi.fn();
    render(<Host mode="fix" code="x = 1" lastError={{ error: 'boom' }} onApplied={onApplied} />);
    await openAndGenerate({ code: 'x = 2', summary: 'Fixed.' });
    fireEvent.click(await screen.findByRole('button', { name: /apply/i }));
    expect(onApplied).toHaveBeenCalledWith('fix');
  });

  it('never auto-applies: applying is always a separate click', async () => {
    const onApply = vi.fn();
    render(<Host code="x = 1" onApply={onApply} />);
    await openAndGenerate({ code: 'import os', summary: 'Imports os.' });

    await screen.findByLabelText('Proposed changes');
    expect(onApply).not.toHaveBeenCalled();
    expect(screen.getByText(/check it, then run it/i)).toBeInTheDocument();
  });

  it('surfaces a failed generation without losing the prompt bar', async () => {
    // The envelope: `code` is what makes the client parse it as an error.
    stubFetch({ error: { code: 'rate_limited', message: 'too many requests — slow down' } }, 429);
    render(<Host />);
    fireEvent.click(screen.getByRole('button', { name: 'open' }));
    fireEvent.change(screen.getByLabelText(/describe what this step should do/i), {
      target: { value: 'x' },
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /generate/i }));
    });
    await waitFor(() => expect(screen.getByText(/slow down/i)).toBeInTheDocument());
    expect(screen.getByLabelText(/describe what this step should do/i)).toBeInTheDocument();
  });
});
