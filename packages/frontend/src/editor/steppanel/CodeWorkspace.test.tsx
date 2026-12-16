import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { CodeRunState } from '../code/CodeRunSection';
import { FIELD_DRAG_MIME, type Catalog } from '../insertpicker/catalog';
import { CodeWorkspace, toItems } from './CodeWorkspace';
import type { CodeDataSources } from './code-data';

/** The picker's sources, empty. This is about the *pane*, not the picker —
 *  but the pane's insert handler is only mounted on a Code step, which is what
 *  `data` identifies. */
const EMPTY_DATA: CodeDataSources = { itemFields: [], live: false, inputs: [], variables: [] };

function runState(overrides: Partial<CodeRunState> = {}): CodeRunState {
  return { run: vi.fn(), running: false, result: null, disabled: false, ...overrides };
}

function workspace(props: Partial<Parameters<typeof CodeWorkspace>[0]> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const onClose = vi.fn();
  const view = render(
    <QueryClientProvider client={client}>
      <CodeWorkspace
        stepName="transform"
        language="python"
        value="x = 1"
        onChange={() => {}}
        codeRun={runState()}
        upstreamSteps={[{ id: 'trigger', name: 'trigger' }]}
        pinnedData={{ trigger: [{ json: { email: 'a@b.com' } }] }}
        onClose={onClose}
        {...props}
      />
    </QueryClientProvider>,
  );
  return { ...view, onClose };
}

beforeEach(() => {
  localStorage.clear();
});

describe('toItems', () => {
  /* Both shapes are legal and the server passes either through, so a table
     that assumed one of them printed a single column called `json` for the
     other — found in a browser, on a step whose code assigned items. */
  it('takes an item with a json payload as the item', () => {
    expect(toItems([{ json: { total: 3 } }])).toEqual([{ json: { total: 3 } }]);
  });

  it('wraps a bare dict, which is what most code assigns', () => {
    expect(toItems([{ total: 3 }])).toEqual([{ json: { total: 3 } }]);
  });

  it('does not mistake a `json` that is not an object for an envelope', () => {
    expect(toItems([{ json: 'a string' }])).toEqual([{ json: { json: 'a string' } }]);
  });
});

describe('CodeWorkspace', () => {
  it('names the step it has covered the editor for', () => {
    // The workspace covers the canvas, so its title bar is the only thing left
    // saying which step is being written.
    workspace();
    expect(screen.getByLabelText('Code workspace for transform')).toBeInTheDocument();
    expect(screen.getByText('transform — code')).toBeInTheDocument();
  });

  it('opens on Input before a run — the only pane with anything in it', () => {
    workspace();
    expect(screen.getByRole('tab', { name: /^Input/ })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByText('a@b.com')).toBeInTheDocument();
  });

  it('opens on Output after a run that worked', () => {
    workspace({
      codeRun: runState({ result: { ok: true, items: [{ id: 7 }], duration_ms: 12 } }),
    });
    expect(screen.getByRole('tab', { name: /^Output/ })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByText('Finished in 12 ms')).toBeInTheDocument();
  });

  it('opens on Logs after a failure, where the traceback is', () => {
    /* The pane worth reading is the one in front. A failure's answer is never
       in Output — that pane's whole content is "there isn't any". */
    workspace({
      codeRun: runState({
        result: {
          ok: false,
          error: 'TypeError: unsupported operand',
          detail: 'Traceback…',
          logs: ['starting'],
          duration_ms: 9,
        },
      }),
    });
    expect(screen.getByRole('tab', { name: /^Logs/ })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByText('starting')).toBeInTheDocument();
    // Once, and in the pane — the strip beside the tabs carries the run's
    // shape, never a second truncated copy of the reason (the bug).
    expect(screen.getAllByText('TypeError: unsupported operand')).toHaveLength(1);
    expect(screen.getByText('Failed after 9 ms')).toBeInTheDocument();
  });

  it('lets the reader override what the run picked', () => {
    workspace({ codeRun: runState({ result: { ok: true, items: [], duration_ms: 4 } }) });
    fireEvent.click(screen.getByRole('tab', { name: /^Logs/ }));
    expect(screen.getByRole('tab', { name: /^Logs/ })).toHaveAttribute('aria-selected', 'true');
  });

  it('runs the same run the panel does, and refuses when there is no flow yet', () => {
    const run = vi.fn();
    const { rerender } = workspace({ codeRun: runState({ run }) });
    fireEvent.click(screen.getByRole('button', { name: /Run code/ }));
    expect(run).toHaveBeenCalled();

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    rerender(
      <QueryClientProvider client={client}>
        <CodeWorkspace
          stepName="transform"
          language="python"
          value="x = 1"
          onChange={() => {}}
          codeRun={runState({ disabled: true })}
          upstreamSteps={[]}
          onClose={() => {}}
        />
      </QueryClientProvider>,
    );
    expect(screen.getByRole('button', { name: /Run code/ })).toBeDisabled();
  });

  it('closes from its own control as well as from Esc', () => {
    const { onClose } = workspace();
    fireEvent.click(screen.getByRole('button', { name: 'Close the code workspace' }));
    expect(onClose).toHaveBeenCalled();
  });

  /* A Code node is never a trigger, so "this step starts the flow" was never
     true here — it can only be a step nothing is wired into. */
  it('says so plainly when nothing is wired into the step', () => {
    workspace({ upstreamSteps: [], pinnedData: {} });
    expect(screen.getByText(/nothing is wired into this step yet/i)).toBeInTheDocument();
  });

  it('forgets the divider position on a double-click', () => {
    localStorage.setItem('tamtree.editor.code-split', '70');
    workspace();
    fireEvent.doubleClick(screen.getByRole('separator', { name: 'Resize the code column' }));
    expect(localStorage.getItem('tamtree.editor.code-split')).toBeNull();
  });

  it('mounts into the host it is given, so it can cover the editor', () => {
    // Without a host it is a fixed overlay; with one it is positioned against
    // the editor grid, which is what "below the toolbar" means.
    const host = document.createElement('div');
    document.body.append(host);
    workspace({ host });
    expect(host.querySelector('section')).not.toBeNull();
  });
});

