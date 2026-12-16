import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { beforeAll, describe, expect, it, vi } from 'vitest';

// Radix Select scrolls the highlighted item into view on open; jsdom has no
// layout, so stub it (standard Radix-in-jsdom shim).
beforeAll(() => {
  window.HTMLElement.prototype.scrollIntoView = vi.fn();
});

import type { StudioFlowSummary } from '../../lib/api/flows';
import { CrewReferenceControl, isRunnableCrew } from './CrewReferenceControl';

const flow = (overrides: Partial<StudioFlowSummary> & { id: string; name: string }): StudioFlowSummary => ({
  flow_type: 'crew',
  step_count: 0,
  published_version: 1,
  is_active: true,
  publish_status: 'idle',
  has_subworkflow_trigger: false,
  sub_workflow_ids: [],
  folder_id: null,
  description: null,
  tags: [],
  managed_by: null,
  created_at: '2026-07-29T10:00:00',
  updated_at: '2026-07-29T10:00:00',
  ...overrides,
});

const FLOWS: StudioFlowSummary[] = [
  flow({ id: 'crew-live', name: 'Support Assistant' }),
  flow({ id: 'crew-draft', name: 'Refunds', published_version: 0 }),
  flow({ id: 'pipe-1', name: 'Nightly digest', flow_type: 'pipeline' }),
];

function setup(options: { value?: unknown; flows?: StudioFlowSummary[] } = {}) {
  const onChange = vi.fn();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  vi.stubGlobal(
    'fetch',
    vi.fn().mockImplementation(() =>
      Promise.resolve(
        new Response(JSON.stringify({ items: options.flows ?? FLOWS }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      ),
    ),
  );
  const result = render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <CrewReferenceControl value={options.value ?? ''} onChange={onChange} />
      </QueryClientProvider>
    </MemoryRouter>,
  );
  return { ...result, onChange };
}

async function openMenu() {
  const trigger = await screen.findByRole('combobox', { name: 'Crew' });
  await waitFor(() => expect(trigger).toBeEnabled());
  fireEvent.keyDown(trigger, { key: 'ArrowDown' });
  return trigger;
}

describe('isRunnableCrew', () => {
  it('is a published crew — exactly what `resolve_published` will find', () => {
    expect(isRunnableCrew(FLOWS[0])).toBe(true);
    expect(isRunnableCrew(FLOWS[1])).toBe(false); // crew, never published
    expect(isRunnableCrew(FLOWS[2])).toBe(false); // published, but a pipeline
  });
});

describe('CrewReferenceControl', () => {
  it('offers the workspace crews and never the pipelines', async () => {
    setup();
    await openMenu();
    expect(await screen.findByRole('option', { name: 'Support Assistant' })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: 'Nightly digest' })).not.toBeInTheDocument();
  });

  it('lists an unpublished crew disabled, with the reason', async () => {
    // Hiding it would leave the author wondering where their crew went; this
    // tells them what to do about it.
    setup();
    await openMenu();
    const draft = await screen.findByRole('option', { name: /Refunds — publish first/ });
    expect(draft).toHaveAttribute('aria-disabled', 'true');
  });

  it('commits the flow id on change — the stored value is unchanged by the picker', async () => {
    const { onChange } = setup();
    await openMenu();
    fireEvent.click(await screen.findByRole('option', { name: 'Support Assistant' }));
    await waitFor(() => expect(onChange).toHaveBeenCalledWith('crew-live'));
  });

  it('keeps an id whose crew is gone, and says so', async () => {
    // Silently clearing would destroy the author's only record of what this
    // step pointed at; the repair is theirs to make.
    setup({ value: 'crew-deleted' });
    expect(await screen.findByText(/no longer exists \(crew-deleted\)/)).toBeInTheDocument();
  });

  it('says how to fix an empty picker when no crew is publishable', async () => {
    setup({ flows: [FLOWS[1], FLOWS[2]] });
    expect(await screen.findByText('Publish a crew to use it here.')).toBeInTheDocument();
  });

  it('says nothing about emptiness while the list is still loading', async () => {
    setup();
    expect(screen.queryByText('Publish a crew to use it here.')).not.toBeInTheDocument();
  });

  it('lists a selected draft crew in the trigger and says what it needs', async () => {
    setup({ value: 'crew-draft' });
    expect(await screen.findByText('Publish Refunds to run it here.')).toBeInTheDocument();
    expect(screen.queryByText(/no longer exists/)).not.toBeInTheDocument();
  });
});

describe('CrewReferenceControl "＋ New crew…"', () => {
  const json = (body: unknown, status = 200) =>
    Promise.resolve(
      new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

  function setupCreate(createStatus = 201) {
    const onChange = vi.fn();
    const tab = { location: { href: '' }, close: vi.fn() };
    vi.stubGlobal('open', vi.fn(() => tab));
    const fetchMock = vi.fn((url: string, init?: RequestInit) => {
      if (url.startsWith('/api/node-types')) return json({ items: [] });
      if (url.startsWith('/api/flows') && init?.method === 'POST') {
        return createStatus === 201
          ? json(flow({ id: 'crew-new', name: 'New crew', published_version: 0 }), 201)
          : json({ code: 'internal', message: 'boom' }, createStatus);
      }
      return json({ items: FLOWS });
    });
    vi.stubGlobal('fetch', fetchMock);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <MemoryRouter>
        <QueryClientProvider client={client}>
          <CrewReferenceControl value="" onChange={onChange} />
        </QueryClientProvider>
      </MemoryRouter>,
    );
    return { onChange, tab, fetchMock };
  }

  it('creates an AI-crew workflow, selects it and opens it in a new tab', async () => {
    const { onChange, tab, fetchMock } = setupCreate();
    await openMenu();
    const item = await screen.findByRole('option', { name: '＋ New crew…' });
    await waitFor(() => expect(item).not.toHaveAttribute('aria-disabled'));
    fireEvent.click(item);

    // The tab opens on the click, before the request — after an await the
    // browser would block it as a popup.
    expect(window.open).toHaveBeenCalledWith('', '_blank');
    await waitFor(() => expect(onChange).toHaveBeenCalledWith('crew-new'));
    expect(tab.location.href).toMatch(/\/flows\/crew-new\/edit$/);

    const post = fetchMock.mock.calls.find(([, init]) => init?.method === 'POST');
    expect(JSON.parse(String(post?.[1]?.body))).toMatchObject({
      name: 'New crew',
      flow_type: 'crew',
    });
  });

  it('closes the blank tab and says so when the create fails', async () => {
    const { onChange, tab } = setupCreate(500);
    await openMenu();
    const item = await screen.findByRole('option', { name: '＋ New crew…' });
    await waitFor(() => expect(item).not.toHaveAttribute('aria-disabled'));
    fireEvent.click(item);

    expect(await screen.findByText('Couldn’t create the crew. Try again.')).toBeInTheDocument();
    expect(tab.close).toHaveBeenCalled();
    expect(onChange).not.toHaveBeenCalled();
  });
});
