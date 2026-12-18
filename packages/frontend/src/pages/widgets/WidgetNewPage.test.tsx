import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';
import type { StudioFlowSummary } from '../../lib/api/flows';
import { HeaderHarness } from '../../test/header-harness';
import { WidgetNewPage } from './WidgetNewPage';
import { flow, json, stubRadixJsdom, widget } from './widget-fixtures';

function stubApi(opts: { flows?: StudioFlowSummary[] } = {}) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === 'POST' && url === '/api/widgets') return json(widget({ id: 'w-new' }));
    if (url.includes('/api/flows')) return json({ items: opts.flows ?? [flow()] });
    return json({});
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
        <MemoryRouter initialEntries={['/widgets/new']}>
          <HeaderHarness>
            <LocationProbe />
            <Routes>
              <Route path="/widgets/new" element={<WidgetNewPage />} />
              <Route path="/widgets/:id" element={<p>Detail page</p>} />
            </Routes>
          </HeaderHarness>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const at = () => screen.getByTestId('location').textContent;
const createButton = () => screen.getByRole('button', { name: /Create widget|Creating/ });

beforeEach(stubRadixJsdom);
afterEach(() => vi.unstubAllGlobals());

describe('WidgetNewPage', () => {
  /* The point of the page: it is the detail page's whole form, not the
     two-field stub the listing used to swap itself for. */
  it('renders the full builder before anything is saved', async () => {
    stubApi();
    mount();

    expect(await screen.findByRole('heading', { name: 'New widget' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Identity' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Appearance' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Access' })).toBeInTheDocument();
    expect(screen.getByLabelText('Name')).toBeInTheDocument();
    expect(screen.getByLabelText('Allowed origins')).toBeInTheDocument();
  });

  /* The transparency toggle, unblocked by a reader landing for
     it. Defaults to Minimal — every existing widget is unaffected until a
     builder deliberately opts in. */
  it('offers the transparency toggle, defaulted to Minimal, and posts the chosen tier', async () => {
    const fetchMock = stubApi();
    mount();
    await screen.findByLabelText('Name');

    expect(screen.getByText('Transparency')).toBeInTheDocument();
    const minimal = screen.getByRole('radio', { name: /Minimal/ });
    const grounded = screen.getByRole('radio', { name: /Grounded/ });
    expect(minimal).toHaveAttribute('aria-checked', 'true');
    expect(grounded).toHaveAttribute('aria-checked', 'false');

    fireEvent.click(grounded);
    expect(grounded).toHaveAttribute('aria-checked', 'true');

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Sales' } });
    fireEvent.click(screen.getByLabelText('Crew workflow'));
    fireEvent.click(await screen.findByRole('option', { name: 'Support crew' }));
    fireEvent.click(createButton());

    const call = await vi.waitFor(() => {
      const found = fetchMock.mock.calls.find(
        ([, init]) => (init as RequestInit)?.method === 'POST',
      );
      expect(found).toBeTruthy();
      return found!;
    });
    const posted = JSON.parse(String((call[1] as RequestInit).body));
    expect(posted.config.transparency).toBe('grounded');
  });

  /* Zone 1 + `detail-shell-header`: the shell bar is a breadcrumb, so the
     page's own hero title is the only <h1>. */
  it('renders exactly one <h1>, with the shell bar as a breadcrumb', async () => {
    stubApi();
    mount();
    await screen.findByRole('heading', { name: 'New widget' });
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
    expect(screen.getByRole('link', { name: 'Widgets' })).toHaveAttribute('href', '/widgets');
  });

  it('keeps the primary on screen but disabled until a name and a crew are chosen', async () => {
    stubApi();
    mount();
    await screen.findByLabelText('Name');
    expect(createButton()).toBeDisabled();

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Sales' } });
    // Named, but still no crew to run on.
    expect(createButton()).toBeDisabled();
  });

  /* The rail is the detail page's rail, empty — not a missing second column
     and not a fabricated zero. */
  it('renders the detail rail in its empty state, with a live preview', async () => {
    stubApi();
    mount();
    await screen.findByLabelText('Name');

    expect(screen.getByRole('heading', { name: 'Preview' })).toBeInTheDocument();
    expect(screen.getByText('Create the widget to get its snippet')).toBeInTheDocument();
    expect(screen.getByText('Nothing saved yet')).toBeInTheDocument();

    // The preview renders the form, so it moves as you type.
    fireEvent.change(screen.getByLabelText('Header title'), { target: { value: 'Ask us' } });
    expect(screen.getByText('Ask us')).toBeInTheDocument();
  });

  it('posts the whole form and lands on the new widget’s own page', async () => {
    const fetchMock = stubApi();
    mount();
    await screen.findByLabelText('Name');

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Sales' } });
    fireEvent.change(screen.getByLabelText('Allowed origins'), {
      target: { value: 'https://a.example\nhttps://b.example' },
    });
    // The crew Select is Radix; drive the create through its option list.
    fireEvent.click(screen.getByLabelText('Crew workflow'));
    fireEvent.click(await screen.findByRole('option', { name: 'Support crew' }));

    fireEvent.click(createButton());

    const call = await vi.waitFor(() => {
      const found = fetchMock.mock.calls.find(
        ([, init]) => (init as RequestInit)?.method === 'POST',
      );
      expect(found).toBeTruthy();
      return found!;
    });
    const posted = JSON.parse(String((call[1] as RequestInit).body));
    expect(posted.name).toBe('Sales');
    expect(posted.flow_id).toBe('flow-crew');
    expect(posted.allowed_origins).toEqual(['https://a.example', 'https://b.example']);
    // Empty means "workspace default", and null is how the API spells that.
    expect(posted.rate_limit_rpm).toBeNull();

    expect(await screen.findByText('Detail page')).toBeInTheDocument();
    expect(at()).toBe('/widgets/w-new');
  });

  it('sends you to build a crew instead of offering a form that can only refuse', async () => {
    stubApi({ flows: [flow({ flow_type: 'pipeline' })] });
    mount();
    expect(await screen.findByText('You need a crew workflow first')).toBeInTheDocument();
    expect(screen.queryByLabelText('Name')).not.toBeInTheDocument();
  });

  it('names the failure rather than showing an empty crew picker', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation((input: RequestInfo | URL) =>
        String(input).includes('/api/flows') ? json({ detail: 'boom' }, 500) : json({}),
      ),
    );
    mount();
    expect(await screen.findByText("Couldn't load your workflows")).toBeInTheDocument();
  });
});
