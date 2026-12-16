import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';

import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';
import { AgentNewPage } from './AgentNewPage';
import { HeaderHarness } from '../../test/header-harness';

function body(payload: unknown, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

/** Every catalog empty — the create page's sections must render before any of
 *  them resolve, since a brand-new agent has nothing attached to name. */
function stubApi(onCreate?: () => Response) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === 'POST' && String(input) === '/api/agents') {
      return Promise.resolve(onCreate ? onCreate() : body({ id: 'new1', name: 'Returns Helper' }));
    }
    return Promise.resolve(body({ items: [], total: 0 }));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function LocationProbe() {
  return <span data-testid="location">{useLocation().pathname}</span>;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={['/agents/new']}>
          <HeaderHarness>
            <LocationProbe />
            <Routes>
              <Route path="/agents/new" element={<AgentNewPage />} />
              <Route path="/agents/:id" element={<p>Detail page</p>} />
            </Routes>
          </HeaderHarness>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const nameField = () => screen.getByLabelText('Name');
const createButton = () => screen.getByRole('button', { name: /Create agent|Creating/ });

async function postBody(fetchMock: ReturnType<typeof stubApi>) {
  const call = await vi.waitFor(() => {
    const found = fetchMock.mock.calls.find(([, init]) => (init as RequestInit)?.method === 'POST');
    expect(found).toBeTruthy();
    return found!;
  });
  expect(String(call[0])).toBe('/api/agents');
  return JSON.parse(String((call[1] as RequestInit).body));
}

afterEach(() => vi.unstubAllGlobals());

describe('AgentNewPage', () => {
  /* The whole point of the page: it is the detail page's form, not a two-field
     stub. If `AgentConfigSections` ever stops rendering without an `agent`,
     this is what says so. */
  it('renders the full agent form with no record loaded', async () => {
    stubApi();
    mount();

    expect(await screen.findByRole('heading', { name: 'New agent' })).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Instructions (System Prompt)' })).toBeTruthy();
    expect(screen.getByRole('heading', { name: /^Tools/ })).toBeTruthy();
    expect(screen.getByRole('heading', { name: /^Skills/ })).toBeTruthy();
    expect(screen.getByRole('heading', { name: /^Knowledge/ })).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Voice & rules' })).toBeTruthy();
  });

  /* The page is two columns because the page it becomes is two columns. It
     rendered a 760px form against a blank half-wrapper until this landed, which
     reads as a page that failed to load — and made the layout jump on Create. */
  it('carries the detail page’s rail, every widget in its empty state', async () => {
    stubApi();
    mount();

    expect(await screen.findByRole('heading', { name: 'Activity' })).toBeTruthy();
    /* Level 3 = the rail widget. The config column has a "Model" `<h2>` of its
       own since phase E moved that section to the top, and this case is about
       the rail. */
    expect(screen.getByRole('heading', { level: 3, name: 'Model' })).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Tokens per turn' })).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Used by' })).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Version history' })).toBeTruthy();

    // Nothing measured is an empty state, never a zero that reads as one.
    expect(screen.getAllByText('Nothing has run yet').length).toBe(2);
    expect(screen.getByText('Not used by any workflow yet')).toBeTruthy();
  });

  /* `disabled`, not absent — a primary that materialises once you type is a
     primary you cannot find before you type. */
  it('disables Create until the agent has a name', async () => {
    stubApi();
    mount();

    expect(await screen.findByRole('button', { name: 'Create agent' })).toBeDisabled();
    fireEvent.change(nameField(), { target: { value: 'Returns Helper' } });
    expect(createButton()).toBeEnabled();
  });

  it('posts the form and lands on the new agent’s detail page', async () => {
    const fetchMock = stubApi();
    mount();

    fireEvent.change(await screen.findByLabelText('Name'), {
      target: { value: 'Returns Helper' },
    });
    fireEvent.click(createButton());

    expect(await postBody(fetchMock)).toMatchObject({
      name: 'Returns Helper',
      memory_mode: 'long_term',
      policy_ids: [],
      tool_ids: [],
      skill_version_ids: [],
      knowledge_base_ids: [],
    });
    expect(await screen.findByText('Detail page')).toBeTruthy();
    expect(screen.getByTestId('location')).toHaveTextContent('/agents/new1');
  });

  /* The server fills in its own default instructions only for an **absent**
     field. Posting `''` would write an agent with no system prompt — which the
     old inline form's `|| undefined` was guarding against, and this keeps. */
  it('omits blank instructions rather than posting an empty string', async () => {
    const fetchMock = stubApi();
    mount();

    fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Bare' } });
    fireEvent.click(createButton());

    expect(await postBody(fetchMock)).not.toHaveProperty('instructions');
  });

  it('keeps you on the form and shows the reason when the create fails', async () => {
    // The real envelope `api()` unwraps — `{ error: { code, message } }`.
    stubApi(() =>
      body({ error: { code: 'conflict', message: 'An agent named “Bare” already exists.' } }, 409),
    );
    mount();

    fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Bare' } });
    fireEvent.click(createButton());

    expect(await screen.findByText(/already exists/)).toBeTruthy();
    expect(screen.getByTestId('location')).toHaveTextContent('/agents/new');
  });

  /* The shell bar carries the breadcrumb, not a second `<h1>` — `detail-shell-header`
     in `page-conformance.test.ts` enforces the `back:`, and this is what proves
     the page it produces has exactly one heading at level 1. Only the parent
     crumb is a link; `New Agent` is the page you are on, so it is plain text. */
  it('has one h1 and a breadcrumb back to the listing', async () => {
    stubApi();
    mount();

    await screen.findByRole('heading', { name: 'New agent' });
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
    expect(screen.getByRole('link', { name: 'Agents' })).toHaveAttribute('href', '/agents');
    expect(screen.getByText('New Agent').closest('a')).toBeNull();
  });
});