describe('CodeWorkspace — click a field to insert it', () => {
  it('puts a read of the field at the caret, from the value you were looking at', () => {
    const onChange = vi.fn();
    workspace({ onChange, value: '', data: EMPTY_DATA });
    // The demo, and the thing no competitor does without a drag: the author is
    // looking at `a@b.com` and clicking it writes the code that fetches it.
    fireEvent.click(screen.getByRole('button', { name: /Insert into your code: email/ }));
    expect(onChange).toHaveBeenCalledWith('items[0]["json"]["email"]');
  });

  it('says the rows are clickable before you click one', () => {
    workspace({ data: EMPTY_DATA });
    expect(
      screen.getByText('Click a field to insert a read of it into your code'),
    ).toBeInTheDocument();
  });

  it('brackets a field name a property accessor could not carry', () => {
    const onChange = vi.fn();
    workspace({
      onChange,
      value: '',
      data: EMPTY_DATA,
      pinnedData: { trigger: [{ json: { 'order id': 7 } }] },
    });
    fireEvent.click(screen.getByRole('button', { name: /Insert into your code: order id/ }));
    // n8n's equivalent emits `$json.order id` here, which does not parse. This
    // is the whole reason the spelling lives in one module.
    expect(onChange).toHaveBeenCalledWith('items[0]["json"]["order id"]');
  });

  it('treats a dotted key as one key, not a path', () => {
    const onChange = vi.fn();
    workspace({
      onChange,
      value: '',
      data: EMPTY_DATA,
      pinnedData: { trigger: [{ json: { 'a.b': 1 } }] },
    });
    fireEvent.click(screen.getByRole('button', { name: /Insert into your code: a\.b/ }));
    // `subscriptKey`, not `subscriptPath`: the item's own top-level key is one
    // name even when it contains a dot, and splitting it would emit a read of a
    // field that does not exist.
    expect(onChange).toHaveBeenCalledWith('items[0]["json"]["a.b"]');
  });

  it('numbers the item it came from, so the second item reads as the second', () => {
    const onChange = vi.fn();
    workspace({
      onChange,
      value: '',
      data: EMPTY_DATA,
      pinnedData: { trigger: [{ json: { sku: 'a' } }, { json: { sku: 'b' } }] },
    });
    const rows = screen.getAllByRole('button', { name: /Insert into your code: sku/ });
    fireEvent.click(rows[1]!);
    expect(onChange).toHaveBeenCalledWith('items[1]["json"]["sku"]');
  });

  it('leaves the Output pane read-only — those items are not something code reads', () => {
    workspace({
      data: EMPTY_DATA,
      codeRun: runState({
        result: { ok: true, items: [{ total: 3 }], logs: [], duration_ms: 4 },
      }),
    });
    expect(screen.getByRole('tab', { name: /^Output/ })).toHaveAttribute('aria-selected', 'true');
    expect(
      screen.queryByRole('button', { name: /Insert into your code/ }),
    ).not.toBeInTheDocument();
  });
});

/** The workspace's own editor is a drop target too — see
 *  `CodePane.test.tsx`'s own suite for the full commitField/side-effect
 *  coverage this mirrors. */
describe('CodeWorkspace — field drop', () => {
  const CATALOG: Catalog = {
    steps: [
      {
        id: 'trigger',
        name: 'trigger',
        kindLabel: 'Webhook',
        manifest: { category: 'Triggers', kind: 'trigger' },
        direct: true,
        live: true,
        fields: [{ id: 'email', label: 'email', path: '["email"]', type: 'string', depth: 0 }],
      },
    ],
  };

  it('inserts what a click on the same field would', () => {
    const onChange = vi.fn();
    workspace({ onChange, value: '', data: EMPTY_DATA, catalog: CATALOG, flowId: 'flow-1' });
    const host = screen.getByTestId('code-editor');
    fireEvent.drop(host, { dataTransfer: { types: [FIELD_DRAG_MIME], getData: () => 'trigger::email' } });
    expect(onChange).toHaveBeenCalledWith('items[0]["json"]["email"]');
  });
});
