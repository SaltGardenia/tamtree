import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { Credential, CredentialTypeSpec } from '../../lib/api/credentials';
import type { StepContract, TriggerHealth } from '../../lib/api/flows';
import { isFieldVisible, ParamPanel, parseJsonParam } from './ParamPanel';
import type { NodeRunState } from '../run/run';
import {
  DEFAULT_NODE_SETTINGS,
  type CredentialRequirement,
  type NodeInstance,
  type NodeManifest,
  type NodeSettings,
  type ParamField,
} from '../types';

interface PanelOptions {
  /** The editor URL the panel opens at (`?run=…` picks a past run in Tests). */
  initialEntries?: string[];
  /** Workspace agents by id: each one answers `GET /api/agents/{id}`, and all
   *  of them the `GET /api/agents` list (the lead cards). */
  agents?: Record<string, Record<string, unknown>>;
  /** Manifest-level credential slots (`NodeManifest.credentials`). */
  slots?: CredentialRequirement[];
  /** Existing `NodeInstance.credentials` bindings (slot type -> id). */
  bound?: Record<string, string>;
  /** Workspace credentials returned by /api/credentials. */
  credentials?: Credential[];
  /** Type registry returned by /api/credentials/types. */
  credentialTypes?: CredentialTypeSpec[];
  /** Registered-trigger health for the "Trigger activity" section. */
  health?: TriggerHealth;
  /** Override the manifest `name` (e.g. `tamtree.code` for the rows editor). */
  name?: string;
  /** Override the manifest kind. Defaults to `action`; a trigger is how
   *  DataStrip (the remaining Input-adjacent surface) is mounted. */
  kind?: NodeManifest['kind'];
  /** What `/api/knowledge-bases` returns for the `listKnowledgeBases`
   *  registry entry — `'error'` makes the call fail instead. */
  knowledgeBases?: { id: string; name: string }[] | 'error';
  /** Node-level settings on the instance (retries / on_error / timeout). */
  settings?: Partial<NodeSettings>;
  /** The instance's existing note, if any. */
  note?: string | null;
  /** What `/api/app-runtime` reports for this workspace. Omitted → the
   *  catch-all below answers `{items: []}`, which reads as no tier information
   *  and renders nothing, the same as a server predating the endpoint. */
  appRuntime?: Record<string, unknown>;
  /** Contracts (`GET …/steps/{id}/contract`), by node id — served to
   *  whichever upstream step the panel asks the network for once its own
   *  `wantsContracts` gate opens (the insert picker's `onWantData`, its
   *  own trigger). */
  contracts?: Record<string, StepContract>;
  /** Extra props under test — the footer actions, the settings editor, and
   *  the header's last-run line all appear only when their prop is supplied. */
  props?: Partial<Parameters<typeof ParamPanel>[0]>;
}

function panel(
  params: ParamField[],
  values: Record<string, unknown> = {},
  upstream: string[] = [],
  options: PanelOptions = {},
) {
  const manifest: NodeManifest = {
    name: options.name ?? 'tamtree.demo',
    display_name: 'Demo Step',
    description: '',
    category: 'Core',
    kind: options.kind ?? 'action',
    inputs: [],
    outputs: [],
    params,
    ...(options.slots ? { credentials: options.slots } : {}),
  };
  const instance: NodeInstance = {
    id: 'demo_1',
    type: 'tamtree.demo',
    type_version: 1,
    params: values,
    position: [0, 0],
    settings: { ...DEFAULT_NODE_SETTINGS, ...options.settings },
    credentials: options.bound ?? {},
    note: options.note ?? null,
  };
  const onChange = vi.fn();
  const onCredentialChange = vi.fn();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const json = (body: unknown) =>
    Promise.resolve(
      new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
  vi.stubGlobal(
    'fetch',
    vi.fn().mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/api/credentials/types')) {
        return json({ items: options.credentialTypes ?? [] });
      }
      if (url.endsWith('/api/credentials')) return json({ items: options.credentials ?? [] });
      if (url.endsWith('/api/app-runtime')) return json(options.appRuntime ?? { items: [] });
      const agentMatch = url.match(/\/api\/agents\/([^/?]+)$/);
      if (agentMatch && options.agents?.[agentMatch[1]!]) {
        return json(options.agents[agentMatch[1]!]);
      }
      if (url.endsWith('/api/agents')) return json({ items: Object.values(options.agents ?? {}) });
      if (url.endsWith('/api/knowledge-bases')) {
        if (options.knowledgeBases === 'error') {
          return Promise.resolve(new Response('nope', { status: 500 }));
        }
        return json({ items: options.knowledgeBases ?? [] });
      }
      const contractMatch = url.match(/\/steps\/([^/?]+)\/contract/);
      if (contractMatch) {
        const nodeId = decodeURIComponent(contractMatch[1]!);
        const contract = options.contracts?.[nodeId];
        if (contract) return json(contract);
      }
      return json({ items: [] });
    }),
  );
  const result = render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={options.initialEntries}>
        <ParamPanel
          instance={instance}
          manifest={manifest}
          health={options.health}
          upstreamNames={upstream}
          onChange={onChange}
          onCredentialChange={onCredentialChange}
          {...options.props}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...result, onChange, onCredentialChange };
}

/** **there is no tab bar.** The body is one scroll, so Configure's
 *  and Test's content is simply present, and Advanced is a collapsed
 *  disclosure at the foot.
 *
 *  Kept under the old name so the ~20 call sites still read as "make this
 *  section's content reachable", which is the thing they actually mean. Only
 *  Advanced does any work now: `<details>` keeps its children in the DOM, but
 *  asserting on content inside a closed disclosure would pass while the user
 *  cannot see it, so the tests still open it. */
function openTab(name: 'Configure' | 'Test' | 'Advanced') {
  if (name !== 'Advanced') return;
  const summary = screen.getByText('Error handling & retries').closest('summary');
  if (summary) fireEvent.click(summary);
}

// One field of each ParamField.type, snapshotted in isolation so a control's
// markup is pinned per type (the "snapshot per field type" accept).
const FIELDS: Record<string, ParamField> = {
  string: { name: 'name', label: 'Name', type: 'string' },
  number: { name: 'count', label: 'Count', type: 'number', default: 3 },
  boolean: { name: 'on', label: 'Enabled', type: 'boolean', default: true },
  options: {
    name: 'method',
    label: 'Method',
    type: 'options',
    options: [
      { value: 'GET', label: 'GET' },
      { value: 'POST', label: 'POST' },
    ],
  },
  multi_options: {
    name: 'tags',
    label: 'Tags',
    type: 'multi_options',
    options: [
      { value: 'a', label: 'Alpha' },
      { value: 'b', label: 'Beta' },
    ],
  },
  json: { name: 'body', label: 'Body', type: 'json', default: {} },
  code: { name: 'code', label: 'Code', type: 'code' },
  credential: { name: 'cred', label: 'Credential', type: 'credential' },
  notice: { name: 'note', label: 'Heads up', type: 'notice', description: 'Read me first.' },
  collection: { name: 'items', label: 'Items', type: 'collection', default: [] },
  load_options: {
    name: 'channel',
    label: 'Channel',
    type: 'options',
    load_options_method: 'listChannels',
  },
};

