/**
 * The catalog entry lands somewhere when a card's title is clicked. No
 * form here — the record isn't owned by this workspace until it's installed
 * — so the coverage is what renders, not what saves.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../components/ui';
import type { TemplateDetail } from '../lib/api/templates';
import { HeaderHarness } from '../test/header-harness';
import { TemplateDetailPage } from './TemplateDetailPage';

const entry = (overrides: Partial<TemplateDetail> = {}): TemplateDetail => ({
  id: 'official/support-crew',
  name: 'support-crew',
  version: '1.2.0',
  title: 'Support Crew',
  description: 'A crew that triages incoming support tickets and drafts replies.',
  summary: 'Triage and draft replies to support tickets.',
  category: 'customer-support',
  integrations: ['Zendesk', 'Slack'],
  primitives: ['crew'],
  tags: ['support', 'triage'],
  author: { name: 'Tamtree', url: 'https://tamtree.example' },
  license: 'MIT',
  homepage: 'https://tamtree.example/support-crew',
  trust: 'official',
  requires: {
    credentials: [{ slot: 'zendesk', type: 'api_key' }],
    models: [],
    plugins: [],
    mcp: [],
    knowledge: [],
  },
  readiness: 'needs-setup',
  missing: [{ kind: 'credentials', detail: 'Connect a Zendesk credential' }],
  shape: null,
  setup_minutes: 5,
  package_url: 'https://example.com/support-crew.zip',
  stats: null,
  resources: [
    { kind: 'crew', name: 'support-crew', display_name: 'Support Crew' },
    { kind: 'policy', name: 'triage-policy', display_name: 'Triage policy' },
  ],
  readme: 'Install this to triage tickets automatically.',
  ...overrides,
});

function stubApi(record: TemplateDetail | null = entry()) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
    const url = String(input);
    const json = (payload: unknown, status = 200) =>
      Promise.resolve(
        new Response(JSON.stringify(payload), {
          status,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    if (url.includes('/api/templates/inspect')) {
      return json({
        name: 'support-crew',
        version: '1.2.0',
        description: 'A crew that triages incoming support tickets and drafts replies.',
        resources: [],
        credentials: [],
        models: [],
        plugins: [],
        security: {
          skills_scanned_async: [],
          code_nodes: [],
          tools_expected: [],
          policies_installed_as_advisory: [],
        },
      });
    }
    if (url.includes('/api/templates/official/support-crew')) {
      return record
        ? json(record)
        : json({ error: { code: 'not_found', message: 'No such template.' } }, 404);
    }
    return json({ items: [] });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={['/templates/official/support-crew']}>
          <HeaderHarness>
            <Routes>
              <Route path="/templates" element={<p>Listing</p>} />
              <Route path="/templates/:source/:name" element={<TemplateDetailPage />} />
            </Routes>
          </HeaderHarness>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

beforeAll(() => {
  Element.prototype.hasPointerCapture = () => false;
  Element.prototype.releasePointerCapture = () => {};
  Element.prototype.scrollIntoView = () => {};
});

afterEach(() => vi.unstubAllGlobals());

describe('TemplateDetailPage', () => {
  it('renders the template title as the only <h1>, with readiness and category in the eyebrow', async () => {
    stubApi();
    mount();
    const heading = await screen.findByRole('heading', { level: 1 });
    expect(heading.textContent).toContain('Support Crew');
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
    // The sticky hero renders both its full and condensed eyebrow in the DOM
    // (the narrowing hides one via CSS, per the detail-page skill), so both
    // facts appear at least once rather than exactly once.
    expect(screen.getAllByText('Needs setup').length).toBeGreaterThan(0);
    expect(screen.getAllByText('Customer support').length).toBeGreaterThan(0);
  });

  it('shows what it needs and what it installs in the rail', async () => {
    stubApi();
    mount();
    await screen.findByRole('heading', { level: 1 });
    expect(screen.getByText('Credentials')).toBeTruthy();
    const resource = (kind: string, name: string) =>
      screen.getByText((_, node) => node?.textContent === `${kind}: ${name}` && node.tagName === 'DIV');
    expect(resource('crew', 'Support Crew')).toBeTruthy();
    expect(resource('policy', 'Triage policy')).toBeTruthy();
  });

  it('shows an empty requirements widget when nothing is required', async () => {
    stubApi(
      entry({
        readiness: 'ready',
        missing: [],
        requires: { credentials: [], models: [], plugins: [], mcp: [], knowledge: [] },
      }),
    );
    mount();
    await screen.findByRole('heading', { level: 1 });
    expect(screen.getByText('Nothing required — installs cleanly')).toBeTruthy();
  });

  it('opens the import wizard from the hero Install action', async () => {
    const fetchMock = stubApi();
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Install' }));
    await vi.waitFor(() => {
      expect(
        fetchMock.mock.calls.some(([input]) => String(input).includes('/api/templates/inspect')),
      ).toBe(true);
    });
  });

  it('says so plainly when the template no longer exists', async () => {
    stubApi(null);
    mount();
    expect(await screen.findByText('This template no longer exists.')).toBeTruthy();
  });
});
