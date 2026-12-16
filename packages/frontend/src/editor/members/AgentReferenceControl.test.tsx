import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { beforeAll, describe, expect, it, vi } from 'vitest';

import type { AgentDrift } from '../../lib/api/flows';
import {
  AgentDriftContext,
  AgentReferenceControl,
  NewAgentDefaultsContext,
} from './AgentReferenceControl';
import { ReadOnlyProvider } from '../steppanel/read-only';

// Radix Select scrolls the highlighted item into view on open; jsdom has no
// layout, so stub it (standard Radix-in-jsdom shim).
beforeAll(() => {
  window.HTMLElement.prototype.scrollIntoView = vi.fn();
});

const DRIFT: AgentDrift = {
  place: 'lead',
  node_id: 'lead',
  member_index: null,
  agent_id: 'ag-1',
  agent_name: 'Research Lead',
  pinned_version: 2,
  current_version: 3,
};

function renderControl(
  value: string,
  { drift = [] }: { drift?: AgentDrift[] } = {},
) {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ items: [{ id: 'ag-1', name: 'Research Lead' }] }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    ),
  );
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <AgentDriftContext.Provider value={drift}>
          <AgentReferenceControl value={value} onChange={vi.fn()} />
        </AgentDriftContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('AgentReferenceControl', () => {
  /* The draft already uses the newer version; the live workflow does
     not until it is published, and the picker says so. */
  it('says when the live workflow runs an older version of this agent', () => {
    renderControl('ag-1', { drift: [DRIFT] });
    expect(screen.getByRole('status')).toHaveTextContent(
      'Research Lead has a newer version (v3). The live workflow runs v2 until you publish.',
    );
  });

  it('says nothing for an agent the live workflow is current on', () => {
    renderControl('ag-2', { drift: [DRIFT] });
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });

  it('links to the agent page, in a new tab', () => {
    renderControl('ag-1');
    expect(screen.getByRole('link', { name: 'Edit this agent' })).toHaveAttribute(
      'href',
      '/agents/ag-1',
    );
  });
});

describe('AgentReferenceControl "＋ New agent…"', () => {
  const json = (body: unknown, status = 200) =>
    Promise.resolve(
      new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

  /** `creates` answers each POST in turn: 201 with the agent, or the status. */
  function setupCreate(
    creates: number[] = [201],
    { readOnly = false, defaults = {} }: { readOnly?: boolean; defaults?: object } = {},
  ) {
    const onChange = vi.fn();
    const tab = { location: { href: '' }, close: vi.fn() };
    vi.stubGlobal('open', vi.fn(() => tab));
    const answers = [...creates];
    const fetchMock = vi.fn((url: string, init?: RequestInit) => {
      if (url.startsWith('/api/agents') && init?.method === 'POST') {
        const status = answers.shift() ?? 500;
        const name = JSON.parse(String(init.body)).name as string;
        return status === 201
          ? json({ id: 'ag-new', name }, 201)
          : json(
              { error: { code: status === 409 ? 'conflict' : 'internal', message: 'no' } },
              status,
            );
      }
      return json({
        items: [
          { id: 'ag-1', name: 'Support lead' },
          { id: 'ag-2', name: 'Support lead 2' },
        ],
      });
    });
    vi.stubGlobal('fetch', fetchMock);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <MemoryRouter>
        <QueryClientProvider client={client}>
          <ReadOnlyProvider readOnly={readOnly}>
            <NewAgentDefaultsContext.Provider value={defaults}>
              <AgentReferenceControl value="" onChange={onChange} />
            </NewAgentDefaultsContext.Provider>
          </ReadOnlyProvider>
        </QueryClientProvider>
      </MemoryRouter>,
    );
    const posts = () =>
      fetchMock.mock.calls
        .filter(([, init]) => init?.method === 'POST')
        .map(([, init]) => JSON.parse(String(init?.body)));
    return { onChange, tab, posts };
  }

  async function chooseNewAgent() {
    const trigger = await screen.findByRole('combobox', { name: 'Agent' });
    fireEvent.keyDown(trigger, { key: 'ArrowDown' });
    const item = await screen.findByRole('option', { name: '＋ New agent…' });
    await waitFor(() => expect(item).not.toHaveAttribute('aria-disabled'));
    fireEvent.click(item);
  }

  it('creates an agent named for its role, selects it and opens it in a new tab', async () => {
    const { onChange, tab, posts } = setupCreate([201], {
      defaults: { name: 'Support lead' },
    });
    await chooseNewAgent();

    // The tab opens on the click, before the request — after an await the
    // browser would block it as a popup.
    expect(window.open).toHaveBeenCalledWith('', '_blank');
    await waitFor(() => expect(onChange).toHaveBeenCalledWith('ag-new'));
    expect(tab.location.href).toMatch(/\/agents\/ag-new$/);
    // "Support lead" and "Support lead 2" are taken; the lead keeps the
    // server's instructions (none sent).
    expect(posts()).toEqual([{ name: 'Support lead 3' }]);
  });

  it('sends the instructions it was given', async () => {
    const { onChange, posts } = setupCreate([201], {
      defaults: { name: 'Summarize', instructions: 'You are a helpful assistant.' },
    });
    await chooseNewAgent();
    await waitFor(() => expect(onChange).toHaveBeenCalledWith('ag-new'));
    expect(posts()).toEqual([{ name: 'Summarize', instructions: 'You are a helpful assistant.' }]);
  });

  it('retries a name taken in the meantime with the next number', async () => {
    const { onChange, posts } = setupCreate([409, 201], { defaults: { name: 'Support lead' } });
    await chooseNewAgent();
    await waitFor(() => expect(onChange).toHaveBeenCalledWith('ag-new'));
    expect(posts().map((body) => body.name)).toEqual(['Support lead 3', 'Support lead 4']);
  });

  it('closes the blank tab and says so when the create fails', async () => {
    const { onChange, tab } = setupCreate([500]);
    await chooseNewAgent();
    expect(await screen.findByText('Couldn’t create the agent. Try again.')).toBeInTheDocument();
    expect(tab.close).toHaveBeenCalled();
    expect(onChange).not.toHaveBeenCalled();
  });

  it('is not offered in a read-only panel', async () => {
    setupCreate([], { readOnly: true });
    const trigger = await screen.findByRole('combobox', { name: 'Agent' });
    fireEvent.keyDown(trigger, { key: 'ArrowDown' });
    await screen.findByRole('option', { name: 'Support lead' });
    expect(screen.queryByRole('option', { name: '＋ New agent…' })).not.toBeInTheDocument();
  });
});