describe('ParamPanel field rendering', () => {
  for (const [name, field] of Object.entries(FIELDS)) {
    it(`renders the ${name} field`, () => {
      const { container } = panel([field]);
      expect(container).toMatchSnapshot();
    });
  }

  it('does not put an Input card on an action step', () => {
    panel([FIELDS.string], {}, ['webhook_trigger_1']);
    expect(screen.queryByText('Input')).not.toBeInTheDocument();
    expect(
      screen.queryByText(
        'Nothing is wired into this step yet, so it receives no data. Connect a step before it.',
      ),
    ).not.toBeInTheDocument();
  });

  it('opens a Manual Trigger on its purpose, then the data it sends', () => {
    panel([FIELDS.string], {}, [], { kind: 'trigger', name: 'tamtree.manual_trigger' });
    expect(screen.getByRole('heading', { name: 'You start it, by hand' })).toBeInTheDocument();
    expect(screen.getByText('Data it sends')).toBeInTheDocument();
    expect(screen.getByText('Your values')).toBeInTheDocument();
    expect(screen.queryByText('Input')).not.toBeInTheDocument();
  });

  it('says a past run picked in Tests is read-only, in the band above the data', () => {
    panel([FIELDS.string], {}, [], {
      kind: 'trigger',
      name: 'tamtree.manual_trigger',
      initialEntries: ['/flows/f/edit?run=run-0000b8e1fe'],
    });
    const band = screen.getByTestId('read-only-band');
    expect(band).toHaveTextContent('Read-only view');
    expect(band).toHaveTextContent('Run #b8e1fe’s input, picked in Tests.');
    expect(
      band.compareDocumentPosition(screen.getByText('Data it sends')) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it('keeps the purpose card to the Manual Trigger', () => {
    panel([FIELDS.string], {}, [], { kind: 'trigger', name: 'tamtree.webhook_trigger' });
    expect(screen.queryByText('You start it, by hand')).not.toBeInTheDocument();
    expect(screen.getByText('Data it sends')).toBeInTheDocument();
  });

  it('shows the empty state when no node is selected', () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <MemoryRouter>
        <QueryClientProvider client={client}>
          <ParamPanel instance={null} manifest={null} upstreamNames={[]} onChange={vi.fn()} />
        </QueryClientProvider>
      </MemoryRouter>,
    );
    expect(screen.getByText(/select a step to configure/i)).toBeInTheDocument();
  });

  it('reports edits to string fields via onChange (pill editor)', () => {
    const { onChange } = panel([FIELDS.string]);
    const box = screen.getByRole('textbox', { name: 'Name' });
    box.textContent = 'hello';
    fireEvent.input(box);
    expect(onChange).toHaveBeenCalledWith('name', 'hello');
  });

  it('offers the data picker on string fields', () => {
    panel([FIELDS.string]);
    expect(screen.getByRole('button', { name: 'Insert data' })).toBeInTheDocument();
  });

  /* The button drops a *reference* into the field, resolved at run time — so
     on a param read where no run exists it can only mislead. The affordance is
     the claim; see `literal_only`. */
  it('offers no expression affordances on a literal-only param', () => {
    panel([{ ...FIELDS.string, literal_only: true }]);
    expect(screen.queryByRole('button', { name: 'Insert data' })).toBeNull();
    // Role-agnostic: the control is a switch in a bottom toolbar and a button
    // in a one-line inline-end one, and absence has to hold for both.
    expect(screen.queryByLabelText(/edit as expression/i)).toBeNull();
    expect(screen.getByRole('textbox', { name: 'Name' })).toBeInTheDocument();
  });

  it('still edits a literal-only param', () => {
    const { onChange } = panel([{ ...FIELDS.string, literal_only: true }]);
    fireEvent.change(screen.getByRole('textbox', { name: 'Name' }), {
      target: { value: 'orders-9f2c' },
    });
    expect(onChange).toHaveBeenCalledWith('name', 'orders-9f2c');
  });

  it('renders the CodeMirror editor for code fields', () => {
    panel([FIELDS.code], {}, ['Tidy order data', 'Fetch orders']);
    const host = screen.getByTestId('code-editor');
    expect(host.querySelector('.cm-editor')).not.toBeNull();
  });

  const inputDataField: ParamField = {
    name: 'input_data',
    label: 'Inputs',
    type: 'collection',
    description:
      'Tamtree works these out before your code runs, then hands them over. Your code just reads the value — {{ }} never goes inside code.',
  };

  it('adds an Input Data row and round-trips it into the param value', () => {
    const { onChange } = panel([inputDataField], {}, ['Tidy order data'], {
      name: 'tamtree.code',
    });
    fireEvent.click(screen.getByRole('button', { name: /add input/i }));
    fireEvent.change(screen.getByLabelText('Input name 1'), { target: { value: 'who' } });
    // The value control is the pill editor now, not a bare input — a
    // Code step's inputs are exactly where an upstream reference belongs.
    const valueBox = screen.getByRole('textbox', { name: 'Input value 1' });
    valueBox.textContent = '{{ steps.a }}';
    fireEvent.input(valueBox);
    expect(onChange).toHaveBeenLastCalledWith('input_data', [
      { key: 'who', value: '{{ steps.a }}' },
    ]);
  });

  it('offers the data picker on an Input Data row', () => {
    panel([inputDataField], { input_data: [{ key: 'who', value: '' }] }, ['Fetch orders'], {
      name: 'tamtree.code',
      props: { upstreamSteps: [{ id: 'fetch', name: 'Fetch orders' }] },
    });
    expect(screen.getByRole('button', { name: 'Insert data' })).toBeInTheDocument();
  });

  it('offers Run code on the Code field header row', () => {
    panel([FIELDS.code], {}, [], { name: 'tamtree.code' });
    openTab('Test'); // Running the step is what the Test tab is for
    // The Code card has no title bar of its own: its field row reads
    // `CODE * · language · Run code`, so the run trigger shares the row with
    // the label.
    const header = screen.getByText(FIELDS.code.label).closest('div');
    expect(header).not.toBeNull();
    expect(within(header!).getByRole('button', { name: /run code/i })).toBeInTheDocument();
    expect(screen.getByText(/run your code to see its output here/i)).toBeInTheDocument();
  });

  it('mounts the insert picker on the Code node (design spec)', () => {
    panel([FIELDS.code], { input_data: [{ key: 'api key', value: '1' }] }, [], {
      name: 'tamtree.code',
    });
    // The snapshot above pins the *negative* — a `code` param on a node that is
    // not the Code node has no sandbox to describe and gets neither. This is
    // the positive, and it is the one that would break silently: the picker
    // hangs off `codeCatalog`, which only the Code node threads.
    // The Code pane and each Input Data row now share the `{ } Insert data`
    // chip — two of them on this fixture. Presence is the assertion.
    expect(screen.getAllByRole('button', { name: 'Insert data' }).length).toBeGreaterThan(0);
    expect(screen.getByText('inputs["api key"]')).toBeInTheDocument();
    expect(screen.queryByText('items = [...]')).not.toBeInTheDocument();
  });

  it('creates a visible Input Data row from an indirect pick (option 2)', async () => {
    const { onChange } = panel([FIELDS.code], {}, [], {
      name: 'tamtree.code',
      contracts: {
        trigger: {
          node_id: 'trigger',
          port: 'main',
          provenance: null,
          json_schema: {},
          fields: [
            {
              name: 'email',
              path: 'body.email',
              expression: '["body"]["email"]',
              type: 'string',
              required: false,
              sample: 'ada@example.com',
              children: [],
              description: null,
            },
          ],
          drift: [],
          sources: [],
          sample_source: 'run',
          run_id: null,
        },
      },
      props: {
        flowId: 'flow-1',
        upstreamSteps: [
          { id: 'fetch_user', name: 'fetch_user' },
          { id: 'trigger', name: 'trigger', isTrigger: true },
        ],
      },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Insert data' }));
    // `trigger` is the earlier, indirect step — reachable from the
    // picker, dimmed, under "needs a row". Picking one of its fields inserts
    // `inputs['...']` and, visibly, creates the row that makes the read real.
    fireEvent.click(await screen.findByRole('button', { name: /^body\.email/ }));
    expect(onChange).toHaveBeenCalledWith('input_data', [
      { key: 'body.email', value: '{{ $node("trigger").json["body"]["email"] }}' },
    ]);
  });

  it('starts the Inputs section shut, with the count and accessors on the summary', () => {
    const { container } = panel(
      [FIELDS.code, inputDataField],
      { input_data: [{ key: 'number1', value: '1' }, { key: 'who', value: 'ada' }] },
      [],
      { name: 'tamtree.code' },
    );
    const details = container.querySelector('details');
    expect(details).not.toBeNull();
    expect(details!.open).toBe(false);
    const summary = details!.querySelector('summary')!;
    expect(summary.textContent).toMatch(/2\s+inputs/);
    // Shut is only acceptable because the summary keeps the answer to "what can
    // my code read" on screen — a bare count without the accessors would take
    //  back.
    expect(summary.textContent).toContain('inputs["number1"] · inputs["who"]');
  });

  it('keeps the Inputs section shut when the picker creates a row — the caret stays in the editor', async () => {
    // One row already exists, so the section is on screen and shut — which is
    // the state a picker-created row has to survive *without* expanding.
    const { container } = panel(
      [FIELDS.code, inputDataField],
      { input_data: [{ key: 'existing', value: '1' }] },
      [],
      {
        name: 'tamtree.code',
        contracts: {
          trigger: {
            node_id: 'trigger',
            port: 'main',
            provenance: null,
            json_schema: {},
            fields: [
              {
                name: 'email',
                path: 'body.email',
                expression: '["body"]["email"]',
                type: 'string',
                required: false,
                sample: 'ada@example.com',
                children: [],
                description: null,
              },
            ],
            drift: [],
            sources: [],
            sample_source: 'run',
            run_id: null,
          },
          fetch_user: {
            node_id: 'fetch_user',
            port: 'main',
            provenance: null,
            json_schema: {},
            fields: [],
            drift: [],
            sources: [],
            sample_source: 'run',
            run_id: null,
          },
        },
        props: {
          flowId: 'flow-1',
          upstreamSteps: [
            { id: 'fetch_user', name: 'fetch_user' },
            { id: 'trigger', name: 'trigger', isTrigger: true },
          ],
        },
      },
    );
    expect(container.querySelector('details')!.open).toBe(false);
    // Code pane first in the DOM; the existing row has the same chip now.
    fireEvent.click(screen.getAllByRole('button', { name: 'Insert data' })[0]!);
    fireEvent.click(await screen.findByRole('button', { name: /^body\.email/ }));
    // The row is created (asserted by the sibling test); this test is that
    // creating it does not expand the section and steal the editor caret.
    expect(container.querySelector('details')!.open).toBe(false);
  });

  it('does not wrap another node’s key/value param in a disclosure', () => {
    const { container } = panel(
      [{ name: 'headers', label: 'Headers', type: 'collection' }],
      { headers: { Accept: 'application/json' } },
      [],
      { name: 'tamtree.http_request' },
    );
    expect(container.querySelector('details')).toBeNull();
    expect(screen.getByText('Headers')).toBeInTheDocument();
  });

  it('still renders the Inputs disclosure empty, shut, with a zero count', () => {
    const { container } = panel([FIELDS.code, inputDataField], {}, [], { name: 'tamtree.code' });
    const details = container.querySelector('details');
    expect(details).not.toBeNull();
    expect(details!.open).toBe(false);
    expect(screen.getByText('Inputs')).toBeInTheDocument();
    expect(details!.querySelector('summary')!.textContent).toMatch(/0\s+inputs/);
    expect(
      screen.queryByText(
        'Nothing is wired into this step yet, so it receives no data. Connect a step before it.',
      ),
    ).not.toBeInTheDocument();
  });

  it('labels existing input_data rows Inputs, not This step', () => {
    const { container } = panel(
      [FIELDS.code, inputDataField],
      { input_data: [{ key: 'number1', value: '1' }] },
      [],
      { name: 'tamtree.code' },
    );
    expect(screen.getByText('Inputs')).toBeInTheDocument();
    expect(screen.queryByText('This step')).not.toBeInTheDocument();
    // The description says *when* the fetching happens, not which two
    // notations are involved — naming both at once is the confusion itself.
    // Shut, the summary line is the accessors; open, it is this sentence.
    const details = container.querySelector('details')!;
    details.open = true;
    fireEvent(details, new Event('toggle'));
    expect(screen.getByText(/before your code runs/i)).toBeInTheDocument();
    // The Rows | JSON switch rides in the same header row once open.
    expect(screen.getByRole('group', { name: /view$/ })).toBeInTheDocument();
  });

  it('draws an Inputs row as the wire it is — the name inside inputs["…"]', () => {
    panel([FIELDS.code, inputDataField], { input_data: [{ key: 'number1', value: '1' }] }, [], {
      name: 'tamtree.code',
    });
    // Said once, as the name column's header, and per row on hover.
    expect(screen.getByText('inputs["…"]')).toBeInTheDocument();
    expect(screen.getByLabelText('Input name 1')).toHaveValue('number1');
    expect(screen.getByLabelText('Input name 1')).toHaveAttribute('title', 'inputs["number1"]');
    expect(screen.getByRole('button', { name: 'Copy inputs["number1"]' })).toBeInTheDocument();
  });

  it('leaves a non-Code key/value param unframed — the accessor is Code-only', () => {
    panel(
      [{ name: 'headers', label: 'Headers', type: 'collection' }],
      { headers: { Accept: 'application/json' } },
      [],
      { name: 'tamtree.http_request' },
    );
    expect(screen.queryByText('inputs["…"]')).not.toBeInTheDocument();
  });

  it('says what is behind a shut card without opening it', () => {
    panel(
      [inputDataField, { name: 'packages', label: 'Packages', type: 'collection' }],
      { input_data: [{ key: 'a', value: '1' }, { key: 'b', value: '2' }], packages: [] },
      [],
      { name: 'tamtree.code' },
    );
    // The trade is only honest if the header carries something: otherwise the
    // panel is not shorter, it is the same panel with the information moved
    // behind a click — the charge the tab bar was removed for. A later pass
    // gave Packages a real value summary in place of the bare count this
    // pinned before — "Standard library only" says more than "0" ever did,
    // and it is the exact wording the design spec's own mock uses for "no
    // packages declared".
    // "Packages" is both the card title and the field label inside it, so the
    // header is picked by the element that is actually a card header.
    const header = (title: string) =>
      screen.getAllByText(title).map((node) => node.closest('summary')).find(Boolean)!;
    expect(header('Packages')).toHaveTextContent('Standard library only');
  });

  it('raises an attention dot on a shut card owed a required field', () => {
    panel([{ name: 'packages', label: 'Packages', type: 'collection', required: true }], {}, [], {
      name: 'tamtree.code',
    });
    // Never colour alone: the dot carries a title and a screen-reader label,
    // because "there is a small orange circle here" is not actionable.
    expect(screen.getByTitle('Something required is still empty in here')).toBeInTheDocument();
  });

  const shapeField = {
    name: 'output_schema',
    label: 'Returned items — expected shape',
    type: 'json' as const,
  };

  it('gives the expected shape its own card, out of the Code card', () => {
    panel([FIELDS.code, shapeField], {}, [], { name: 'tamtree.code' });
    // Re-homed again, out of the Code card's own disclosure and into
    // its own row — design spec the four-card layout (Output shape ·
    // Packages · Limits & access · Errors & retries).
    const card = screen.getByText('Output shape').closest('details')!;
    expect(card).not.toHaveAttribute('open');
    expect(within(card).getByText(shapeField.label)).toBeInTheDocument();
    // Not inside the Code card any more — two separate cards.
    const codeCard = screen.getByRole('button', { name: /run code/i }).closest('section')!;
    expect(codeCard).not.toBe(card);
    expect(within(codeCard).queryByText(shapeField.label)).not.toBeInTheDocument();
  });

  it('still writes through the ordinary param onChange', () => {
    const { onChange } = panel([FIELDS.code, shapeField], {}, [], { name: 'tamtree.code' });
    fireEvent.click(screen.getByText('Output shape'));
    // "Use this shape" in CodeRunSection writes the same param the same way —
    //  stands and nothing about the adopt path moved.
    expect(onChange).not.toHaveBeenCalledWith('output_schema', expect.anything());
    // The builder itself, not a JSON textarea — the same control the param had
    // before it moved. `Fields` appears twice inside it (the label and the view
    // tab), so the group is the unambiguous handle.
    expect(screen.getByRole('group', { name: 'Schema view' })).toBeInTheDocument();
  });

  it('leaves a node that is not the Code node alone', () => {
    panel([shapeField], {}, [], { name: 'tamtree.demo' });
    // Opt-in by node type, like every other re-homing in this panel: a plugin
    // node with an `output_schema` renders exactly what it rendered before —
    // no "Output shape" card, because `CARD_INVENTORY` has no entry for
    // `tamtree.demo`.
    expect(screen.queryByText('Output shape')).not.toBeInTheDocument();
    expect(screen.getByText('Returned items — expected shape')).toBeInTheDocument();
  });

  it('summarizes the shape card by its field count, per the mock', () => {
    panel([FIELDS.code, shapeField], {}, [], { name: 'tamtree.code' });
    // Empty: "Not defined yet", the spec's own wording.
    expect(screen.getByText('Not defined yet')).toBeInTheDocument();
  });

  it('counts declared fields once a shape exists', () => {
    panel(
      [FIELDS.code, shapeField],
      { output_schema: { type: 'object', properties: { email: { type: 'string' } } } },
      [],
      { name: 'tamtree.code' },
    );
    expect(screen.getByText('1 field')).toBeInTheDocument();
  });

  it('flags duplicate Input Data names', () => {
    panel(
      [inputDataField],
      {
        input_data: [
          { key: 'x', value: '1' },
          { key: 'x', value: '2' },
        ],
      },
      [],
      { name: 'tamtree.code' },
    );
    expect(screen.getAllByText(/share a name/i).length).toBeGreaterThan(0);
  });

  it('ƒx toggle flips a string field between pill view and a raw textarea', () => {
    const { onChange } = panel([FIELDS.string], { name: '{{ $json["x"] }}' });
    // The glyph is the visual; the accessible name says what it does.
    // A switch rather than a pressed button — this is a two-state view mode
    // that stays on until it is turned off.
    const toggle = screen.getByRole('switch', { name: 'Edit as expression' });
    expect(toggle).toHaveAttribute('aria-checked', 'false');
    // pill view first: the expression renders as a ƒx chip, not a textarea
    expect(screen.getByRole('textbox', { name: 'Name' }).tagName).not.toBe('TEXTAREA');

    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-checked', 'true');
    const raw = screen.getByRole('textbox', { name: 'Name' }) as HTMLTextAreaElement;
    expect(raw.tagName).toBe('TEXTAREA');
    expect(raw.value).toBe('{{ $json["x"] }}');

    fireEvent.click(toggle); // back to pills
    expect(toggle).toHaveAttribute('aria-checked', 'false');
    expect(screen.getByRole('textbox', { name: 'Name' }).tagName).not.toBe('TEXTAREA');
    // the toggle itself never edits the value
    expect(onChange).not.toHaveBeenCalled();
  });

  it('renders a dynamic (load_options) select with a loading placeholder', () => {
    panel([FIELDS.load_options]);
    expect(screen.getByText(/loading choices/i)).toBeInTheDocument();
  });
});

describe('unified model picker', () => {
  const aiParams: ParamField[] = [
    { name: 'model_profile', label: 'Model', type: 'string' },
    {
      name: 'model_tier',
      label: 'Model tier',
      type: 'options',
      options: [
        { value: '', label: 'Default' },
        { value: 'fast', label: 'Fast' },
      ],
      default: '',
    },
    { name: 'prompt', label: 'Prompt', type: 'string', required: true },
  ];

  it('renders ONE picker for the model_profile+model_tier pair and no tier row', async () => {
    panel(aiParams);
    expect(await screen.findByRole('combobox', { name: 'Model' })).toBeInTheDocument();
    expect(screen.queryByText('Model tier')).not.toBeInTheDocument();
    // The other params render normally around it.
    expect(screen.getByText('Prompt')).toBeInTheDocument();
  });

  it('renders the picker without tiers when only model_profile exists (Embed)', async () => {
    panel([
      { name: 'model_profile', label: 'Model', type: 'string' },
      { name: 'text', label: 'Text', type: 'string', required: true },
    ]);
    expect(await screen.findByRole('combobox', { name: 'Model' })).toBeInTheDocument();
    expect(screen.queryByText('Collections')).not.toBeInTheDocument();
  });

  it('leaves a lone model_tier param in the compact settings card', () => {
    panel([aiParams[1]]);
    expect(screen.queryByText('MODEL TIER')).not.toBeInTheDocument();
    expect(screen.getByText('Model tier')).toBeInTheDocument();
    expect(screen.getByText("Override the agent's tier for this step only.")).toBeInTheDocument();
  });
});

describe('display_options gating', () => {
  const gated: ParamField[] = [
    {
      name: 'resource',
      label: 'Resource',
      type: 'options',
      options: [
        { value: 'message', label: 'Message' },
        { value: 'channel', label: 'Channel' },
      ],
    },
    {
      name: 'text',
      label: 'Message text',
      type: 'string',
      display_options: { show: { resource: ['message'] } },
    },
  ];

  it('hides a field whose controller value is not in the show list', () => {
    panel(gated, { resource: 'channel' });
    expect(screen.queryByText('Message text')).not.toBeInTheDocument();
  });

  it('shows the field once the controller value matches', () => {
    panel(gated, { resource: 'message' });
    // A gated field is Advanced by construction (`param-groups`), and put
    // Advanced behind a tab rather than a closed disclosure.
    openTab('Advanced');
    expect(screen.getByText('Message text')).toBeInTheDocument();
  });

  describe('the crew lead\'s members', () => {
    const lead: ParamField[] = [
      { name: 'agent_id', label: 'Agent', type: 'string' },
      { name: 'members', label: 'Members', type: 'json', default: [] },
    ];

    it('leaves out the members JSON on a crew canvas, where they are tiles', () => {
      panel(lead, {}, [], { name: 'tamtree.agent', props: { membersOnCanvas: true } });
      expect(screen.getByText('Lead agent')).toBeInTheDocument();
      // The list that names the tiles, not the JSON field behind them.
      expect(screen.getByTestId('crew-lead-members')).toBeInTheDocument();
      expect(screen.getAllByText('Members')).toHaveLength(1);
    });

    it('puts Members and Answer above the lead agent, the cards people come to change', () => {
      panel(
        [...lead, { name: 'output_schema', label: 'Answer shape', type: 'json' }],
        {},
        [],
        { name: 'tamtree.agent', props: { membersOnCanvas: true } },
      );
      const order = [
        screen.getByTestId('crew-lead-members'),
        screen.getByText('Answer'),
        screen.getByText('Lead agent'),
      ];
      for (let index = 1; index < order.length; index += 1) {
        expect(
          order[index - 1].compareDocumentPosition(order[index]) & Node.DOCUMENT_POSITION_FOLLOWING,
        ).toBeTruthy();
      }
    });

    it('keeps it on a pipeline Agent step, which has no tiles', () => {
      panel(lead, {}, [], { name: 'tamtree.agent' });
      expect(screen.getByText('Members')).toBeInTheDocument();
      expect(screen.queryByTestId('crew-lead-members')).not.toBeInTheDocument();
    });

    it('names each member and opens its tile', () => {
      const onSelectStep = vi.fn();
      panel(
        lead,
        { members: [{ name: 'Researcher', tools: [] }, { name: 'Writer' }] },
        [],
        { name: 'tamtree.agent', props: { membersOnCanvas: true, onSelectStep } },
      );
      const list = screen.getByTestId('crew-lead-members');
      expect(within(list).getByText('Researcher')).toBeInTheDocument();
      fireEvent.click(within(list).getAllByRole('button', { name: 'Open' })[1]!);
      expect(onSelectStep).toHaveBeenCalledWith('member:demo_1:1');
    });

    /* What a member works with, not "No tools of its own" for one whose
       tools all come from its base agent. */
    it('says what each member works with', () => {
      panel(
        lead,
        { members: [{ name: 'Writer', tool_ids: ['t-1', 't-2'], skills: ['sv-1'] }] },
        [],
        { name: 'tamtree.agent', props: { membersOnCanvas: true } },
      );
      const list = screen.getByTestId('crew-lead-members');
      expect(within(list).getByText('2 tools · 1 skill')).toBeInTheDocument();
    });

    it('adds a member through the canvas catalogue', () => {
      const onAddMember = vi.fn();
      panel(lead, {}, [], { name: 'tamtree.agent', props: { membersOnCanvas: true, onAddMember } });
      fireEvent.click(screen.getByRole('button', { name: /Add member/ }));
      expect(onAddMember).toHaveBeenCalled();
    });
  });

  describe('the crew lead panel', () => {
    const lead: ParamField[] = [
      { name: 'agent_id', label: 'Agent', type: 'agent_reference' },
      { name: 'max_iterations', label: 'Max turns per run', type: 'number', default: 40 },
      {
        name: 'on_max_iterations',
        label: 'When the limit is reached',
        type: 'options',
        default: 'fail',
        options: [
          { value: 'fail', label: 'Fail the run' },
          { value: 'return_last', label: 'Return the last answer' },
        ],
      },
      { name: 'max_cost_usd', label: 'Cost limit per run (USD)', type: 'number' },
      { name: 'output_schema', label: 'Answer shape', type: 'json' },
      { name: 'segment_max_turns', label: 'Segment max turns', type: 'number', default: 10 },
      { name: 'human_input_timeout_s', label: 'Wait up to', type: 'number', default: 86400 },
      {
        name: 'timeout_default',
        label: 'Then tell the agent',
        type: 'string',
        literal_only: true,
        default: 'No human reply arrived in time; continue with your best judgment.',
      },
    ];
    const open = (values: Record<string, unknown> = {}, props = {}) =>
      panel(lead, values, [], {
        name: 'tamtree.agent',
        props: { membersOnCanvas: true, onSettingsChange: vi.fn(), ...props },
      });

    it('groups the fields into the lead\'s cards and hides the engine knob', () => {
      open();
      for (const title of ['Answer', 'Limits', 'When waiting for a person']) {
        expect(screen.getByText(title)).toBeInTheDocument();
      }
      expect(screen.queryByText('Segment max turns')).not.toBeInTheDocument();
      // Each policy sits in the card of the limit it answers.
      const limits = screen.getByText('Limits').closest('section') ?? document.body;
      expect(within(limits as HTMLElement).getByText('When the limit is reached')).toBeInTheDocument();
    });

    it('answers in text until structured fields are asked for', () => {
      const { onChange } = open();
      expect(screen.getByText(/replies in a paragraph/)).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'Structured fields' }));
      expect(screen.getByRole('button', { name: 'Paste an example answer' })).toBeInTheDocument();
      // The trigger's wording never reaches a crew's answer.
      expect(screen.queryByText(/this trigger sends/)).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'Text' }));
      expect(onChange).not.toHaveBeenCalled();
    });

    it('opens on structured fields when the answer already has some, and Text clears them', () => {
      const schema = { type: 'object', properties: { summary: { type: 'string' } } };
      const { onChange } = open({ output_schema: schema });
      expect(screen.getByRole('button', { name: 'Structured fields' })).toHaveAttribute(
        'aria-pressed',
        'true',
      );
      fireEvent.click(screen.getByRole('button', { name: 'Text' }));
      expect(onChange).toHaveBeenCalledWith('output_schema', null);
    });

    it('reads the wait in hours and stores seconds', () => {
      const { onChange } = open();
      const wait = screen.getByRole('spinbutton', { name: 'Wait up to' });
      expect(wait).toHaveValue(1);
      expect(screen.getByRole('combobox', { name: 'Wait up to unit' })).toHaveTextContent('days');
      fireEvent.change(wait, { target: { value: '2' } });
      expect(onChange).toHaveBeenCalledWith('human_input_timeout_s', 172800);
    });

    it('takes the cost limit as dollars, empty for no limit', () => {
      const { onChange } = open({ max_cost_usd: 5 });
      const cost = screen.getByRole('spinbutton', { name: 'Cost limit per run (USD)' });
      expect(cost).toHaveValue(5);
      fireEvent.change(cost, { target: { value: '' } });
      expect(onChange).toHaveBeenCalledWith('max_cost_usd', null);
    });

    it('offers the timeout message as plain text, with no ƒx toggle', () => {
      open();
      expect(
        screen.getByDisplayValue(/No human reply arrived in time/),
      ).toBeInTheDocument();
      expect(screen.queryByRole('switch', { name: /expression/i })).not.toBeInTheDocument();
    });

    it('marks a turn limit below 1 on its row, as the engine would refuse it', () => {
      open({ max_iterations: -3 });
      const turns = screen.getByRole('spinbutton', { name: 'Max turns per run' });
      expect(turns).toHaveAttribute('aria-invalid', 'true');
      expect(turns).toHaveAttribute('min', '1');
      expect(turns).toHaveAccessibleDescription(/at least 1/);
    });

    it('marks a cost limit of $0 and leaves a valid one alone', () => {
      open({ max_cost_usd: 0, max_iterations: 40 });
      expect(screen.getByRole('spinbutton', { name: 'Cost limit per run (USD)' })).toHaveAttribute(
        'aria-invalid',
        'true',
      );
      expect(screen.getByText(/amount above \$0/)).toBeInTheDocument();
      expect(screen.getByRole('spinbutton', { name: 'Max turns per run' })).not.toHaveAttribute(
        'aria-invalid',
      );
    });

    it('frames the answer fields with their actions below, not a second header', () => {
      const schema = { type: 'object', properties: { summary: { type: 'string' } } };
      open({ output_schema: schema });
      expect(screen.queryByRole('group', { name: 'Schema view' })).not.toBeInTheDocument();
      expect(screen.getByRole('button', { name: '+ Add field' })).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'Edit as JSON' }));
      expect(screen.getByRole('button', { name: 'Edit as fields' })).toBeInTheDocument();
    });

    describe("the lead's agent cards", () => {
      const AGENT = {
        id: 'ag-1',
        name: 'Research Lead',
        version: 2,
        instructions: 'You lead research.',
        model_profile_name: 'prod sonnet',
        model_tier: null,
        persona_name: null,
        tool_ids: ['t-1'],
        skill_version_ids: [],
        builtin_tools: [],
        tools: [
          {
            id: 't-1',
            name: 'Order lookup',
            description: 'Look up an order.',
            kind: 'native',
            review_status: 'approved',
            side_effecting: false,
          },
        ],
        skills: [],
      };
      const withAgent = (values: Record<string, unknown> = {}) =>
        panel([...lead, { name: 'overrides', label: 'Changes', type: 'json' }], values, [], {
          name: 'tamtree.agent',
          agents: { 'ag-1': AGENT },
          props: { membersOnCanvas: true, onSettingsChange: vi.fn() },
        });

      it('waits for an agent to be picked', () => {
        open();
        expect(screen.queryByText('Instructions')).not.toBeInTheDocument();
      });

      it("shows what the agent brings, and never the raw overrides JSON", async () => {
        withAgent({ agent_id: 'ag-1' });
        expect(await screen.findByLabelText("Research Lead's brief")).toHaveTextContent(
          'You lead research.',
        );
        expect(await screen.findByText('1 from Research Lead')).toBeInTheDocument();
        expect(screen.queryByText('Changes')).not.toBeInTheDocument();
      });

      it('writes a change to `overrides`, never to the agent', async () => {
        const { onChange } = withAgent({ agent_id: 'ag-1' });
        await screen.findByLabelText("Research Lead's brief");
        // Use base first: nothing to edit until the whole agent is on Override.
        expect(screen.queryByRole('group', { name: /^Instructions:/ })).not.toBeInTheDocument();
        fireEvent.click(
          within(screen.getByRole('group', { name: /^How this crew uses/ })).getByRole('button', {
            name: 'Override',
          }),
        );
        fireEvent.click(
          within(screen.getByRole('group', { name: /^Instructions:/ })).getByRole('button', {
            name: 'Override',
          }),
        );
        expect(onChange).toHaveBeenCalledWith('overrides', {
          instructions: 'You lead research.',
          override_base_versions: { instructions: 2 },
        });
      });

      it('adds to the changes already made, one patch at a time', async () => {
        const { onChange } = withAgent({ agent_id: 'ag-1', overrides: { instructions: 'Mine.' } });
        await screen.findByText('1 from Research Lead');
        fireEvent.click(
          within(screen.getByRole('group', { name: /^Tools:/ })).getByRole('button', {
            name: 'Override',
          }),
        );
        expect(onChange).toHaveBeenCalledWith('overrides', {
          instructions: 'Mine.',
          tool_ids: ['t-1'],
          override_base_versions: { tools: 2 },
        });
      });
    });

    it('sends failures to Flow settings instead of per-step retries', () => {
      const onEditVariables = vi.fn();
      open({}, { onEditVariables });
      expect(screen.getByText('If the crew fails')).toBeInTheDocument();
      expect(screen.queryByText('Error handling & retries')).not.toBeInTheDocument();
      const summary = screen.getByText('If the crew fails').closest('summary');
      if (summary) fireEvent.click(summary);
      fireEvent.click(screen.getByRole('button', { name: 'Flow settings' }));
      expect(onEditVariables).toHaveBeenCalled();
    });
  });

  it('isFieldVisible: missing controller value never satisfies the clause', () => {
    const field: ParamField = {
      name: 'text',
      label: 'Text',
      type: 'string',
      display_options: { show: { resource: ['message'] } },
    };
    expect(isFieldVisible(field, {})).toBe(false);
    expect(isFieldVisible(field, { resource: 'message' })).toBe(true);
    expect(isFieldVisible(field, { resource: 'channel' })).toBe(false);
  });

  it('isFieldVisible: no display_options means always visible', () => {
    expect(isFieldVisible({ name: 'x', label: 'X', type: 'string' }, {})).toBe(true);
  });

  it('falls back to the controller default for params saved before it existed', () => {
    // A Wait step stored as {seconds: 3600} predates Wait's `mode` param.
    // Without the default fallback its Seconds field vanishes from the panel.
    const wait: ParamField[] = [
      {
        name: 'mode',
        label: 'Wait',
        type: 'options',
        default: 'duration',
        options: [
          { value: 'duration', label: 'For a duration' },
          { value: 'until', label: 'Until a moment' },
        ],
      },
      {
        name: 'seconds',
        label: 'Seconds',
        type: 'number',
        display_options: { show: { mode: ['duration'] } },
      },
      {
        name: 'until',
        label: 'Until',
        type: 'string',
        display_options: { show: { mode: ['until'] } },
      },
    ];
    panel(wait, { seconds: 3600 });
    openTab('Advanced'); // both gated fields bucket Advanced
    expect(screen.getByText('Seconds')).toBeInTheDocument();
    expect(screen.queryByText('Until')).not.toBeInTheDocument();
    // A controller with neither a stored value nor a default still gates.
    expect(isFieldVisible(wait[1], {}, [{ name: 'mode', label: 'Wait', type: 'options' }])).toBe(
      false,
    );
  });
});

