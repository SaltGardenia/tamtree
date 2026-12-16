import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { StudioFlowSummary } from '../../lib/api/flows';
import type { Widget } from '../../lib/api/widgets';
import { WidgetsPage } from './WidgetsPage';
import { flow, json, stubRadixJsdom, widget } from './widget-fixtures';

function stubApi(opts: { widgets?: Widget[]; flows?: StudioFlowSummary[] } = {}) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes('/api/flows')) return json({ items: opts.flows ?? [flow()] });
    if (url.includes('/api/widgets')) return json(opts.widgets ?? []);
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
      <MemoryRouter initialEntries={['/widgets']}>
        <LocationProbe />
        <Routes>
          <Route path="/widgets" element={<WidgetsPage />} />
          <Route path="/widgets/new" element={<p>Create page</p>} />
          <Route path="/widgets/:id" element={<p>Detail page</p>} />
          <Route path="/flows" element={<p>Workflows</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const at = () => screen.getByTestId('location').textContent;

beforeEach(stubRadixJsdom);
afterEach(() => vi.unstubAllGlobals());

describe('WidgetsPage', () => {
  /* The header flip, at runtime. The source rule in `page-conformance.test.ts`
     says this page renders its own `PageHeader` and never calls `usePageHeader`;
     this says what that buys — the shell bar is left showing a breadcrumb, so
     there is exactly one `<h1>` on screen rather than two saying the same thing. */
  it('renders exactly one <h1> — the shell bar keeps its breadcrumb', async () => {
    stubApi({ widgets: [widget()] });
    mount();
    await screen.findByText('Support chat');
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });

  it('lists widgets', async () => {
    stubApi({ widgets: [widget()] });
    mount();
    expect(await screen.findByText('Support chat')).toBeInTheDocument();
    expect(screen.getByText('Active')).toBeInTheDocument();
    expect(screen.getByText('1 site')).toBeInTheDocument();
  });

  /* The whole point of the change: the builder is a route now, not a state
     this page swaps itself into. Both doors have to reach it. */
  it('sends the primary to /widgets/new rather than opening a form in place', async () => {
    stubApi({ widgets: [widget()] });
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'New widget' }));
    expect(at()).toBe('/widgets/new');
  });

  it('sends the empty-state CTA to /widgets/new', async () => {
    stubApi({ widgets: [] });
    mount();
    expect(await screen.findByText('No widgets yet')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Create your first widget' }));
    expect(at()).toBe('/widgets/new');
  });

  it('opens a row on its own page', async () => {
    stubApi({ widgets: [widget()] });
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Edit & embed Support chat' }));
    expect(at()).toBe('/widgets/0198-widget');
  });

  it('opens a row on its own page when the row itself is clicked', async () => {
    stubApi({ widgets: [widget()] });
    mount();
    fireEvent.click(await screen.findByText('Support chat'));
    expect(at()).toBe('/widgets/0198-widget');
  });

  it('guides the user to build a crew when none exists', async () => {
    stubApi({ widgets: [], flows: [flow({ flow_type: 'pipeline' })] });
    mount();
    expect(await screen.findByText('You need a crew workflow first')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'New widget' })).toBeDisabled();
  });
});
