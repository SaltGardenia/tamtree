import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';
import type { Widget } from '../../lib/api/widgets';
import { HeaderHarness } from '../../test/header-harness';
import { WidgetDetailPage } from './WidgetDetailPage';
import { flow, json, stubRadixJsdom, widget } from './widget-fixtures';

function stubApi(opts: { widget?: Widget; onPatch?: () => ReturnType<typeof json> } = {}) {
  const record = opts.widget ?? widget();
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === 'PATCH') return opts.onPatch ? opts.onPatch() : json(record);
    if (init?.method === 'DELETE') return json(null, 204);
    if (url.includes('/api/flows')) return json({ items: [flow()] });
    if (url.includes('/api/widgets/')) return json(record);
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
        <MemoryRouter initialEntries={['/widgets/0198-widget']}>
          <HeaderHarness>
            <LocationProbe />
            <Routes>
              <Route path="/widgets/:id" element={<WidgetDetailPage />} />
              <Route path="/widgets" element={<p>Listing</p>} />
            </Routes>
          </HeaderHarness>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const at = () => screen.getByTestId('location').textContent;
const saveButton = () => screen.getByRole('button', { name: /Save changes|Saving/ });

beforeEach(stubRadixJsdom);
afterEach(() => vi.unstubAllGlobals());

describe('WidgetDetailPage', () => {
  it('renders the record’s name as the page’s only <h1>, with a breadcrumb above it', async () => {
    stubApi();
    mount();
    expect(await screen.findByRole('heading', { level: 1, name: /Support chat/ })).toBeTruthy();
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
    expect(screen.getByRole('link', { name: 'Widgets' })).toHaveAttribute('href', '/widgets');
  });

  it('loads the saved widget into the same form the create page renders', async () => {
    stubApi();
    mount();
    expect(await screen.findByLabelText('Name')).toHaveValue('Support chat');
    expect(screen.getByLabelText('Allowed origins')).toHaveValue('https://example.com');
    expect(screen.getByRole('heading', { name: 'Appearance' })).toBeInTheDocument();
  });

  /* `WidgetUpdate` carries no `flow_id`: repointing a live widget at another
     crew would change what every visitor already talking to it is talking to. */
  it('shows the crew read-only, because the API cannot move it', async () => {
    stubApi();
    mount();
    expect(await screen.findByLabelText('Crew workflow')).toBeDisabled();
    expect(screen.getByLabelText('Crew workflow')).toHaveValue('Support crew');
  });

  /* Zone 3 + zone 7: the primary is in the hero and disabled until there is
     something to save; the bar appears only when dirty and holds no second Save. */
  it('keeps Save in the hero, disabled until the form is dirty', async () => {
    stubApi();
    mount();
    await screen.findByLabelText('Name');
    expect(saveButton()).toBeDisabled();
    expect(screen.queryByRole('region', { name: 'Unsaved changes' })).not.toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Support desk' } });
    expect(saveButton()).toBeEnabled();

    const bar = screen.getByRole('region', { name: 'Unsaved changes' });
    expect(within(bar).getByText(/You have unsaved changes/)).toBeInTheDocument();
    expect(within(bar).queryByRole('button', { name: /Save/ })).not.toBeInTheDocument();
    expect(within(bar).getByRole('button', { name: 'Discard' })).toBeInTheDocument();
  });

  it('discards back to the saved record', async () => {
    stubApi();
    mount();
    await screen.findByLabelText('Name');
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Support desk' } });
    fireEvent.click(screen.getByRole('button', { name: 'Discard' }));
    expect(screen.getByLabelText('Name')).toHaveValue('Support chat');
    expect(saveButton()).toBeDisabled();
  });

  it('PATCHes the edited form and leaves the page clean', async () => {
    const saved = widget({ name: 'Support desk', is_active: false });
    const fetchMock = stubApi({ onPatch: () => json(saved) });
    mount();
    await screen.findByLabelText('Name');

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Support desk' } });
    fireEvent.click(screen.getByLabelText('Answer visitors'));
    fireEvent.click(saveButton());

    const call = await vi.waitFor(() => {
      const found = fetchMock.mock.calls.find(
        ([, init]) => (init as RequestInit)?.method === 'PATCH',
      );
      expect(found).toBeTruthy();
      return found!;
    });
    expect(String(call[0])).toBe('/api/widgets/0198-widget');
    const patched = JSON.parse(String((call[1] as RequestInit).body));
    expect(patched.name).toBe('Support desk');
    expect(patched.is_active).toBe(false);

    // Re-seeded from the response, so the form is no longer dirty.
    expect(await vi.waitFor(() => saveButton())).toBeDisabled();
  });

  it('marks a rate limit that is not a whole number and blocks the save', async () => {
    stubApi();
    mount();
    await screen.findByLabelText('Name');
    fireEvent.change(screen.getByLabelText(/Rate limit/), { target: { value: '2.5' } });
    expect(screen.getByText('A whole number of messages, 1 or more.')).toBeInTheDocument();
    expect(saveButton()).toBeDisabled();
  });

  it('shows the embed snippet and switches variants', async () => {
    stubApi();
    mount();
    const rail = (await screen.findByRole('heading', { name: 'Embed snippet' })).closest('section')!;
    expect(within(rail).getByText(/widget\.js/)).toBeInTheDocument();

    fireEvent.click(within(rail).getByRole('button', { name: 'iframe' }));
    expect(within(rail).getByText(/\/widget\/0198-widget\/embed/)).toBeInTheDocument();
  });

  /* Destructive actions live behind the overflow and a confirm, never bare in
     the hero. */
  it('deletes from the overflow menu, behind a confirm, and returns to the listing', async () => {
    const fetchMock = stubApi();
    mount();
    await screen.findByLabelText('Name');

    // Radix opens its menu on pointerdown, not on click.
    fireEvent.pointerDown(screen.getByRole('button', { name: 'More actions for Support chat' }), {
      button: 0,
      pointerType: 'mouse',
    });
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Delete' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Delete' }));

    await vi.waitFor(() => {
      expect(
        fetchMock.mock.calls.some(([, init]) => (init as RequestInit)?.method === 'DELETE'),
      ).toBe(true);
    });
    expect(await screen.findByText('Listing')).toBeInTheDocument();
    expect(at()).toBe('/widgets');
  });

  it('offers a retry rather than an empty form when the record will not load', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation((input: RequestInfo | URL) =>
        String(input).includes('/api/widgets/') ? json({ detail: 'nope' }, 404) : json({ items: [] }),
      ),
    );
    mount();
    expect(await screen.findByText("Couldn't load this widget.")).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
  });
});