describe('json param commit', () => {
  it('parses valid JSON into a real value', () => {
    expect(parseJsonParam('{"greeting": "hello"}')).toEqual({ greeting: 'hello' });
    expect(parseJsonParam('[1, 2]')).toEqual([1, 2]);
  });

  it('keeps invalid JSON and expressions as the raw string', () => {
    expect(parseJsonParam('{"mid-edit":')).toBe('{"mid-edit":');
    expect(parseJsonParam('{{ $json["total"] }}')).toBe('{{ $json["total"] }}');
  });

  // Blur-only commit dropped edits on any save path that doesn't
  // blur the textarea first (⌘S, a programmatic submit). Valid JSON now
  // commits as it's typed; blur remains the fallback for a string mid-edit.
  it('commits valid JSON as it is typed, not only on blur', () => {
    const { onChange } = panel([FIELDS.json]);
    const textarea = screen.getByRole('textbox');
    fireEvent.change(textarea, { target: { value: '{"a": 1}' } });
    expect(onChange).toHaveBeenCalledWith('body', { a: 1 });
  });

  it('commits the raw string on blur when the text never became valid JSON', () => {
    const { onChange } = panel([FIELDS.json]);
    const textarea = screen.getByRole('textbox');
    fireEvent.change(textarea, { target: { value: '{"mid-edit":' } });
    expect(onChange).not.toHaveBeenCalled();
    fireEvent.blur(textarea);
    expect(onChange).toHaveBeenCalledWith('body', '{"mid-edit":');
  });
});

describe('history commit boundary', () => {
  function panelWithHistory(params: ParamField[], values: Record<string, unknown> = {}) {
    const manifest: NodeManifest = {
      name: 'tamtree.demo',
      display_name: 'Demo Step',
      description: '',
      category: 'Core',
      kind: 'action',
      inputs: [],
      outputs: [],
      params,
    };
    const instance: NodeInstance = {
      id: 'demo_1',
      type: 'tamtree.demo',
      type_version: 1,
      params: values,
      position: [0, 0],
      settings: DEFAULT_NODE_SETTINGS,
      credentials: {},
    };
    const onChange = vi.fn();
    const onInput = vi.fn();
    const onCommit = vi.fn();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <ParamPanel
            instance={instance}
            manifest={manifest}
            upstreamNames={[]}
            onChange={onChange}
            onInput={onInput}
            onCommit={onCommit}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    return { onChange, onInput, onCommit };
  }

  it('code fields report edits live via onInput and commit one history entry on blur', () => {
    const { onChange, onInput, onCommit } = panelWithHistory([FIELDS.code], { code: 'x = 1' });
    const editor = screen.getByTestId('code-editor');

    // An external doc change flows through the editor's update listener the same
    // way a keystroke does: a live draft update, never a per-edit commit.
    // (Editing is exercised at the unit level in CodeEditor.test.tsx.)
    expect(onChange).not.toHaveBeenCalled();
    expect(onCommit).not.toHaveBeenCalled();
    expect(onInput).not.toHaveBeenCalled();

    // Blur (focusout) bubbles to the FieldRow boundary → exactly one commit.
    fireEvent.blur(editor);
    expect(onCommit).toHaveBeenCalledTimes(1);
  });

  it('number fields also defer their history commit to blur', () => {
    const { onChange, onInput, onCommit } = panelWithHistory([FIELDS.number]);
    const input = screen.getByRole('spinbutton');
    fireEvent.change(input, { target: { value: '5' } });
    expect(onInput).toHaveBeenCalledWith('count', 5);
    expect(onChange).not.toHaveBeenCalled();
    fireEvent.blur(input);
    expect(onCommit).toHaveBeenCalledTimes(1);
  });

  it('discrete fields (boolean) commit on change, not through onInput', () => {
    const { onChange, onInput } = panelWithHistory([FIELDS.boolean]);
    fireEvent.click(screen.getByRole('switch', { name: 'Enabled' }));
    // A switch toggle is its own entry: routed through the committing onChange.
    expect(onChange).toHaveBeenCalledWith('on', false);
    expect(onInput).not.toHaveBeenCalled();
  });
});

describe('manifest credential slots', () => {
  const slack: Credential = {
    id: '01980000-0000-7000-8000-00000000c001',
    name: 'Team Slack',
    type: 'slack_api',
    has_secret: true,
    created_at: '2026-07-07T10:00:00',
    updated_at: '2026-07-07T10:00:00',
  };
  const stripe: Credential = {
    id: '01980000-0000-7000-8000-00000000c002',
    name: 'Stripe key',
    type: 'api_key',
    has_secret: true,
    created_at: '2026-07-07T10:00:00',
    updated_at: '2026-07-07T10:00:00',
  };
  const registry: CredentialTypeSpec[] = [
    {
      type: 'slack_api',
      display_name: 'Slack API',
      description: 'Bot token for your Slack workspace',
      auth_kind: 'api_key',
      fields: [],
    },
  ];

  it('renders a labelled dropdown for a declared credential slot', async () => {
    panel([], {}, [], {
      slots: [{ type: 'slack_api', required: true }],
      credentials: [slack, stripe],
      credentialTypes: registry,
    });
    // Label comes from the credential type registry, in plain language.
    expect(await screen.findByRole('combobox', { name: 'Slack API' })).toBeInTheDocument();
  });

  it('falls back to the raw slot type when the registry has no entry', () => {
    panel([], {}, [], { slots: [{ type: 'custom_api' }] });
    expect(screen.getByRole('combobox', { name: 'custom_api' })).toBeInTheDocument();
  });

  it('links to /credentials to create a new credential', () => {
    panel([], {}, [], { slots: [{ type: 'slack_api' }], credentialTypes: registry });
    const link = screen.getByRole('link', { name: 'Create new…' });
    expect(link).toHaveAttribute('href', '/credentials');
  });

  it('hints when no saved credentials match the slot type', async () => {
    panel([], {}, [], {
      slots: [{ type: 'slack_api' }],
      credentials: [stripe], // wrong type — filtered out of the dropdown
      credentialTypes: registry,
    });
    expect(await screen.findByText(/Nothing saved for this yet/)).toBeInTheDocument();
  });

  it('renders slots alongside params', () => {
    // Dropped the `<hr>`: the body is a scroll of bordered cards, and a rule
    // between two things that already have edges is a third edge.
    panel([FIELDS.string], {}, [], { slots: [{ type: 'slack_api' }] });
    expect(screen.getByText('Name')).toBeInTheDocument();
  });

  it("hides a Webhook trigger's signing secret until Verify sender checks one", () => {
    const webhook = { name: 'tamtree.webhook_trigger', kind: 'trigger' as const };
    const slots = [{ type: 'webhook_secret' }];
    const unverified = panel([], { verify: 'none' }, [], { ...webhook, slots });
    expect(screen.queryByRole('combobox', { name: 'webhook_secret' })).toBeNull();
    unverified.unmount();

    const signed = panel([], { verify: 'hmac_sha256' }, [], { ...webhook, slots });
    expect(screen.getByRole('combobox', { name: 'webhook_secret' })).toBeInTheDocument();
    signed.unmount();

    // A secret already bound stays listed, so turning the check off can't
    // strand it out of sight.
    panel([], { verify: 'none' }, [], { ...webhook, slots, bound: { webhook_secret: 'c1' } });
    expect(screen.getByRole('combobox', { name: 'webhook_secret' })).toBeInTheDocument();
  });

  it('matches the snapshot for a credential slot row', () => {
    const { container } = panel([], {}, [], { slots: [{ type: 'slack_api', required: true }] });
    expect(container).toMatchSnapshot();
  });
});

describe('trigger activity', () => {
  const health = (overrides: Partial<TriggerHealth> = {}): TriggerHealth => ({
    trigger_id: 't1',
    kind: 'polling',
    node_id: 'demo_1',
    enabled: true,
    last_fire_at: new Date().toISOString(),
    last_status: 'ok',
    last_error: null,
    fired_count: 4,
    filtered_count: 0,
    next_fire_at: null,
    last_sample: null,
    ...overrides,
  });

  it('is absent for a node with no registered trigger', () => {
    panel([FIELDS.string]);
    expect(screen.queryByText('Trigger activity')).toBeNull();
  });

  it('reports the trigger status and how many runs it started', () => {
    panel([FIELDS.string], {}, [], { health: health() });
    openTab('Test');
    expect(screen.getByText('Trigger activity')).toBeTruthy();
    expect(screen.getByText('Working')).toBeTruthy();
    expect(screen.getByText('Runs started')).toBeTruthy();
    expect(screen.getByText('4')).toBeTruthy();
  });

  it('shows the sanitized error message on a broken trigger', () => {
    panel([FIELDS.string], {}, [], {
      health: health({ last_status: 'error', last_error: 'the endpoint could not be reached' }),
    });
    openTab('Test');
    expect(screen.getByText('Not working')).toBeTruthy();
    expect(screen.getByText(/the endpoint could not be reached/)).toBeTruthy();
  });

  it('omits the filtered-out count when nothing has been filtered', () => {
    panel([FIELDS.string], {}, [], { health: health() });
    openTab('Test');
    expect(screen.getByText('Trigger activity')).toBeTruthy();
    expect(screen.queryByText('Filtered out')).toBeNull();
  });

  it('counts filtered-out events once there are some', () => {
    panel([FIELDS.string], {}, [], { health: health({ filtered_count: 7 }) });
    openTab('Test');
    expect(screen.getByText('Filtered out')).toBeTruthy();
    expect(screen.getByText('7')).toBeTruthy();
  });
});

describe('knowledge search inspector', () => {
  // The real manifest's shape, trimmed to the fields this task is about: the
  // KB picker that the frontend registry now feeds, and the alpha slider the
  // manifest already hides outside hybrid mode.
  const KB_FIELD: ParamField = {
    name: 'kb_id',
    label: 'Knowledge base',
    type: 'options',
    required: true,
    load_options_method: 'listKnowledgeBases',
  };
  const ALPHA_FIELD: ParamField = {
    name: 'alpha',
    label: 'Keywords ↔ Meaning',
    type: 'number',
    default: null,
    display_options: { show: { mode: ['hybrid'] } },
    description: '0 leans on keywords, 1 on meaning.',
  };
  const MODE_FIELD: ParamField = {
    name: 'mode',
    label: 'Search mode',
    type: 'options',
    default: 'kb_default',
    options: [
      { value: 'kb_default', label: "Use the knowledge base's setting" },
      { value: 'hybrid', label: 'Hybrid (meaning + keywords)' },
    ],
  };
  const RAG = { name: 'tamtree.knowledge_search' as const };

  it('fills the knowledge-base picker from the load-options registry', async () => {
    panel([KB_FIELD], {}, [], {
      ...RAG,
      knowledgeBases: [{ id: 'kb-1', name: 'Support docs' }],
    });
    // The placeholder is the observable proof the loader resolved: Radix keeps
    // the items themselves in a portal that only exists once the select opens.
    expect(await screen.findByText('Choose knowledge base')).toBeInTheDocument();
  });

  it('offers a retry when the knowledge-base lookup fails', async () => {
    panel([KB_FIELD], {}, [], { ...RAG, knowledgeBases: 'error' });
    // Distinct from an empty result on purpose — "no knowledge bases yet" and
    // "the request failed" call for different reactions.
    expect(await screen.findByRole('alert')).toHaveTextContent(
      /couldn’t load knowledge base choices/i,
    );
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
  });

  it('leaves an unregistered method on its original loading placeholder', () => {
    // Reverted a change that stopped this reading "Loading choices…", and
    // registering a *different* method must not undo that revert.
    panel([{ ...KB_FIELD, load_options_method: 'listSomethingElse' }], {}, [], RAG);
    expect(screen.getByText(/loading choices/i)).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('renders alpha as the Keywords ↔ Meaning slider in hybrid mode', () => {
    panel([MODE_FIELD, ALPHA_FIELD], { mode: 'hybrid' }, [], RAG);
    openTab('Advanced'); // gated on `mode`, so it buckets Advanced
    expect(screen.getByLabelText('Keywords to Meaning')).toBeInTheDocument();
    // Unset means "use the KB's own balance", which is a different statement
    // from 50% and has to read as one.
    expect(screen.getByText('Knowledge base default')).toBeInTheDocument();
  });

  it('hides alpha outside hybrid mode, from the manifest alone', () => {
    panel([MODE_FIELD, ALPHA_FIELD], { mode: 'kb_default' }, [], RAG);
    expect(screen.queryByRole('slider')).toBeNull();
  });

  it('reports a moved slider as a live edit and commits once on release', () => {
    const { onChange } = panel([MODE_FIELD, ALPHA_FIELD], { mode: 'hybrid' }, [], RAG);
    openTab('Advanced');
    // The label sits on Radix's root; the thumb is what takes the keystroke.
    fireEvent.keyDown(screen.getByRole('slider'), { key: 'ArrowRight' });
    expect(onChange).toHaveBeenCalledTimes(1);
    const [name, value] = onChange.mock.calls[0] as [string, number];
    expect(name).toBe('alpha');
    expect(value).toBeGreaterThan(0.5);
  });

  it('offers a way back to the knowledge base default once alpha is set', () => {
    const { onChange } = panel([MODE_FIELD, ALPHA_FIELD], { mode: 'hybrid', alpha: 0.8 }, [], RAG);
    openTab('Advanced');
    expect(screen.getByText('80% meaning')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /knowledge base’s balance/i }));
    expect(onChange).toHaveBeenCalledWith('alpha', null);
  });

  it('leaves alpha as a plain number box on any other node', () => {
    panel([MODE_FIELD, ALPHA_FIELD], { mode: 'hybrid' }, [], { name: 'tamtree.demo' });
    expect(screen.queryByRole('slider')).toBeNull();
  });

  // -- The filter builder ------------------------------------------------

  const FILTERS_FIELD: ParamField = {
    name: 'filters',
    label: 'Metadata filters',
    type: 'json',
    default: null,
  };

  it('renders filters as the builder rather than as a JSON box', () => {
    panel([FILTERS_FIELD], { filters: { country: 'LK' } }, [], RAG);
    expect(screen.getByLabelText('Field')).toHaveTextContent('country');
    expect((screen.getByLabelText('Value') as HTMLInputElement).value).toBe('LK');
  });

  it('keeps the JSON editor reachable for an expression', () => {
    // A filter is often the one thing that should come from upstream data, and
    // a key/value builder cannot express an expression producing the object.
    const { onChange } = panel([FILTERS_FIELD], { filters: {} }, [], RAG);
    fireEvent.click(screen.getByRole('button', { name: 'Use an expression' }));
    expect(onChange).toHaveBeenCalledWith('filters', '');
  });

  it('edits an expression as text and offers the way back', () => {
    const { onChange } = panel(
      [FILTERS_FIELD],
      { filters: '{{ steps.lookup.filters }}' },
      [],
      RAG,
    );
    expect(screen.queryByText('Add filter')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Use the filter builder' }));
    expect(onChange).toHaveBeenCalledWith('filters', {});
  });

  it('leaves filters as a JSON box on any other node', () => {
    panel([FILTERS_FIELD], { filters: { country: 'LK' } }, [], { name: 'tamtree.demo' });
    expect(screen.queryByText('Add filter')).toBeNull();
  });
});

describe('knowledge upsert inspector', () => {
  const KB_FIELD: ParamField = {
    name: 'kb_id',
    label: 'Knowledge base',
    type: 'options',
    required: true,
    load_options_method: 'listKnowledgeBases',
  };
  const UPSERT = { name: 'tamtree.knowledge_upsert' as const };

  it('names the knowledge base it writes into, and links to it', async () => {
    // An id in a dropdown is not an answer to "which knowledge base is this
    // filling?", and indexing into the wrong one is expensive to undo.
    panel([KB_FIELD], { kb_id: 'kb-1' }, [], {
      ...UPSERT,
      knowledgeBases: [{ id: 'kb-1', name: 'Support docs' }],
    });
    const link = await screen.findByRole('link', { name: 'Support docs' });
    expect(link).toHaveAttribute('href', '/knowledge/kb-1');
  });

  it('asks for a knowledge base when none is chosen, rather than showing nothing', () => {
    panel([KB_FIELD], {}, [], { ...UPSERT, knowledgeBases: [] });
    expect(screen.getByText(/choose a knowledge base/i)).toBeInTheDocument();
  });

  it('says so when the chosen knowledge base is gone', async () => {
    // A silent gap would read as "still loading" for as long as anyone looked.
    panel([KB_FIELD], { kb_id: 'kb-deleted' }, [], { ...UPSERT, knowledgeBases: [] });
    expect(await screen.findByText(/no longer in your workspace/i)).toBeInTheDocument();
  });

  it('is absent on every other node', () => {
    panel([KB_FIELD], { kb_id: 'kb-1' }, [], {
      name: 'tamtree.knowledge_search',
      knowledgeBases: [{ id: 'kb-1', name: 'Support docs' }],
    });
    expect(screen.queryByText(/indexes into/i)).toBeNull();
  });
});

/* PR 4 — the Setup/Advanced restructure. What matters is that the split is
   driven by the field's own shape rather than per-node code, that neither
   section is ever empty-but-present, and that everything the panel used to do
   still happens. */
describe('Setup / Advanced', () => {
  const required: ParamField = { name: 'flow_id', label: 'Flow', type: 'string', required: true };
  const mode: ParamField = { name: 'mode', label: 'Mode', type: 'string', required: true };
  const gated: ParamField = {
    name: 'batch_size',
    label: 'Batch size',
    type: 'number',
    display_options: { show: { mode: ['batch'] } },
  };

  /* Setup is the Configure tab and Advanced is its own tab. The split
     rule is unchanged — what moved is where each half is rendered. */
  it('shows Setup fields on Configure and keeps Advanced ones off it', () => {
    panel([required, mode, gated], { mode: 'batch' });
    expect(screen.getByText('Flow')).toBeInTheDocument();
    // Advanced is a closed disclosure at the foot, not a tab — its content
    // is in the DOM but behind a `<details>` nobody has opened.
    const card = screen.getByText('Batch size').closest('details');
    expect(card).not.toBeNull();
    expect(card).not.toHaveAttribute('open');
    openTab('Advanced');
    expect(card).toHaveAttribute('open');
  });

  it('offers no Advanced card when there is nothing to put in it', () => {
    const { container } = panel([required, mode]);
    expect(container.querySelector('details')).toBeNull();
  });

  /* Conditional visibility runs first and is untouched: a field the node has
     ruled out must not appear in a section at all. */
  it('leaves conditional visibility alone', () => {
    panel([required, mode, gated], { mode: 'while' });
    expect(screen.queryByText('Batch size')).toBeNull();
  });

  it('keeps the empty state for a node with nothing to configure', () => {
    const { container } = panel([]);
    expect(screen.getByText(/This step has nothing to configure/)).toBeInTheDocument();
    expect(container.querySelector('details')).toBeNull();
  });

  /* The empty state must not swallow the settings: a node with no params of
     its own still has retries and a timeout, and a whole class of node lost
     access to them once already. */
  it('still offers Advanced when only the settings live there', () => {
    panel([], {}, [], { props: { onSettingsChange: vi.fn() } });
    expect(
      screen.getByText(/retries and timeout are under Error handling & retries/),
    ).toBeInTheDocument();
    openTab('Advanced');
    expect(screen.getByLabelText('Retry if it fails')).toBeInTheDocument();
  });
});

describe('error handling & retries', () => {
  const onSettingsChange = vi.fn();

  it('offers the node settings under Advanced', () => {
    panel([], {}, [], { props: { onSettingsChange } });
    openTab('Advanced');
    expect(screen.getByLabelText('Retry if it fails')).toBeInTheDocument();
    expect(screen.getByLabelText('Give up after')).toBeInTheDocument();
  });

  it('is absent when the caller cannot persist a change', () => {
    // Better no control than one that silently does nothing.
    panel([]);
    expect(screen.queryByLabelText('Retry if it fails')).toBeNull();
  });

  it('hides the retry count while retries are off', () => {
    panel([], {}, [], { props: { onSettingsChange } });
    openTab('Advanced');
    expect(screen.queryByLabelText('How many times')).toBeNull();
  });

  it('reveals the retry count once retries are on', () => {
    panel([], {}, [], { settings: { retry_on_fail: true }, props: { onSettingsChange } });
    openTab('Advanced');
    expect(screen.getByLabelText('How many times')).toBeInTheDocument();
  });

  it('reports a change as a patch', () => {
    const spy = vi.fn();
    panel([], {}, [], { props: { onSettingsChange: spy } });
    openTab('Advanced');
    fireEvent.click(screen.getByLabelText('Retry if it fails'));
    expect(spy).toHaveBeenCalledWith({ retry_on_fail: true });
  });

  it('treats an empty timeout as no limit, not zero', () => {
    const spy = vi.fn();
    panel([], {}, [], { settings: { timeout_s: 30 }, props: { onSettingsChange: spy } });
    openTab('Advanced');
    fireEvent.change(screen.getByLabelText('Give up after'), { target: { value: '' } });
    expect(spy).toHaveBeenCalledWith({ timeout_s: null });
  });

  it('never lets the retry count contradict the switch', () => {
    const spy = vi.fn();
    panel([], {}, [], { settings: { retry_on_fail: true }, props: { onSettingsChange: spy } });
    openTab('Advanced');
    fireEvent.change(screen.getByLabelText('How many times'), { target: { value: '0' } });
    expect(spy).toHaveBeenCalledWith({ max_retries: 1 });
  });
});

describe('note', () => {
  it('offers the note field under Advanced when the caller can persist it', () => {
    panel([], {}, [], { props: { onNoteInput: vi.fn() } });
    openTab('Advanced');
    expect(screen.getByLabelText('Note')).toBeInTheDocument();
  });

  it('is absent when the caller cannot persist a change', () => {
    panel([]);
    expect(screen.queryByLabelText('Note')).toBeNull();
  });

  it('fires input live, per keystroke, without a commit', () => {
    const onNoteInput = vi.fn();
    const onNoteCommit = vi.fn();
    panel([], {}, [], { props: { onNoteInput, onNoteCommit } });
    openTab('Advanced');
    fireEvent.change(screen.getByLabelText('Note'), { target: { value: 'check with finance' } });
    expect(onNoteInput).toHaveBeenCalledWith('check with finance');
    expect(onNoteCommit).not.toHaveBeenCalled();
  });

  it('commits on blur, the same boundary as a param text edit', () => {
    const onNoteInput = vi.fn();
    const onNoteCommit = vi.fn();
    panel([], {}, [], { props: { onNoteInput, onNoteCommit } });
    openTab('Advanced');
    fireEvent.blur(screen.getByLabelText('Note'));
    expect(onNoteCommit).toHaveBeenCalledTimes(1);
  });

  it('clears to null rather than an empty string', () => {
    const onNoteInput = vi.fn();
    panel([], {}, [], {
      note: 'old note',
      props: { onNoteInput },
    });
    openTab('Advanced');
    fireEvent.change(screen.getByLabelText('Note'), { target: { value: '' } });
    expect(onNoteInput).toHaveBeenCalledWith(null);
  });
});

describe('the one-scroll body', () => {
  it('shows the fields with no tab bar in the way', () => {
    panel([FIELDS.string]);
    expect(screen.queryByRole('tab')).toBeNull();
    expect(screen.queryByRole('tablist')).toBeNull();
    expect(screen.getByText('Name')).toBeInTheDocument();
  });

  it('leaves what a run produced to the drawer, and keeps the fields', () => {
    /* The "What this step produced" card is gone. It drew the same items, with
       the same renderer, off the same query as the run drawer's detail pane a
       keystroke below it — one answer printed twice on one screen, which is two
       answers as soon as either moves. The panel keeps what is about *authoring*
       this step. */
    panel([FIELDS.string], {}, [], {
      props: {
        onRunFrom: vi.fn(),
        runId: 'run-1',
        pinnedData: { demo_1: [{ json: { sku: 'A-1', qty: 2 } }, { json: { sku: 'B-2' } }] },
        runState: {
          status: 'succeeded',
          outputRef: null,
          durationMs: 10,
          stepStatus: 'succeeded',
          error: null,
          startedAt: null,
        },
      },
    });
    expect(screen.getByText('Name')).toBeInTheDocument();
    expect(screen.queryByText('What this step produced')).toBeNull();
    expect(screen.queryByRole('region', { name: 'Item 1' })).toBeNull();
  });

  it('keeps Advanced closed until it is asked for', () => {
    const onSettingsChange = vi.fn();
    panel([FIELDS.string], {}, [], { props: { onSettingsChange } });
    const summary = screen.getByText('Error handling & retries').closest('summary');
    expect(summary).not.toBeNull();
    expect(summary!.closest('details')).not.toHaveAttribute('open');
    fireEvent.click(summary!);
    expect(summary!.closest('details')).toHaveAttribute('open');
  });

  it('puts Advanced last, after the step\u2019s own fields', () => {
    const { container } = panel([FIELDS.string], {}, [], { props: { onSettingsChange: vi.fn() } });
    const body = container.querySelector('details');
    expect(body).not.toBeNull();
    // It is the content you go looking for, never the content you land on.
    const fieldLabel = screen.getByText('Name');
    expect(fieldLabel.compareDocumentPosition(body!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });
});

describe('step-to-step navigation in the header', () => {
  it('names both neighbours and the position', () => {
    panel([FIELDS.string], {}, [], {
      props: {
        onSelectStep: vi.fn(),
        stepOrderIds: ['trigger', 'demo_1', 'send'],
      },
    });
    expect(screen.getByRole('button', { name: /go to the previous step, trigger/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /go to the next step, send/i })).toBeInTheDocument();
    expect(screen.getByText('step 2 of 3')).toBeInTheDocument();
  });

  it('selects the neighbour it names', () => {
    const onSelectStep = vi.fn();
    panel([FIELDS.string], {}, [], {
      props: { onSelectStep, stepOrderIds: ['trigger', 'demo_1', 'send'] },
    });
    fireEvent.click(screen.getByRole('button', { name: /go to the next step, send/i }));
    expect(onSelectStep).toHaveBeenCalledWith('send');
  });

  it('does not wrap at the ends', () => {
    panel([FIELDS.string], {}, [], {
      props: { onSelectStep: vi.fn(), stepOrderIds: ['demo_1', 'send'] },
    });
    // "step 1 of 2": there is no previous, and saying so beats wrapping to the
    // last step, which would make the counter a lie about where you land.
    expect(screen.getByRole('button', { name: /no previous step/i })).toBeDisabled();
  });

  it('is absent for a caller with no flow to walk', () => {
    panel([FIELDS.string]);
    expect(screen.queryByText(/^step \d+ of/)).toBeNull();
  });
});

describe('the run banners', () => {
  const state = (over: Partial<NodeRunState>): NodeRunState => ({
    status: 'idle',
    outputRef: null,
    durationMs: null,
    stepStatus: null,
    error: null,
    startedAt: null,
    ...over,
  });

  it('says another run is in progress, and names the step holding it up', () => {
    panel([FIELDS.string], {}, [], { props: { otherRunningStep: 'even' } });
    expect(screen.getByText(/another run is in progress/i)).toBeInTheDocument();
    expect(screen.getByText('“even”')).toBeInTheDocument();
  });

  it('offers to take the run over', () => {
    const onStopAndRun = vi.fn();
    panel([FIELDS.string], {}, [], { props: { otherRunningStep: 'even', onStopAndRun } });
    fireEvent.click(screen.getByRole('button', { name: /stop it and run this step instead/i }));
    expect(onStopAndRun).toHaveBeenCalled();
  });

  it('reports this step\u2019s own failure, with the reason', () => {
    panel([FIELDS.string], {}, [], {
      props: {
        runState: state({ status: 'failed', durationMs: 9, error: 'TypeError on item 1 of 2' }),
      },
    });
    expect(screen.getByRole('alert')).toHaveTextContent('Failed');
    expect(screen.getByText('TypeError on item 1 of 2')).toBeInTheDocument();
  });

  it('lets this step\u2019s own run win over another step\u2019s', () => {
    // What is true of *this* step comes before what is true elsewhere.
    panel([FIELDS.string], {}, [], {
      props: { otherRunningStep: 'even', runState: state({ status: 'running', startedAt: Date.now() }) },
    });
    expect(screen.queryByText(/another run is in progress/i)).toBeNull();
    expect(screen.getByRole('status')).toHaveTextContent('Running');
  });

  it('says nothing when there is nothing to say', () => {
    const { container } = panel([FIELDS.string]);
    expect(container.querySelector('[role="alert"]')).toBeNull();
  });

  it('opens the parameter the failure blames (Stage E)', () => {
    panel([FIELDS.string, FIELDS.number], {}, [], {
      props: { runState: state({ status: 'failed', error: 'bad expression', errorField: 'count' }) },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Open the failing “Count”' }));
    expect(document.activeElement).toBe(
      document.querySelector('[data-param-field="count"] input'),
    );
  });

  it('offers no link to a parameter the panel does not show', () => {
    panel([FIELDS.string], {}, [], {
      props: { runState: state({ status: 'failed', error: 'bad', errorField: 'not_here' }) },
    });
    expect(screen.queryByRole('button', { name: /open the failing/i })).toBeNull();
  });
});

describe('the sticky footer', () => {
  it('carries Run from here, out of the header', () => {
    panel([FIELDS.string], {}, [], { props: { onRunFrom: vi.fn() } });
    const footer = screen.getByRole('button', { name: 'Run from here' }).closest('footer');
    expect(footer).not.toBeNull();
  });

  it('says how many steps downstream a run would re-run', () => {
    panel([FIELDS.string], {}, [], { props: { onRunFrom: vi.fn(), downstreamCount: 3 } });
    expect(screen.getByText(/3 steps downstream will re-run/)).toBeInTheDocument();
  });

  it('says so plainly when nothing follows, rather than printing "0 steps"', () => {
    panel([FIELDS.string], {}, [], { props: { onRunFrom: vi.fn(), downstreamCount: 0 } });
    expect(screen.getByText(/nothing runs after this step/i)).toBeInTheDocument();
  });

  it('agrees with the singular', () => {
    panel([FIELDS.string], {}, [], { props: { onRunFrom: vi.fn(), downstreamCount: 1 } });
    expect(screen.getByText(/1 step downstream will re-run/)).toBeInTheDocument();
  });

  it('asks the canvas to dim the out-of-scope steps while the button is hovered', () => {
    const onRunScopeHover = vi.fn();
    panel([FIELDS.string], {}, [], { props: { onRunFrom: vi.fn(), onRunScopeHover } });
    const button = screen.getByRole('button', { name: 'Run from here' });
    fireEvent.mouseEnter(button);
    expect(onRunScopeHover).toHaveBeenCalledWith(true);
    fireEvent.mouseLeave(button);
    expect(onRunScopeHover).toHaveBeenCalledWith(false);
  });

  it('dims for a keyboard user too', () => {
    const onRunScopeHover = vi.fn();
    panel([FIELDS.string], {}, [], { props: { onRunFrom: vi.fn(), onRunScopeHover } });
    fireEvent.focus(screen.getByRole('button', { name: 'Run from here' }));
    expect(onRunScopeHover).toHaveBeenCalledWith(true);
  });
});

describe('renaming a step in the header', () => {
  it('is plain text when the panel cannot rename — not a control that does nothing', () => {
    panel([]);
    expect(screen.queryByRole('button', { name: /rename this step/i })).toBeNull();
    expect(screen.getByText('demo_1')).toBeInTheDocument();
  });

  it('renames on Enter and reports the new name', () => {
    const onRename = vi.fn();
    panel([], {}, [], { props: { onRename, nodeIds: ['demo_1', 'gate'] } });
    fireEvent.click(screen.getByRole('button', { name: /rename this step/i }));
    const box = screen.getByLabelText('Step name');
    fireEvent.change(box, { target: { value: 'refund' } });
    fireEvent.keyDown(box, { key: 'Enter' });
    expect(onRename).toHaveBeenCalledWith('refund');
  });

  it('refuses a name another step already has, and says which rule it broke', () => {
    const onRename = vi.fn();
    panel([], {}, [], { props: { onRename, nodeIds: ['demo_1', 'gate'] } });
    fireEvent.click(screen.getByRole('button', { name: /rename this step/i }));
    const box = screen.getByLabelText('Step name');
    fireEvent.change(box, { target: { value: 'gate' } });
    expect(screen.getByText(/already has this name/i)).toBeInTheDocument();
    fireEvent.keyDown(box, { key: 'Enter' });
    expect(onRename).not.toHaveBeenCalled();
  });

  it('abandons on Escape, leaving the name as it was', () => {
    const onRename = vi.fn();
    panel([], {}, [], { props: { onRename, nodeIds: ['demo_1'] } });
    fireEvent.click(screen.getByRole('button', { name: /rename this step/i }));
    const box = screen.getByLabelText('Step name');
    fireEvent.change(box, { target: { value: 'whatever' } });
    fireEvent.keyDown(box, { key: 'Escape' });
    expect(onRename).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: /rename this step/i })).toHaveTextContent('demo_1');
  });

  /* The id was a permanently visible mono row under the title. It is a
     debugging value — one tap to copy, and a visible button rather than a
     hover reveal, because hover does not exist on the tablet this has to work
     on. */
  it('puts the id behind a copy button rather than a third heading row', () => {
    panel([], {}, [], { props: { onRename: vi.fn(), nodeIds: ['demo_1'] } });
    expect(screen.getByRole('button', { name: /copy this step/i })).toBeInTheDocument();
  });
});

describe('the header action bar', () => {
  it('says a step has not run yet, rather than showing nothing', () => {
    panel([]);
    // A status chip beside the name, not a third metadata row under it.
    expect(screen.getByText('Not run yet')).toBeInTheDocument();
  });

  /* Only what the run actually recorded. `NodeRunState` has no cost field, so
     there is no cost line — a made-up number in the panel people use to debug
     money-spending steps is the worst possible invention. */
  it('reports the last run from real data only', () => {
    panel([], {}, [], {
      props: {
        runState: {
          status: 'succeeded',
          outputRef: null,
          durationMs: 4_200,
          stepStatus: 'succeeded',
          error: null,
          startedAt: null,
        },
      },
    });
    expect(screen.getByText(/Done · 4s/)).toBeInTheDocument();
    expect(screen.queryByText(/\$/)).toBeNull();
  });

  it('names the failure reason when there is one', () => {
    panel([], {}, [], {
      props: {
        runState: {
          status: 'failed',
          outputRef: null,
          durationMs: 900,
          stepStatus: 'failed',
          error: 'credential expired',
          startedAt: null,
        },
      },
    });
    // Once, in the body's failed banner — not also truncated in the header.
    expect(screen.getByRole('alert')).toHaveTextContent('credential expired');
  });

  /* The run is the header's primary — it is this panel's "test step" and
     belongs where the eye starts, not at the bottom of a full-height panel. */
  it('runs from here off the header primary', () => {
    const onRunFrom = vi.fn();
    panel([], {}, [], { props: { onRunFrom, onDuplicate: vi.fn(), onDelete: vi.fn() } });
    fireEvent.click(screen.getByRole('button', { name: /Run from here/ }));
    expect(onRunFrom).toHaveBeenCalled();
  });

  /* Rare and destructive-adjacent: they get a menu, not two permanent slots.
     Radix DropdownMenu opens on pointerdown, not click (AgentsPage.test.tsx
     precedent) — a plain `fireEvent.click` never opens it in jsdom. */
  /* Duplicate and Delete are buttons on the action row, not a ⋯ menu: two taps
     to reach a two-item menu is worse than two buttons, and the canvas's undo
     covers both. */
  it('puts Duplicate and Delete on the action row, one tap each', () => {
    const onDuplicate = vi.fn();
    const onDelete = vi.fn();
    panel([], {}, [], { props: { onRunFrom: vi.fn(), onDuplicate, onDelete } });

    expect(
      screen.queryByRole('button', { name: 'More actions for this step' }),
    ).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Duplicate step' }));
    expect(onDuplicate).toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Delete step' }));
    expect(onDelete).toHaveBeenCalled();
  });

  /* The whole header — identity *and* the verbs under it — carries the step's
     category colour. The verbs belong to the step as much as its name does. */
  it('washes the whole header in the step category colour', () => {
    const { container } = panel([], {}, [], { props: { onRunFrom: vi.fn(), onDelete: vi.fn() } });
    const header = container.querySelector('header') as HTMLElement;
    expect(header.style.background).not.toBe('');
    expect(within(header).getByText(/Not run yet/)).toBeInTheDocument();
    // The header keeps identity; Run / Duplicate / Delete are the footer's.
    expect(within(header).queryByRole('button', { name: 'Delete step' })).toBeNull();
    expect(within(header).queryByRole('button', { name: /Run from here/ })).toBeNull();
  });

  /* A control that refuses without explaining is worse than no control — and a
     `title=` tooltip does not exist on the tablet this panel now has to work
     on, so the reason is text in the header. */
  it('says why Run from here is unavailable, in words on the panel', () => {
    panel([], {}, [], {
      props: {
        onRunFrom: vi.fn(),
        runFromDisabled: true,
        runFromDisabledReason: 'A run is already in flight',
      },
    });
    expect(screen.getByRole('button', { name: /Run from here/ })).toBeDisabled();
    expect(screen.getByText('A run is already in flight')).toBeInTheDocument();
  });

  it('pins the actions in a footer, where a primary action belongs', () => {
    // The inverse of what asserted. That reasoning held while the body was
    // tabbed and short; on one long scroll a header action scrolls away.
    const { container } = panel([], {}, [], {
      props: { onRunFrom: vi.fn(), onDuplicate: vi.fn(), onDelete: vi.fn() },
    });
    const footer = container.querySelector('footer') as HTMLElement;
    expect(footer).not.toBeNull();
    expect(within(footer).getByRole('button', { name: 'Run from here' })).toBeInTheDocument();
    expect(within(footer).getByRole('button', { name: 'Delete step' })).toBeInTheDocument();
  });

  it('offers no actions at all when the caller supplies none', () => {
    panel([]);
    expect(screen.queryByRole('button', { name: /Run from here/ })).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'More actions for this step' }),
    ).not.toBeInTheDocument();
  });
});

describe('approval gate timeout policy (tamtree.approval)', () => {
  const APPROVAL_PARAMS: ParamField[] = [
    { name: 'title', label: 'Headline', type: 'string', default: 'Approval needed' },
    { name: 'message', label: 'Context for the reviewer', type: 'string', default: '' },
    {
      name: 'timeout_s',
      label: 'Wait for',
      type: 'number',
      default: 86400,
    },
    {
      name: 'on_timeout',
      label: 'If nobody answers',
      type: 'options',
      default: 'reject',
      options: [
        { value: 'reject', label: 'Reject' },
        { value: 'approve', label: 'Approve' },
      ],
    },
  ];

  it('keeps Wait for and If nobody answers in one compact settings card', () => {
    panel(APPROVAL_PARAMS, { timeout_s: 86400, on_timeout: 'reject' }, [], {
      name: 'tamtree.approval',
    });
    expect(screen.getByText('Wait for').className).not.toContain('uppercase');
    expect(screen.getByText('If nobody answers').className).not.toContain('uppercase');
    expect(screen.getByLabelText('Wait for')).toHaveValue(86400);
    expect(screen.getByText('sec')).toBeInTheDocument();
  });
});

describe('the trigger payload schema', () => {
  const INPUT_SCHEMA: ParamField = {
    name: 'input_schema',
    label: 'Fields this trigger sends',
    type: 'json',
    description: 'Optional JSON Schema describing the data this trigger produces.',
  };

  it('renders typed rows instead of a JSON textarea', () => {
    panel([INPUT_SCHEMA], {
      input_schema: { type: 'object', properties: { topic: { type: 'string' } } },
    });
    expect(screen.getByLabelText('Field name topic')).toHaveValue('topic');
    /* The type is named by a `Tooltip`, not a native `title` — same reason
       this file already gives for the run affordance: a `title=` does not
       exist on a tablet, and cannot be styled or reviewed. */
    fireEvent.focus(screen.getByRole('button', { name: 'Type of topic' }));
    expect(screen.getByRole('tooltip')).toHaveTextContent('Text');
    // The raw schema is still reachable — as the second view, not the only one.
    expect(screen.getByRole('button', { name: 'JSON' })).toBeInTheDocument();
  });

  it('writes the edited schema back to the param', () => {
    const { onChange } = panel([INPUT_SCHEMA], {});
    fireEvent.click(screen.getByRole('button', { name: '+ Add field' }));
    fireEvent.change(screen.getByLabelText(/^Field name/), { target: { value: 'topic' } });
    expect(onChange).toHaveBeenLastCalledWith('input_schema', {
      type: 'object',
      properties: { topic: { type: 'string' } },
    });
  });

  it('leaves other json params on the plain textarea', () => {
    panel([{ name: 'body', label: 'Body', type: 'json' }], { body: { a: 1 } });
    expect(screen.queryByRole('button', { name: 'JSON' })).not.toBeInTheDocument();
  });
});

/**
 * The sweep. The picker reached every param the moment
 * `ExpressionModeField` mounted it, which is exactly the kind of claim that is
 * true in the abstract and wrong on three node types. So: each of these is
 * rendered and read — the picker opens on the param, names *that* param as its
 * target, and what it inserts is the `{{ }}` the engine resolves.
 *
 * Params are transcribed from the manifests they belong to
 * (`packages/nodes/tamtree_nodes/http.py`, `utility.py`, `connectors/launch.py`,
 * `packages/ai/tamtree_ai/nodes.py`); `packages/nodes/tests/test_param_controls.py`
 * pins the types this file assumes, so a manifest edit cannot quietly leave
 * this sweep asserting something the product no longer does.
 */
describe('the data picker, on every node type that maps upstream data', () => {
  const UPSTREAM = {
    flowId: 'flow-1',
    upstreamSteps: [{ id: 'fetch', name: 'Fetch orders' }],
  };
  const CONTRACTS = {
    fetch: {
      node_id: 'fetch',
      port: 'main',
      provenance: null,
      json_schema: {},
      fields: [
        {
          name: 'email',
          path: 'email',
          expression: '["email"]',
          type: 'string',
          required: false,
          sample: 'ada@example.com',
          children: [],
          description: null,
        },
      ],
      drift: [],
      sources: [],
      sample_source: 'run' as const,
      run_id: null,
    },
  };
  const REF = '{{ $node("fetch").json["email"] }}';

  const str = (name: string, label: string): ParamField => ({ name, label, type: 'string' });
  const map = (name: string, label: string): ParamField => ({ name, label, type: 'json' });

  interface Case {
    /** The node type, which is what `keyValueParam` is keyed by. */
    node: string;
    param: ParamField;
    /** Existing value, for the row-shaped params — a map with no rows has no
     *  value control to insert into, and adding one is `KeyValueEditor`'s own
     *  test, not this one. */
    value?: unknown;
    /** What the picker's header must name. A row names itself by its
     *  `key-value-params.ts` **noun** — "Header value 1", not "Headers value
     *  1" — which is right inside one panel and is also why an HTTP body row
     *  and a Set Fields row both say "Field value 1". */
    target: string;
    /** What lands in the param. */
    expected: unknown;
  }

  const CASES: [string, Case][] = [
    [
      'HTTP · URL',
      { node: 'tamtree.http_request', param: str('url', 'URL'), target: 'URL', expected: REF },
    ],
    [
      'HTTP · a header value',
      {
        node: 'tamtree.http_request',
        param: map('headers', 'Headers'),
        value: { 'X-Customer': '' },
        target: 'Header value 1',
        expected: { 'X-Customer': REF },
      },
    ],
    [
      'HTTP · a query parameter',
      {
        node: 'tamtree.http_request',
        param: map('query', 'Query parameters'),
        value: { email: '' },
        target: 'Parameter value 1',
        expected: { email: REF },
      },
    ],
    [
      'HTTP · a body field',
      {
        node: 'tamtree.http_request',
        param: map('body', 'JSON body'),
        value: { to: '' },
        target: 'Field value 1',
        expected: { to: REF },
      },
    ],
    [
      'Code · an Input Data row',
      {
        node: 'tamtree.code',
        param: { name: 'input_data', label: 'Inputs', type: 'collection' },
        value: [{ key: 'who', value: '' }],
        target: 'Input value 1',
        expected: [{ key: 'who', value: REF }],
      },
    ],
    [
      'If · the condition',
      {
        node: 'tamtree.if',
        param: str('condition', 'Condition'),
        target: 'Condition',
        expected: REF,
      },
    ],
    [
      'Filter · the condition',
      {
        node: 'tamtree.filter',
        param: str('condition', 'Condition'),
        target: 'Condition',
        expected: REF,
      },
    ],
    [
      'Switch · the value matched against the cases',
      { node: 'tamtree.switch', param: str('value', 'Value'), target: 'Value', expected: REF },
    ],
    [
      'Agent step · the input sent to the agent',
      {
        node: 'tamtree.agent_step',
        param: str('prompt', 'Input'),
        target: 'Input',
        expected: REF,
      },
    ],
    [
      'Chat · the prompt',
      { node: 'tamtree.llm_chat', param: str('prompt', 'Prompt'), target: 'Prompt', expected: REF },
    ],
    [
      'Gmail · the body of the mail',
      {
        node: 'tamtree.gmail_send',
        param: str('body', 'Body'),
        target: 'Body',
        expected: REF,
      },
    ],
    [
      'Set Fields · a field value',
      {
        node: 'tamtree.set',
        param: map('fields', 'Fields'),
        value: { greeting: '' },
        target: 'Field value 1',
        expected: { greeting: REF },
      },
    ],
    [
      'Knowledge upsert · a metadata attribute',
      {
        node: 'tamtree.knowledge_upsert',
        param: map('metadata', 'Metadata'),
        value: { title: '' },
        target: 'Attribute value 1',
        expected: { title: REF },
      },
    ],
    [
      'Return · a field of the result',
      {
        node: 'tamtree.return',
        param: map('data', 'Result'),
        value: { order: '' },
        target: 'Field value 1',
        expected: { order: REF },
      },
    ],
    [
      // The only `list`: no names anywhere, so the row is addressed by the
      // column it is, and the value lands at that position in the array.
      'Google Sheets · a cell of the row',
      {
        node: 'tamtree.google_sheets_append',
        param: map('values', 'Row values'),
        value: [''],
        target: 'Cell 1',
        expected: [REF],
      },
    ],
  ];

  it.each(CASES)('%s', async (_name, testCase) => {
    const { onChange } = panel(
      [testCase.param],
      testCase.value === undefined ? {} : { [testCase.param.name]: testCase.value },
      ['Fetch orders'],
      { name: testCase.node, contracts: CONTRACTS, props: UPSTREAM },
    );
    // One param, so one trigger — the picker a row carries and the picker a
    // whole param carries are the same control, and this is where that would
    // stop being true.
    fireEvent.click(screen.getByRole('button', { name: 'Insert data' }));
    const sheet = screen.getByRole('dialog', { name: 'Insert data' });
    expect(within(sheet).getByText(testCase.target)).toBeInTheDocument();
    fireEvent.click(await within(sheet).findByRole('button', { name: /^email/ }));
    expect(onChange).toHaveBeenCalledWith(testCase.param.name, testCase.expected);
  });
});

/** The Code node's network control describes the tier the workspace
 *  actually runs code in.
 *
 *  Every limitation below is silent from the author's side — the step simply
 *  fails to connect, on a website the panel above it lists as allowed — which
 *  is why they belong next to the control rather than in a runbook. The
 *  sentences themselves are the server's, so this suite asserts that the panel
 *  *shows what the server said*, never a copy of it. */
describe('Code node network control — App Runtime', () => {
  const NETWORK: ParamField = {
    name: 'network',
    label: 'Internet access',
    type: 'options',
    options: [
      { value: 'off', label: 'Off' },
      { value: 'allowlist', label: 'Only these websites' },
      { value: 'full', label: 'Full internet access' },
    ],
  };
  const HOSTS: ParamField = { name: 'network_hosts', label: 'Websites', type: 'collection' };
  const NOTE = 'Code steps running in the App Runtime can reach these websites and no others.';

  const codePanel = (values: Record<string, unknown>, appRuntime?: Record<string, unknown>) =>
    panel([NETWORK, HOSTS], values, [], { name: 'tamtree.code', appRuntime });
  const appPanel = (values: Record<string, unknown>, appRuntime?: Record<string, unknown>) =>
    panel([NETWORK, HOSTS], values, [], { name: 'tamtree.app', appRuntime });

  it('states the tier limits where the level is chosen', async () => {
    appPanel(
      { network: 'allowlist', network_hosts: ['api.example.com'] },
      { tier: 'app_runtime', egress_allowlist: ['api.example.com'], egress_note: NOTE },
    );

    expect(await screen.findByText(NOTE)).toBeInTheDocument();
  });

  it('says full access will be refused, not that it is risky', async () => {
    // The ordinary warning is about what a step may reach. Here it would be
    // actively wrong: full access is not a risk this workspace is taking, it is
    // an option its runtime does not have.
    appPanel({ network: 'full' }, { tier: 'app_runtime', egress_note: NOTE });

    expect(await screen.findByText(/full internet access isn’t available/i)).toBeInTheDocument();
    expect(screen.queryByText(/any address this server can/i)).not.toBeInTheDocument();
  });

  it('leaves a subprocess workspace with the warning it has always had', async () => {
    codePanel({ network: 'full' }, { tier: 'subprocess', egress_note: NOTE });

    expect(await screen.findByText(/any address this server can/i)).toBeInTheDocument();
    expect(screen.queryByText(NOTE)).not.toBeInTheDocument();
  });

  it('keeps a Code step on the sandbox warning even with an App Runtime', async () => {
    // Code execution is built in and never runs in the App Runtime.
    codePanel({ network: 'full' }, { tier: 'app_runtime', egress_note: NOTE });

    expect(await screen.findByText(/any address this server can/i)).toBeInTheDocument();
    expect(screen.queryByText(NOTE)).not.toBeInTheDocument();
  });

  it('says nothing about egress when the step asks for none', async () => {
    appPanel({ network: 'off' }, { tier: 'app_runtime', egress_note: NOTE });

    expect(screen.queryByText(NOTE)).not.toBeInTheDocument();
  });

  it('renders nothing extra when the server does not report a tier', async () => {
    // A server predating `/api/app-runtime`, and the shape of every other test
    // in this file: the control is exactly what it was.
    codePanel({ network: 'full' });

    expect(await screen.findByText(/any address this server can/i)).toBeInTheDocument();
  });
});

/* Evals-only test data: a step's panel has no draft pinning. A pin is a mock
   of the picked test case, set from the workbench's Pin output. */
describe('pinning a step’s own output', () => {
  it('offers no draft pin on a step’s panel', () => {
    panel([FIELDS.string], {}, [], {
      props: { runId: 'run-1', pinnedData: { demo_1: [{ json: { text: 'the drafted post' } }] } },
    });

    expect(screen.queryByText(/won’t run/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Unpin' })).toBeNull();
  });
});

/** cloud-functions panel rework (gate, 2026-10-02): Region is a list with a
 *  ƒx way out, the raw-mode Body is rows, and one Connection list replaces the
 *  per-type slots. */
describe('Cloud Function step', () => {
  const PARAMS: ParamField[] = [
    {
      name: 'provider',
      label: 'Where it runs',
      type: 'options',
      default: 'https',
      options: [
        { value: 'https', label: 'HTTPS endpoint' },
        { value: 'aws_lambda', label: 'AWS Lambda' },
      ],
    },
    {
      name: 'region',
      label: 'Region',
      type: 'options',
      default: '',
      options: [
        { value: '', label: "Connection's default" },
        { value: 'eu-west-1', label: 'eu-west-1' },
      ],
      display_options: { show: { provider: ['aws_lambda'] } },
    },
    { name: 'function', label: 'Function', type: 'string', default: '' },
    {
      name: 'mode',
      label: 'Send',
      type: 'options',
      default: 'envelope',
      options: [
        { value: 'envelope', label: 'Items, inputs and variables' },
        { value: 'raw', label: 'A body I build' },
      ],
    },
    {
      name: 'body',
      label: 'Body',
      type: 'json',
      default: {},
      display_options: { show: { mode: ['raw'] } },
    },
  ];
  const SLOTS: CredentialRequirement[] = [
    { type: 'https_function', required: false },
    { type: 'aws_role', required: false },
    { type: 'aws_sigv4', required: false },
  ];
  const lambda = (values: Record<string, unknown>, bound: Record<string, string> = {}) =>
    panel(PARAMS, { provider: 'aws_lambda', ...values }, [], {
      name: 'tamtree.cloud_function',
      slots: SLOTS,
      bound,
    });

  it('draws Region as a list led by the connection default, with ƒx to type an expression', () => {
    const { onChange } = lambda({ region: '' });
    expect(screen.getByRole('combobox', { name: 'Region' })).toHaveTextContent("Connection's default");
    fireEvent.click(screen.getByRole('switch', { name: 'Edit Region as expression' }));
    expect(screen.queryByRole('combobox', { name: 'Region' })).toBeNull();
    // Back to the list: a value it cannot show is reset, not left invisible.
    fireEvent.click(screen.getByRole('switch', { name: 'Edit as expression' }));
    expect(screen.getByRole('combobox', { name: 'Region' })).toBeInTheDocument();
    expect(onChange).not.toHaveBeenCalledWith('region', expect.stringContaining('{{'));
  });

  it('opens Region in ƒx when it already holds an expression', () => {
    lambda({ region: '{{ $json.region }}' });
    expect(screen.queryByRole('combobox', { name: 'Region' })).toBeNull();
  });

  it('draws the raw-mode Body as rows', () => {
    lambda({ mode: 'raw', body: { greeting: 'hi' } });
    expect(screen.getByRole('button', { name: '+ Add field' })).toBeInTheDocument();
    expect(screen.getByDisplayValue('greeting')).toBeInTheDocument();
  });

  it('shows one Connection list and a searchable Function on Lambda, no per-type slots', () => {
    lambda({ function: 'tamtree-echo' });
    expect(screen.getByRole('combobox', { name: 'Connection' })).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: 'Function' })).toHaveTextContent('tamtree-echo');
    expect(screen.queryByText('Your functions')).toBeNull();
    expect(screen.queryByText('AWS role', { selector: 'label' })).toBeNull();
  });

  it('puts Connection under "Where it runs", since the provider decides what it lists', () => {
    lambda({ function: 'tamtree-echo' });
    const order = ['Where it runs', 'Connection', 'Region', 'Function'].map((name) =>
      screen.getByRole('combobox', { name }),
    );
    for (let index = 1; index < order.length; index += 1) {
      expect(
        order[index - 1].compareDocumentPosition(order[index]) & Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy();
    }
  });
});

/* Workbench redesign: the same panel, drawn at the workbench's scale. */
describe('ParamPanel in the step workbench', () => {
  const required: ParamField = {
    name: 'sheet',
    label: 'Sheet',
    type: 'string',
    required: true,
  } as ParamField;

  /* The title is what the step does; the id is the secondary line. */
  it('titles the step by its action and keeps the id renameable under it', () => {
    panel([], {}, [], { props: { inWorkbench: true, onRename: vi.fn(), nodeIds: ['demo_1'] } });
    expect(screen.getByTestId('step-action-title')).toHaveTextContent('Demo Step');
    expect(screen.getByRole('button', { name: /Rename this step \(currently demo_1\)/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Copy this step’s id' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Read about this step type' })).toHaveAttribute(
      'href',
      expect.stringContaining('/reference/node-types/#tamtreedemo'),
    );
  });

  /* Duplicate and delete live behind ⋯, not in the footer. */
  it('moves Duplicate and Delete into the ⋯ step menu', () => {
    const onDuplicate = vi.fn();
    const onDelete = vi.fn();
    const { container } = panel([], {}, [], { props: { inWorkbench: true, onDuplicate, onDelete } });
    const footer = container.querySelector('footer');
    if (footer) expect(within(footer).queryByRole('button', { name: 'Delete step' })).toBeNull();

    fireEvent.pointerDown(screen.getByRole('button', { name: 'More actions for this step' }), {
      button: 0,
      pointerType: 'mouse',
    });
    expect(screen.getByRole('menuitem', { name: /Copy step id/ })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('menuitem', { name: /Duplicate step/ }));
    expect(onDuplicate).toHaveBeenCalled();
  });

  /* Row 55: read-only keeps the menu but drops the destructive items. */
  it('hides Duplicate and Delete from the menu when read-only', () => {
    panel([], {}, [], {
      props: { inWorkbench: true, readOnly: true, onDuplicate: vi.fn(), onDelete: vi.fn() },
    });
    fireEvent.pointerDown(screen.getByRole('button', { name: 'More actions for this step' }), {
      button: 0,
      pointerType: 'mouse',
    });
    expect(screen.getByRole('menuitem', { name: /Copy step id/ })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: /Delete step/ })).toBeNull();
    expect(screen.queryByRole('menuitem', { name: /Duplicate step/ })).toBeNull();
  });

  /* Sentence-case labels, and one legend for the asterisk. */
  it('labels in sentence case and explains the required marker once', () => {
    const { container } = panel([required], {}, [], { props: { inWorkbench: true } });
    const label = screen.getByText('Sheet', { selector: 'label, label *' });
    expect(label.closest('label')?.className).not.toContain('uppercase');
    const footer = container.querySelector('footer') as HTMLElement;
    expect(footer).toHaveTextContent('Fields marked * are required');
  });

  /* The schema's description is a visible help line, and only if set. */
  it('shows each param’s description as help under it', () => {
    const described = { ...required, description: 'The tab to read, e.g. Sheet1.' } as ParamField;
    const bare = { name: 'note2', label: 'Other', type: 'string' } as ParamField;
    panel([described, bare], {}, [], { props: { inWorkbench: true } });
    expect(screen.getByText('The tab to read, e.g. Sheet1.')).toBeInTheDocument();
  });

  /* The summary of what the step will do. */
  it('says what a known step type will do, above its fields', () => {
    panel([{ name: 'url', label: 'URL', type: 'string' } as ParamField], { url: 'https://x.y', method: 'GET' }, [], {
      name: 'tamtree.http_request',
      props: { inWorkbench: true },
    });
    expect(screen.getByTestId('step-summary')).toHaveTextContent(
      'Sends a GET request to https://x.y for each input item.',
    );
  });

  it('keeps the docked panel exactly as it was', () => {
    panel([required]);
    expect(screen.queryByTestId('step-action-title')).toBeNull();
    expect(screen.queryByText(/Fields marked/)).toBeNull();
  });
});
