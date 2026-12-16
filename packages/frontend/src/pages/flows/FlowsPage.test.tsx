import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';

import { MemoryRouter } from 'react-router';
import { HeaderHarness } from '../../test/header-harness';
import { withPermissions } from '../../test/permissions';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { NodeManifest, PortSpec } from '../../editor/types';
import {
  crewStarterDefinition,
  nextFreeName,
  pipelineStarterDefinition,
  starterDefinitionFor,
} from './FlowsPage';

function port(name: string, type: PortSpec['type']): PortSpec {
  return { name, type, required: false, max_connections: null };
}

function manifest(overrides: Partial<NodeManifest> & { name: string }): NodeManifest {
  return {
    display_name: overrides.name,
    description: '',
    category: 'Core',
    kind: 'action',
    inputs: [port('main', 'main')],
    outputs: [port('main', 'main')],
    params: [],
    ...overrides,
  };
}

const manifests = new Map<string, NodeManifest>(
  [
    manifest({ name: 'tamtree.manual_trigger', kind: 'trigger', inputs: [] }),
    manifest({ name: 'tamtree.agent', kind: 'ai_root', category: 'AI' }),
  ].map((entry) => [entry.name, entry]),
);

describe('FlowsPage starters', () => {
  it('builds a pipeline draft with a manual trigger', () => {
    const definition = pipelineStarterDefinition(manifests);
    expect(definition.flow_type).toBe('pipeline');
    expect(definition.nodes).toHaveLength(1);
    expect(definition.nodes[0]?.type).toBe('tamtree.manual_trigger');
  });

  it('builds a crew draft with an Agent root and no trigger', () => {
    const definition = crewStarterDefinition(manifests);
    expect(definition.flow_type).toBe('crew');
    expect(definition.nodes).toHaveLength(1);
    expect(definition.nodes[0]?.type).toBe('tamtree.agent');
  });

  it('routes starterDefinitionFor by workflow kind', () => {
    expect(starterDefinitionFor('pipeline', manifests).flow_type).toBe('pipeline');
    expect(starterDefinitionFor('crew', manifests).flow_type).toBe('crew');
  });
});

/** `taken`: names the workspace already has — a POST of one is refused 409,
 *  as the server's unique-name constraint does. */
function stubFlowsApi(taken: string[] = []) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith('/api/node-types')) {
      return Promise.resolve(
        new Response(JSON.stringify({ items: [...manifests.values()] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    }
    if (url.split('?')[0].endsWith('/api/flows') && (!init?.method || init.method === 'GET')) {
      return Promise.resolve(
        new Response(
          JSON.stringify({
            items: taken.map((name, index) => ({
              id: `flow-${index}`,
              name,
              flow_type: 'pipeline',
              definition: { flow_type: 'pipeline', nodes: [], connections: [] },
              published_version: 0,
              is_active: false,
              publish_status: 'idle',
              folder_id: null,
              description: null,
              tags: [],
              created_at: '2026-07-07T10:00:00',
              updated_at: '2026-07-07T10:00:00',
            })),
            next_cursor: null,
          }),
          {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    }
    if (url.split('?')[0].endsWith('/api/flows') && init?.method === 'POST') {
      const body = JSON.parse(String(init.body)) as {
        name: string;
        flow_type: string;
        definition: { flow_type: string };
      };
      if (taken.includes(body.name)) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              error: {
                code: 'conflict',
                message: `a workflow named '${body.name}' already exists in this workspace`,
              },
            }),
            { status: 409, headers: { 'Content-Type': 'application/json' } },
          ),
        );
      }
      return Promise.resolve(
        new Response(
          JSON.stringify({
            id: 'flow-new',
            name: 'Untitled workflow',
            flow_type: body.flow_type,
            definition: body.definition,
            published_version: 0,
            is_active: false,
            publish_status: 'idle',
            created_at: '2026-07-07T10:00:00',
            updated_at: '2026-07-07T10:00:00',
          }),
          { status: 201, headers: { 'Content-Type': 'application/json' } },
        ),
      );
    }
    return Promise.resolve(
      new Response(JSON.stringify({ items: [] }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

/* The listing defaults to the table. Most tests
   here were written against the card grid and check its anatomy, so they
   start from a stored `cards` preference, which is what a user who picked
   cards would have. The default itself is tested on its own below. */
beforeEach(() => {
  vi.restoreAllMocks();
  localStorage.setItem('tamtree.flows.view', 'cards');
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

function openMenu(trigger: HTMLElement) {
  fireEvent.pointerDown(trigger, { button: 0, pointerType: 'mouse' });
}

/** Tag, Type and Status wait behind `+ Filter` (two pinned chips: Project,
 *  Folder), so a test adds the dimension before opening its chip. */
async function addFilter(label: string) {
  openMenu(screen.getByRole('button', { name: /^\+ Filter/ }));
  fireEvent.click(await screen.findByRole('menuitem', { name: label }));
}

function stubOrganizeApi(extraFlows: Record<string, unknown>[] = []) {
  const flowRow = {
    id: 'flow-1',
    name: 'Support triage',
    flow_type: 'pipeline',
    definition: { flow_type: 'pipeline', nodes: [], connections: [] },
    published_version: 1,
    is_active: true,
    publish_status: 'idle',
    folder_id: null,
    description: null,
    tags: [],
    created_at: '2026-07-01T10:00:00',
    updated_at: '2026-07-01T10:00:00',
  };
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' },
    });
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input).split('?')[0];
    if (path.endsWith('/api/node-types')) return Promise.resolve(json({ items: [] }));
    if (path.endsWith('/api/folders'))
      return Promise.resolve(
        json({
          items: [
            {
              id: 'folder-1',
              name: 'Operations',
              parent_id: null,
              project_id: null,
              created_at: '2026-07-01T10:00:00',
              updated_at: '2026-07-01T10:00:00',
            },
          ],
        }),
      );
    if (path.endsWith('/api/tags'))
      return Promise.resolve(
        json({ items: [{ id: 'tag-1', name: 'production', created_at: '2026-07-01T10:00:00' }] }),
      );
    if (path.endsWith('/api/flows/rollup'))
      return Promise.resolve(
        json({
          window_days: Number(new URL(String(input)).searchParams.get('days') ?? 7),
          totals: {
            flows_total: 1 + extraFlows.length,
            added_this_month: 0,
            runs: 0,
            runs_prev: 0,
            avg_run_ms: null,
            spend_usd: 0,
            spend_prev: 0,
          },
          items: [],
        }),
      );
    if (path.endsWith('/api/flows/flow-1/organization') && init?.method === 'PUT')
      return Promise.resolve(
        json({ ...flowRow, folder_id: 'folder-1', tags: [{ id: 'tag-1', name: 'production' }] }),
      );
    if (path.endsWith('/api/flows')) return Promise.resolve(json({ items: [flowRow, ...extraFlows] }));
    return Promise.resolve(json({ items: [] }));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

describe('FlowsPage organize dialog', () => {
  it('files a flow into a folder and toggles a tag via a full-set PUT', async () => {
    const fetchMock = stubOrganizeApi();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { FlowsPage } = await import('./FlowsPage');

    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/flows']}>
          <HeaderHarness>
            <FlowsPage />
          </HeaderHarness>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    openMenu(await screen.findByRole('button', { name: 'Actions for Support triage' }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Organize' }));
    fireEvent.change(await screen.findByLabelText('Folder'), {
      target: { value: 'folder-1' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'production' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => {
      const put = fetchMock.mock.calls.find(
        ([url, init]) =>
          String(url).endsWith('/api/flows/flow-1/organization') &&
          (init as RequestInit | undefined)?.method === 'PUT',
      );
      expect(put).toBeTruthy();
      expect(JSON.parse(String((put![1] as RequestInit).body))).toEqual({
        folder_id: 'folder-1',
        tag_ids: ['tag-1'],
      });
    });
    // the dialog closes on success
    await waitFor(() => expect(screen.queryByText('Organize workflow')).toBeNull());
  });

  it('filters the list by folder — client-side, over the one unfiltered fetch', async () => {
    stubOrganizeApi([
      {
        id: 'flow-2',
        name: 'Unfiled flow',
        flow_type: 'pipeline',
        definition: { flow_type: 'pipeline', nodes: [], connections: [] },
        published_version: 0,
        is_active: false,
        publish_status: 'idle',
        folder_id: null,
        description: null,
        tags: [],
        created_at: '2026-07-01T10:00:00',
        updated_at: '2026-07-01T10:00:00',
      },
      {
        id: 'flow-3',
        name: 'Filed flow',
        flow_type: 'pipeline',
        definition: { flow_type: 'pipeline', nodes: [], connections: [] },
        published_version: 0,
        is_active: false,
        publish_status: 'idle',
        folder_id: 'folder-1',
        description: null,
        tags: [],
        created_at: '2026-07-01T10:00:00',
        updated_at: '2026-07-01T10:00:00',
      },
    ]);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { FlowsPage } = await import('./FlowsPage');

    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/flows']}>
          <HeaderHarness>
            <FlowsPage />
          </HeaderHarness>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await screen.findByText('Unfiled flow');
    expect(screen.getByText('Filed flow')).toBeTruthy();

    openMenu(screen.getByRole('button', { name: /^Folder/ }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Operations' }));

    expect(screen.getByText('Filed flow')).toBeTruthy();
    expect(screen.queryByText('Unfiled flow')).toBeNull();
    // "Support triage" (flow-1) has no folder either, so it's filtered out too.
    expect(screen.queryByText('Support triage')).toBeNull();
  });
});

describe('FlowsPage create dialog', () => {
  it('posts flow_type crew when AI crew is chosen', async () => {
    const fetchMock = stubFlowsApi();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { FlowsPage } = await import('./FlowsPage');

    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/flows']}>
          <HeaderHarness>
            <FlowsPage />
          </HeaderHarness>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'New workflow' })).toBeEnabled();
    });
    fireEvent.click(screen.getByRole('button', { name: 'New workflow' }));
    fireEvent.click(screen.getByRole('button', { name: /AI crew/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Create & open canvas' }));

    await vi.waitFor(() => {
      const post = fetchMock.mock.calls.find(
        ([, init]) => String(init?.method) === 'POST' && String(init?.body).includes('crew'),
      );
      expect(post).toBeTruthy();
    });

    const postCall = fetchMock.mock.calls.find(([, init]) => init?.method === 'POST');
    const body = JSON.parse(String(postCall?.[1]?.body)) as {
      flow_type: string;
      definition: { flow_type: string; nodes: { type: string }[] };
    };
    expect(body.flow_type).toBe('crew');
    expect(body.definition.flow_type).toBe('crew');
    expect(body.definition.nodes[0]?.type).toBe('tamtree.agent');
  });

  // Creation used to hardcode "Untitled workflow" — the
  // dialog now posts a type-based default, or whatever the author typed.
  it('posts the type-based default name when the author leaves it alone', async () => {
    const fetchMock = stubFlowsApi();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { FlowsPage } = await import('./FlowsPage');

    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/flows']}>
          <HeaderHarness>
            <FlowsPage />
          </HeaderHarness>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await waitFor(() => expect(screen.getByRole('button', { name: 'New workflow' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'New workflow' }));
    fireEvent.click(screen.getByRole('button', { name: 'Create & open canvas' }));

    await vi.waitFor(() => {
      const post = fetchMock.mock.calls.find(([, init]) => init?.method === 'POST');
      expect(post).toBeTruthy();
      const body = JSON.parse(String(post![1]?.body)) as { name: string };
      expect(body.name).toBe('New pipeline');
    });
  });

  it('posts a hand-typed name instead of the default', async () => {
    const fetchMock = stubFlowsApi();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { FlowsPage } = await import('./FlowsPage');

    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/flows']}>
          <HeaderHarness>
            <FlowsPage />
          </HeaderHarness>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await waitFor(() => expect(screen.getByRole('button', { name: 'New workflow' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'New workflow' }));
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Support triage' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create & open canvas' }));

    await vi.waitFor(() => {
      const post = fetchMock.mock.calls.find(([, init]) => init?.method === 'POST');
      expect(post).toBeTruthy();
      const body = JSON.parse(String(post![1]?.body)) as { name: string };
      expect(body.name).toBe('Support triage');
    });
  });
});

describe('nextFreeName', () => {
  it('goes one past the highest number used with this base', () => {
    expect(nextFreeName('New pipeline', ['New pipeline'])).toBe('New pipeline 2');
    expect(nextFreeName('New pipeline', ['New pipeline', 'New pipeline 7', 'New pipeline 3'])).toBe(
      'New pipeline 8',
    );
  });

  it('ignores names that only start the same way', () => {
    expect(
      nextFreeName('New pipeline', ['New pipeline', 'New pipeline 9 copy', 'New pipelines 40']),
    ).toBe('New pipeline 2');
  });
});

describe('FlowsPage default name already taken', () => {
  async function renderPage() {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { FlowsPage } = await import('./FlowsPage');
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/flows']}>
          <HeaderHarness>
            <FlowsPage />
          </HeaderHarness>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await waitFor(() => expect(screen.getByRole('button', { name: 'New workflow' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'New workflow' }));
  }
  const postedNames = (fetchMock: ReturnType<typeof vi.fn>) =>
    fetchMock.mock.calls
      .filter(([, init]) => (init as RequestInit | undefined)?.method === 'POST')
      .map(([, init]) => (JSON.parse(String((init as RequestInit).body)) as { name: string }).name);

  it('numbers the untouched default rather than refusing it', async () => {
    const fetchMock = stubFlowsApi(['New pipeline', 'New pipeline 2']);
    await renderPage();
    fireEvent.click(screen.getByRole('button', { name: 'Create & open canvas' }));
    // One refusal, then the next free number read from the workspace's names.
    await vi.waitFor(() =>
      expect(postedNames(fetchMock)).toEqual(['New pipeline', 'New pipeline 3']),
    );
  });

  it('keeps numbering past fifty drafts of the default', async () => {
    const taken = ['New pipeline', ...Array.from({ length: 59 }, (_, i) => `New pipeline ${i + 2}`)];
    const fetchMock = stubFlowsApi(taken);
    await renderPage();
    fireEvent.click(screen.getByRole('button', { name: 'Create & open canvas' }));
    await vi.waitFor(() =>
      expect(postedNames(fetchMock)).toEqual(['New pipeline', 'New pipeline 61']),
    );
  });

  it('still refuses a taken name the author typed', async () => {
    const fetchMock = stubFlowsApi(['Support triage']);
    await renderPage();
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Support triage' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create & open canvas' }));
    expect(await screen.findByText(/already exists in this workspace/)).toBeInTheDocument();
    expect(postedNames(fetchMock)).toEqual(['Support triage']);
  });
});

describe('FlowsPage rename', () => {
  it('renames a flow from the listing row actions', async () => {
    const flowRow = {
      id: 'flow-1',
      name: 'Support triage',
      flow_type: 'pipeline',
      definition: { flow_type: 'pipeline', nodes: [], connections: [] },
      published_version: 1,
      is_active: true,
      publish_status: 'idle',
      folder_id: null,
      description: null,
      tags: [],
      created_at: '2026-07-01T10:00:00',
      updated_at: '2026-07-01T10:00:00',
    };
    const json = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
    const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input).split('?')[0];
      if (path.endsWith('/api/flows/flow-1') && init?.method === 'PUT') {
        const body = JSON.parse(String(init.body)) as { name: string };
        return Promise.resolve(json({ ...flowRow, name: body.name }));
      }
      if (path.endsWith('/api/flows')) return Promise.resolve(json({ items: [flowRow] }));
      return Promise.resolve(json({ items: [] }));
    });
    vi.stubGlobal('fetch', fetchMock);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { FlowsPage } = await import('./FlowsPage');

    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/flows']}>
          <HeaderHarness>
            <FlowsPage />
          </HeaderHarness>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    openMenu(await screen.findByRole('button', { name: 'Actions for Support triage' }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Rename' }));
    const nameField = await screen.findByLabelText('Name');
    fireEvent.change(nameField, { target: { value: 'Shipping desk' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => {
      const put = fetchMock.mock.calls.find(
        ([url, init]) =>
          String(url).endsWith('/api/flows/flow-1') &&
          (init as RequestInit | undefined)?.method === 'PUT',
      );
      expect(put).toBeTruthy();
      expect(JSON.parse(String((put![1] as RequestInit).body))).toEqual({ name: 'Shipping desk' });
    });
    await waitFor(() => expect(screen.queryByText('Rename workflow')).toBeNull());
  });
});

describe('FlowsPage duplicate', () => {
  it('posts to the duplicate endpoint and refetches the flows list', async () => {
    const json = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      });
    const flowRow = {
      id: 'flow-1',
      name: 'Support triage',
      flow_type: 'pipeline',
      definition: { flow_type: 'pipeline', nodes: [], connections: [] },
      published_version: 1,
      is_active: true,
      publish_status: 'idle',
      folder_id: null,
      tags: [],
      created_at: '2026-07-01T10:00:00',
      updated_at: '2026-07-01T10:00:00',
    };
    const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input).split('?')[0];
      if (path.endsWith('/api/flows/flow-1/duplicate') && init?.method === 'POST')
        return Promise.resolve(
          json({ ...flowRow, id: 'flow-2', name: 'Support triage (copy)' }, 201),
        );
      if (path.endsWith('/api/flows')) return Promise.resolve(json({ items: [flowRow] }));
      return Promise.resolve(json({ items: [] }));
    });
    vi.stubGlobal('fetch', fetchMock);

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { FlowsPage } = await import('./FlowsPage');

    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/flows']}>
          <HeaderHarness>
            <FlowsPage />
          </HeaderHarness>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    openMenu(await screen.findByRole('button', { name: 'Actions for Support triage' }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Duplicate' }));

    await waitFor(() => {
      const post = fetchMock.mock.calls.find(
        ([url, init]) =>
          String(url).endsWith('/api/flows/flow-1/duplicate') &&
          (init as RequestInit | undefined)?.method === 'POST',
      );
      expect(post).toBeTruthy();
    });
    // the success handler invalidates ['flows'] → the list is refetched
    await waitFor(() => {
      const listReads = fetchMock.mock.calls.filter(
        ([url, init]) =>
          String(url).split('?')[0].endsWith('/api/flows') &&
          (init as RequestInit | undefined)?.method !== 'POST',
      );
      expect(listReads.length).toBeGreaterThan(1);
    });
  });
});

function stubExportApi(exportResponse: () => Response) {
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' },
    });
  const flowRow = {
    id: 'flow-1',
    name: 'Support triage',
    flow_type: 'pipeline',
    definition: { flow_type: 'pipeline', nodes: [], connections: [] },
    published_version: 1,
    is_active: true,
    publish_status: 'idle',
    folder_id: null,
    tags: [],
    created_at: '2026-07-01T10:00:00',
    updated_at: '2026-07-01T10:00:00',
  };
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
    const path = String(input).split('?')[0];
    if (path.endsWith('/api/flows/flow-1/export')) return Promise.resolve(exportResponse());
    if (path.endsWith('/api/flows')) return Promise.resolve(json({ items: [flowRow] }));
    return Promise.resolve(json({ items: [] }));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

describe('FlowsPage export', () => {
  it('downloads the template zip under the server-chosen filename', async () => {
    // The row action opens the export dialog (version,
    // evaluations); Download is what fetches the zip.
    stubExportApi(
      () =>
        new Response('zipbytes', {
          status: 200,
          headers: {
            'Content-Type': 'application/zip',
            'Content-Disposition': 'attachment; filename="support-triage-template.zip"',
          },
        }),
    );
    // jsdom implements neither object URLs nor anchor-click navigation
    const objectUrls = URL as unknown as {
      createObjectURL?: (blob: Blob) => string;
      revokeObjectURL?: (url: string) => void;
    };
    objectUrls.createObjectURL = vi.fn(() => 'blob:mock');
    objectUrls.revokeObjectURL = vi.fn();
    const downloads: string[] = [];
    const click = vi
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(function (this: HTMLAnchorElement) {
        downloads.push(this.download);
      });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { FlowsPage } = await import('./FlowsPage');

    try {
      render(
        <QueryClientProvider client={client}>
          <MemoryRouter initialEntries={['/flows']}>
            <HeaderHarness>
              <FlowsPage />
            </HeaderHarness>
          </MemoryRouter>
        </QueryClientProvider>,
      );

      openMenu(await screen.findByRole('button', { name: 'Actions for Support triage' }));
      fireEvent.click(await screen.findByRole('menuitem', { name: 'Export' }));
      fireEvent.click(await screen.findByRole('button', { name: 'Download' }));

      await waitFor(() => expect(downloads).toEqual(['support-triage-template.zip']));
      expect(objectUrls.revokeObjectURL).toHaveBeenCalledWith('blob:mock');
      // Closing the dialog and exporting again must not be blocked by a stuck
      // pending state.
      fireEvent.click(await screen.findByRole('button', { name: 'Done' }));
      openMenu(await screen.findByRole('button', { name: 'Actions for Support triage' }));
      fireEvent.click(await screen.findByRole('menuitem', { name: 'Export' }));
      fireEvent.click(await screen.findByRole('button', { name: 'Download' }));
      await waitFor(() => expect(downloads).toHaveLength(2));
    } finally {
      click.mockRestore();
      delete objectUrls.createObjectURL;
      delete objectUrls.revokeObjectURL;
    }
  });

  it('explains a secret-scan refusal in plain language', async () => {
    stubExportApi(
      () =>
        new Response(
          JSON.stringify({
            error: {
              code: 'secret_material_found',
              message: 'the package contains material that looks like secrets',
              detail: ['skills/escalation-basics.yaml'],
            },
          }),
          { status: 422, headers: { 'Content-Type': 'application/json' } },
        ),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { FlowsPage } = await import('./FlowsPage');

    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/flows']}>
          <HeaderHarness>
            <FlowsPage />
          </HeaderHarness>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    openMenu(await screen.findByRole('button', { name: 'Actions for Support triage' }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Export' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Download' }));

    expect(
      await screen.findByText(
        /“Support triage” can't be exported — it contains text that looks like a secret/,
      ),
    ).toBeTruthy();
    expect(screen.getByText(/Found in: skills\/escalation-basics\.yaml/)).toBeTruthy();
  });
});

function flow(overrides: Partial<Record<string, unknown>> & { id: string; name: string }) {
  return {
    flow_type: 'pipeline',
    definition: { flow_type: 'pipeline', nodes: [], connections: [] },
    published_version: 0,
    is_active: false,
    publish_status: 'idle',
    folder_id: null,
    description: null,
    tags: [],
    created_at: '2026-07-01T10:00:00',
    updated_at: '2026-07-01T10:00:00',
    ...overrides,
  };
}

function stubListingApi({
  flows,
  rollup7,
  rollup30,
  tags,
  folders,
  projects,
  role,
}: {
  flows: Record<string, unknown>[];
  rollup7?: { totals: Record<string, unknown>; items: Record<string, unknown>[] };
  rollup30?: { items: Record<string, unknown>[] };
  tags?: Record<string, unknown>[];
  folders?: Record<string, unknown>[];
  projects?: Record<string, unknown>[];
  /** Stubs `/api/auth/me` with that role's permissions. */
  role?: string;
}) {
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' },
    });
  const defaultRollup = {
    totals: {
      flows_total: flows.length,
      added_this_month: 0,
      runs: 0,
      runs_prev: 0,
      avg_run_ms: null,
      spend_usd: 0,
      spend_prev: 0,
    },
    items: [],
  };
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://test');
    const method = init?.method ?? 'GET';
    if (url.pathname.endsWith('/api/auth/me') && role) {
      return Promise.resolve(
        json(withPermissions({ id: 'me', email: 'me@acme.com', name: 'Me', workspace_id: 'ws-1', role })),
      );
    }
    if (method === 'POST' && url.pathname.endsWith('/api/projects')) {
      const body = JSON.parse(String(init?.body)) as { name: string };
      return Promise.resolve(json({ id: 'p-new', name: body.name, description: null }, 201));
    }
    if (method === 'PATCH' || method === 'DELETE') {
      return Promise.resolve(method === 'DELETE' ? new Response(null, { status: 204 }) : json({}));
    }
    if (url.pathname.endsWith('/api/node-types')) return Promise.resolve(json({ items: [] }));
    if (url.pathname.endsWith('/api/folders')) return Promise.resolve(json({ items: folders ?? [] }));
    if (url.pathname.endsWith('/api/projects')) return Promise.resolve(json({ items: projects ?? [] }));
    if (url.pathname.endsWith('/api/tags')) return Promise.resolve(json({ items: tags ?? [] }));
    if (url.pathname.endsWith('/api/flows/rollup')) {
      const days = url.searchParams.get('days');
      const body = days === '30' ? { window_days: 30, ...(rollup30 ?? defaultRollup) } : { window_days: 7, ...(rollup7 ?? defaultRollup) };
      return Promise.resolve(json(body));
    }
    if (url.pathname.endsWith('/api/flows')) return Promise.resolve(json({ items: flows }));
    return Promise.resolve(json({ items: [] }));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mountFlowsPage(url = '/flows') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return import('./FlowsPage').then(({ FlowsPage }) =>
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[url]}>
          <HeaderHarness>
            <FlowsPage />
          </HeaderHarness>
        </MemoryRouter>
      </QueryClientProvider>,
    ),
  );
}

describe('FlowsPage page frame', () => {
  /* The header flip, at runtime. The source rule in `page-conformance.test.ts`
     says this page renders its own `PageHeader` and never calls `usePageHeader`;
     this says what that buys — the shell bar is left showing a breadcrumb, so
     there is exactly one `<h1>` on screen rather than two saying the same thing. */
  it('renders exactly one <h1> — the shell bar keeps its breadcrumb', async () => {
    stubListingApi({ flows: [flow({ id: 'f1', name: 'Support triage' })] });
    await mountFlowsPage();
    await screen.findByText('Support triage');
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });


  it('hands its title to the shell header, not a second h1', async () => {
    stubListingApi({ flows: [flow({ id: 'f1', name: 'Support triage' })] });
    await mountFlowsPage();

    expect(await screen.findByRole('heading', { name: 'Workflows' })).toBeTruthy();
    expect(screen.getByText(/Wire your agents together into one repeatable run/)).toBeTruthy();
  });

  it('shows real stat strip figures from the 7-day rollup, not zeroes', async () => {
    stubListingApi({
      flows: [flow({ id: 'f1', name: 'Support triage' })],
      rollup7: {
        totals: {
          flows_total: 1,
          added_this_month: 1,
          runs: 12,
          runs_prev: 8,
          avg_run_ms: 2400,
          spend_usd: 3.5,
          spend_prev: 1.2,
        },
        items: [],
      },
    });
    await mountFlowsPage();

    expect(await screen.findByText('12')).toBeTruthy();
    expect(screen.getByText('$3.50')).toBeTruthy();
  });

  it('counts top-level workflows, names the median, and gives volume deltas their window', async () => {
    stubListingApi({
      flows: [flow({ id: 'f1', name: 'Support triage' })],
      rollup7: {
        totals: {
          // Nested children are in the rollup's total but are not rows.
          flows_total: 3,
          added_this_month: 1,
          runs: 12,
          runs_prev: 8,
          avg_run_ms: 2400,
          spend_usd: 0,
          spend_prev: 0,
        },
        items: [],
      },
    });
    await mountFlowsPage();

    expect(await screen.findByText('3 incl. nested · 1 new this month')).toBeTruthy();
    expect(screen.getByText('Median run time')).toBeTruthy();
    const runsDelta = screen.getByText('+4 vs prev. 7d');
    expect(runsDelta.parentElement?.className).toContain('text-ink-3');
    // Both spend periods are zero: nothing to compare, so no "$0.00" badge.
    expect(screen.queryByText(/\$0\.00 vs prev/)).toBeNull();
  });

  it('quiets the table: a muted rate under five runs, an icon for status (round 6)', async () => {
    stubListingApi({
      flows: [
        flow({ id: 'f1', name: 'One-off' }),
        flow({ id: 'f2', name: 'Busy one', published_version: 2 }),
        flow({ id: 'f3', name: 'Stuck one', publish_status: 'blocked' }),
      ],
      rollup30: {
        items: [
          { flow_id: 'f1', runs: 1, runs_by_day: [], last_run_at: null, spend_usd: 0, failed_runs: 1 },
          { flow_id: 'f2', runs: 10, runs_by_day: [], last_run_at: null, spend_usd: 0, failed_runs: 5 },
        ],
      },
    });
    await mountFlowsPage();
    await screen.findByText('One-off');
    fireEvent.click(screen.getByRole('radio', { name: 'Table' }));
    await screen.findByRole('table');

    const row = (name: string) => screen.getByText(name).closest('tr') as HTMLElement;
    // Always a percentage; under five runs it is muted, never amber.
    const thin = within(row('One-off')).getByText('0%');
    expect(thin.className).toContain('text-ink-3');
    expect(thin.className).not.toContain('text-warn-ink');
    expect(thin.getAttribute('title')).toBe('0 of 1 runs succeeded — too few for a reliable rate');
    expect(within(row('Busy one')).getByText('50%').className).toContain('text-warn-ink');
    // Round 6: status is an icon beside the kind icon in the Name cell, with
    // the word as its name and tooltip; no Status column.
    expect(screen.queryByRole('columnheader', { name: 'Status' })).toBeNull();
    // A Created column beside Updated.
    expect(screen.getByRole('columnheader', { name: /Created/ })).toBeTruthy();
    const draft = within(row('One-off')).getByRole('img', { name: 'Draft' });
    expect(draft.getAttribute('title')).toBe('Draft');
    expect(draft.textContent).toBe('D');
    expect(within(row('One-off')).queryByText('Draft')).toBeNull();
    const blocked = within(row('Stuck one')).getByRole('img', { name: 'Blocked' });
    expect(blocked.className).toContain('text-danger-ink');
  });

  it('counts tabs over the search, not over every workflow (round 3)', async () => {
    stubListingApi({
      flows: [flow({ id: 'f1', name: 'Support triage' }), flow({ id: 'f2', name: 'Refund crew' })],
    });
    await mountFlowsPage();
    await screen.findByText('Refund crew');
    fireEvent.change(screen.getByLabelText('Search workflows'), { target: { value: 'zzqx' } });
    const all = screen.getByRole('tab', { name: /^All/ });
    expect(within(all).getByText('0')).toBeTruthy();
  });

  it('gives a card time, not repeated marks (round 3)', async () => {
    localStorage.setItem('tamtree.flows.view', 'cards');
    stubListingApi({
      flows: [
        flow({ id: 'f1', name: 'Quiet draft' }),
        flow({ id: 'f2', name: 'Stuck one', publish_status: 'blocked', published_version: 3 }),
      ],
      rollup30: {
        items: [
          { flow_id: 'f1', runs: 0, runs_by_day: [], last_run_at: null, spend_usd: 0, failed_runs: 0 },
        ],
      },
    });
    await mountFlowsPage();
    await screen.findByText('Quiet draft');

    expect(screen.queryByText('v0')).toBeNull();
    expect(screen.getByText('v3')).toBeTruthy();
    // Draft is a word in the footer, not a badge; Blocked keeps its badge.
    expect(screen.getByText('Draft ·')).toBeTruthy();
    expect(await screen.findByText(/No runs in 30d · updated/)).toBeTruthy();
    expect(screen.getByText('Blocked')).toBeTruthy();
    // Every card marks its kind with an icon, crew or not.
    expect(screen.getAllByRole('img', { name: 'Step-by-step workflow' })).toHaveLength(2);
  });

  it('degrades the stat strip to — on a rollup failure without blanking the list', async () => {
    const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://test');
      const json = (body: unknown, status = 200) =>
        Promise.resolve(
          new Response(JSON.stringify(body), {
            status,
            headers: { 'Content-Type': 'application/json' },
          }),
        );
      if (url.pathname.endsWith('/api/flows/rollup')) {
        return Promise.resolve(new Response('nope', { status: 500 }));
      }
      if (url.pathname.endsWith('/api/flows')) {
        return json({ items: [flow({ id: 'f1', name: 'Support triage' })] });
      }
      return json({ items: [] });
    });
    vi.stubGlobal('fetch', fetchMock);
    await mountFlowsPage();

    expect(await screen.findByText('Support triage')).toBeTruthy();
    // The rollup query retries once (about a second), then says so with one Retry.
    expect(
      await screen.findByText('Couldn’t load these numbers.', { exact: false }, { timeout: 3000 }),
    ).toBeTruthy();
    expect(screen.getAllByText('—').length).toBeGreaterThan(0);
    expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy();
  });

  it('searches by name and description', async () => {
    stubListingApi({
      flows: [
        flow({ id: 'f1', name: 'Support triage', description: 'Handles tickets' }),
        flow({ id: 'f2', name: 'Refund crew', description: null }),
      ],
    });
    await mountFlowsPage();

    await screen.findByText('Refund crew');
    fireEvent.change(screen.getByLabelText('Search workflows'), { target: { value: 'ticket' } });

    expect(screen.getByText('Support triage')).toBeTruthy();
    expect(screen.queryByText('Refund crew')).toBeNull();
  });

  it('sorts by spend from the Sort chip', async () => {
    stubListingApi({
      flows: [
        flow({ id: 'f1', name: 'Low spender' }),
        flow({ id: 'f2', name: 'High spender' }),
      ],
      rollup7: {
        totals: {
          flows_total: 2,
          added_this_month: 0,
          runs: 0,
          runs_prev: 0,
          avg_run_ms: null,
          spend_usd: 0,
          spend_prev: 0,
        },
        items: [
          { flow_id: 'f1', runs: 1, runs_by_day: [0, 0, 0, 0, 0, 0, 1], last_run_at: null, spend_usd: 1, failed_runs: 0 },
          { flow_id: 'f2', runs: 1, runs_by_day: [0, 0, 0, 0, 0, 0, 1], last_run_at: null, spend_usd: 9, failed_runs: 0 },
        ],
      },
    });
    await mountFlowsPage();

    await screen.findByText('Low spender');
    openMenu(screen.getByRole('button', { name: /^Sort:/ }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Spend · 7d' }));

    // Cards is the default view: the card title is the stretched `<Link>`.
    const titles = screen.getAllByRole('link', { name: /spender/ });
    expect(titles[0]?.textContent).toBe('High spender');
    expect(titles[1]?.textContent).toBe('Low spender');
  });

  it('sorts the table from its headers, never-run flows last both ways', async () => {
    stubListingApi({
      flows: [
        flow({ id: 'f1', name: 'Few runs' }),
        flow({ id: 'f2', name: 'Never run' }),
        flow({ id: 'f3', name: 'Many runs' }),
      ],
      rollup30: {
        items: [
          { flow_id: 'f1', runs: 2, runs_by_day: [], last_run_at: '2026-11-01T00:00:00Z', spend_usd: 0, failed_runs: 0 },
          { flow_id: 'f3', runs: 40, runs_by_day: [], last_run_at: '2026-11-20T00:00:00Z', spend_usd: 0, failed_runs: 0 },
        ],
      },
    });
    await mountFlowsPage();
    await screen.findByText('Few runs');
    fireEvent.click(screen.getByRole('radio', { name: 'Table' }));
    await screen.findByRole('table');
    const names = () =>
      screen.getAllByRole('row').slice(1).map((row) => within(row).getByText(/runs?$/).textContent);

    fireEvent.click(screen.getByRole('button', { name: 'Sort by Runs · 30d' }));
    expect(names()).toEqual(['Many runs', 'Few runs', 'Never run']);
    expect(screen.getByRole('columnheader', { name: /Runs · 30d/ })).toHaveAttribute('aria-sort', 'descending');
    // The chip names the order the headers picked.
    expect(screen.getByRole('button', { name: /^Sort: Runs · 30d/ })).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Sort by Runs · 30d' }));
    expect(names()).toEqual(['Few runs', 'Many runs', 'Never run']);
    expect(screen.getByRole('columnheader', { name: /Runs · 30d/ })).toHaveAttribute('aria-sort', 'ascending');

    // Name starts A→Z, its natural direction.
    fireEvent.click(screen.getByRole('button', { name: 'Sort by Name' }));
    expect(names()).toEqual(['Few runs', 'Many runs', 'Never run']);
  });

  it('opens with the search, filters and sort a link carries', async () => {
    stubListingApi({
      flows: [
        flow({ id: 'f1', name: 'Refund crew' }),
        flow({ id: 'f2', name: 'Refund bot' }),
        flow({ id: 'f3', name: 'Support triage' }),
      ],
    });
    await mountFlowsPage('/flows?q=refund&sort=-name');
    await screen.findByText('Refund crew');
    expect((screen.getByLabelText('Search workflows') as HTMLInputElement).value).toBe('refund');
    expect(screen.queryByText('Support triage')).toBeNull();
    expect(screen.getByRole('button', { name: /^Sort: Name/ })).toBeTruthy();
    const titles = screen.getAllByText(/^Refund /).map((el) => el.textContent);
    expect(titles.indexOf('Refund crew')).toBeLessThan(titles.indexOf('Refund bot'));
  });

  it('the "Recently run" tab shows only flows the 7-day rollup says have run, with a live count', async () => {
    stubListingApi({
      flows: [flow({ id: 'f1', name: 'Never run' }), flow({ id: 'f2', name: 'Ran recently' })],
      rollup7: {
        totals: {
          flows_total: 2,
          added_this_month: 0,
          runs: 1,
          runs_prev: 0,
          avg_run_ms: null,
          spend_usd: 0,
          spend_prev: 0,
        },
        items: [
          { flow_id: 'f1', runs: 0, runs_by_day: [0, 0, 0, 0, 0, 0, 0], last_run_at: null, spend_usd: 0, failed_runs: 0 },
          {
            flow_id: 'f2',
            runs: 1,
            runs_by_day: [0, 0, 0, 0, 0, 0, 1],
            last_run_at: '2026-08-06T10:00:00',
            spend_usd: 0,
            failed_runs: 0,
          },
        ],
      },
    });
    await mountFlowsPage();

    await screen.findByText('Never run');
    const recentTab = screen.getByRole('tab', { name: /Recently run/ });
    expect(recentTab.textContent).toContain('1');

    fireEvent.mouseDown(recentTab, { button: 0 });
    fireEvent.click(recentTab);

    expect(screen.getByText('Ran recently')).toBeTruthy();
    expect(screen.queryByText('Never run')).toBeNull();
  });

  it('shows a distinct empty-filter state with a Clear filters action that restores the list', async () => {
    stubListingApi({ flows: [flow({ id: 'f1', name: 'Support triage' })] });
    await mountFlowsPage();

    await screen.findByText('Support triage');
    fireEvent.change(screen.getByLabelText('Search workflows'), {
      target: { value: 'nothing matches this' },
    });

    expect(await screen.findByText('No workflows match “nothing matches this”.')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }));

    expect(await screen.findByText('Support triage')).toBeTruthy();
  });

  it('shows the empty-workspace state with a path to create the first workflow', async () => {
    stubListingApi({ flows: [] });
    await mountFlowsPage();

    expect(await screen.findByText('No workflows yet.')).toBeTruthy();
    expect(screen.getByRole('link', { name: /workflow templates/ })).toBeTruthy();
  });

  it('shows skeleton cards while the flows list is still loading', async () => {
    let resolveFlows!: (response: Response) => void;
    const pendingFlows = new Promise<Response>((resolve) => {
      resolveFlows = resolve;
    });
    const json = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      });
    const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://test');
      if (url.pathname.endsWith('/api/node-types')) return Promise.resolve(json({ items: [] }));
      if (url.pathname.endsWith('/api/folders')) return Promise.resolve(json({ items: [] }));
      if (url.pathname.endsWith('/api/tags')) return Promise.resolve(json({ items: [] }));
      if (url.pathname.endsWith('/api/flows/rollup')) {
        const days = url.searchParams.get('days');
        return Promise.resolve(
          json({
            window_days: Number(days ?? 7),
            totals: {
              flows_total: 0,
              added_this_month: 0,
              runs: 0,
              runs_prev: 0,
              avg_run_ms: null,
              spend_usd: 0,
              spend_prev: 0,
            },
            items: [],
          }),
        );
      }
      if (url.pathname.endsWith('/api/flows')) return pendingFlows;
      return Promise.resolve(json({ items: [] }));
    });
    vi.stubGlobal('fetch', fetchMock);

    const { container } = await mountFlowsPage();

    // Still pending: skeleton cards render, never a real flow name.
    expect(container.querySelectorAll('.skeleton').length).toBeGreaterThan(0);
    expect(screen.queryByText('Support triage')).toBeNull();

    resolveFlows(json({ items: [flow({ id: 'f1', name: 'Support triage' })] }));
    expect(await screen.findByText('Support triage')).toBeTruthy();
  });
});

describe('FlowsPage results', () => {
  // The description slot is omitted entirely for a flow
  // with none, rather than filled with "No description yet" filler.
  it('omits the description slot for a flow with none, and omits the sparkline with no runs', async () => {
    stubListingApi({ flows: [flow({ id: 'f1', name: 'Support triage', description: null })] });
    await mountFlowsPage();

    await screen.findByText('Support triage');
    expect(screen.queryByText('No description yet')).toBeNull();
    expect(screen.queryByRole('img', { name: /run.*over the last 7 days/ })).toBeNull();
  });

  it('renders the same flow set under the same filter in both Cards and Table view', async () => {
    stubListingApi({
      flows: [flow({ id: 'f1', name: 'Support triage' }), flow({ id: 'f2', name: 'Refund crew' })],
    });
    await mountFlowsPage();

    await screen.findByText('Support triage');
    expect(screen.getByText('Refund crew')).toBeTruthy();

    fireEvent.click(screen.getByRole('radio', { name: 'Table' }));

    expect(await screen.findByRole('table')).toBeTruthy();
    expect(screen.getByText('Support triage')).toBeTruthy();
    expect(screen.getByText('Refund crew')).toBeTruthy();
  });

  it('table view exposes the actions menu by accessible name, and opening it does not navigate', async () => {
    stubListingApi({ flows: [flow({ id: 'f1', name: 'Support triage' })] });
    await mountFlowsPage();

    await screen.findByText('Support triage');
    fireEvent.click(screen.getByRole('radio', { name: 'Table' }));
    await screen.findByRole('table');

    openMenu(screen.getByRole('button', { name: 'Actions for Support triage' }));
    expect(await screen.findByRole('menuitem', { name: 'Open' })).toBeTruthy();
    // still on /flows — the menu trigger's row click never fired
    expect(screen.getByText('Support triage')).toBeTruthy();
  });

  it('removes a workflow only after confirming', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(true);
    const fetchMock = stubListingApi({ flows: [flow({ id: 'f1', name: 'Support triage' })] });
    await mountFlowsPage();

    openMenu(await screen.findByRole('button', { name: 'Actions for Support triage' }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Remove' }));

    expect(confirmSpy).toHaveBeenCalled();
    await waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([url, init]) =>
          String(url).endsWith('/api/flows/f1') && (init as RequestInit | undefined)?.method === 'DELETE',
      );
      expect(call).toBeTruthy();
    });
    confirmSpy.mockRestore();
  });

  it('does not delete when the confirm is dismissed', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false);
    const fetchMock = stubListingApi({ flows: [flow({ id: 'f1', name: 'Support triage' })] });
    await mountFlowsPage();

    openMenu(await screen.findByRole('button', { name: 'Actions for Support triage' }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Remove' }));

    expect(confirmSpy).toHaveBeenCalled();
    const deleteCall = fetchMock.mock.calls.find(
      ([, init]) => (init as RequestInit | undefined)?.method === 'DELETE',
    );
    expect(deleteCall).toBeUndefined();
    confirmSpy.mockRestore();
  });

  it('persists the Cards/Table choice across a remount', async () => {
    stubListingApi({ flows: [flow({ id: 'f1', name: 'Support triage' })] });
    const { unmount } = await mountFlowsPage();
    await screen.findByText('Support triage');

    fireEvent.click(screen.getByRole('radio', { name: 'Table' }));
    await screen.findByRole('table');
    unmount();

    await mountFlowsPage();
    expect(await screen.findByRole('table')).toBeTruthy();
  });

  it('falls back to the table when localStorage holds garbage, without crashing', async () => {
    localStorage.setItem('tamtree.flows.view', 'not-a-real-view');
    stubListingApi({ flows: [flow({ id: 'f1', name: 'Support triage' })] });
    await mountFlowsPage();

    await screen.findByText('Support triage');
    expect(screen.getByRole('table')).toBeTruthy();
    expect(screen.getByRole('radio', { name: 'Table', checked: true })).toBeTruthy();
  });

  it('opens on the table when nothing is stored (an operational list scans as rows)', async () => {
    localStorage.removeItem('tamtree.flows.view');
    stubListingApi({ flows: [flow({ id: 'f1', name: 'Support triage' })] });
    await mountFlowsPage();

    await screen.findByText('Support triage');
    expect(screen.getByRole('table')).toBeTruthy();
  });

  it('scans as rows: last run, runs in 30 days and success rate from the rollup', async () => {
    localStorage.setItem('tamtree.flows.view', 'table');
    stubListingApi({
      flows: [flow({ id: 'f1', name: 'Support triage' }), flow({ id: 'f2', name: 'Quiet one' })],
      rollup30: {
        items: [
          {
            flow_id: 'f1',
            runs: 20,
            runs_by_day: [],
            last_run_at: new Date(Date.now() - 2 * 3_600_000).toISOString(),
            spend_usd: 0,
            failed_runs: 3,
          },
        ],
      },
    });
    await mountFlowsPage();
    await screen.findByRole('table');

    const busy = (await screen.findByText('Support triage')).closest('tr')!;
    expect(await within(busy).findByText('20')).toBeTruthy();
    // 17 of 20 succeeded, and under 90% it reads in warn ink.
    const rate = within(busy).getByText('85%');
    expect(rate.className).toContain('text-warn-ink');
    // A flow with no rollup entry states nothing rather than a 0.
    const quiet = screen.getByText('Quiet one').closest('tr')!;
    expect(within(quiet).getAllByText('—').length).toBeGreaterThanOrEqual(3);
    // Description and Type columns are gone; the tile carries the type.
    expect(screen.queryByRole('columnheader', { name: 'Description' })).toBeNull();
    expect(screen.getByRole('columnheader', { name: /Runs · 30d/ })).toBeTruthy();
    expect(screen.queryByRole('columnheader', { name: 'Version' })).toBeNull();
  });

  it('sorts a pinned flow above everything else, under every sort mode — pinning reorders, never filters', async () => {
    stubListingApi({
      flows: [flow({ id: 'f1', name: 'Alpha' }), flow({ id: 'f2', name: 'Zulu' })],
    });
    await mountFlowsPage();

    await screen.findByText('Alpha');
    fireEvent.click(screen.getByRole('radio', { name: 'Table' }));
    await screen.findByRole('table');

    openMenu(screen.getByRole('button', { name: 'Actions for Zulu' }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Pin' }));

    const namesInOrder = () => screen.getAllByRole('row').slice(1).map((row) => row.textContent ?? '');
    expect(namesInOrder()[0]).toContain('Zulu');
    expect(namesInOrder()[1]).toContain('Alpha');

    // Still true under a different sort — pinning reorders within the sort,
    // never instead of it.
    // Name puts Alpha first, so Zulu on top shows the pin still floats.
    openMenu(screen.getByRole('button', { name: /^Sort:/ }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Name' }));
    expect(namesInOrder()[0]).toContain('Zulu');
    expect(namesInOrder()[1]).toContain('Alpha');
  });

  it('hides a pinned flow once a filter excludes it — pinning changes order, never membership', async () => {
    stubListingApi({ flows: [flow({ id: 'f1', name: 'Alpha' })] });
    await mountFlowsPage();

    await screen.findByText('Alpha');
    fireEvent.click(screen.getByRole('radio', { name: 'Table' }));
    await screen.findByRole('table');
    openMenu(await screen.findByRole('button', { name: 'Actions for Alpha' }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Pin' }));

    fireEvent.change(screen.getByLabelText('Search workflows'), { target: { value: 'nothing here' } });
    expect(screen.queryByText('Alpha')).toBeNull();
  });

  it('filters by tag facet', async () => {
    stubListingApi({
      flows: [
        flow({ id: 'f1', name: 'Tagged flow', tags: [{ id: 'tag-1', name: 'production' }] }),
        flow({ id: 'f2', name: 'Untagged flow', tags: [] }),
      ],
      tags: [{ id: 'tag-1', name: 'production', created_at: '2026-07-01T10:00:00' }],
    });
    await mountFlowsPage();

    await screen.findByText('Untagged flow');
    await addFilter('Tag');
    openMenu(screen.getByRole('button', { name: /^Tag/ }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'production' }));

    expect(screen.getByText('Tagged flow')).toBeTruthy();
    expect(screen.queryByText('Untagged flow')).toBeNull();
  });

  it('filters by workflow type facet', async () => {
    stubListingApi({
      flows: [
        flow({ id: 'f1', name: 'Nightly pipeline', flow_type: 'pipeline' }),
        flow({ id: 'f2', name: 'Support crew', flow_type: 'crew' }),
      ],
    });
    await mountFlowsPage();

    await screen.findByText('Nightly pipeline');
    await addFilter('Type');
    openMenu(screen.getByRole('button', { name: /^Type/ }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'AI crew' }));

    expect(screen.getByText('Support crew')).toBeTruthy();
    expect(screen.queryByText('Nightly pipeline')).toBeNull();
  });

  it('filters by status facet, using the same buckets the Status badge shows', async () => {
    stubListingApi({
      flows: [
        flow({ id: 'f1', name: 'Draft flow' }),
        flow({ id: 'f2', name: 'Live flow', published_version: 3 }),
        flow({ id: 'f3', name: 'Stuck flow', published_version: 2, publish_status: 'blocked' }),
      ],
    });
    await mountFlowsPage();

    await screen.findByText('Draft flow');
    await addFilter('Status');
    openMenu(screen.getByRole('button', { name: /^Status/ }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Blocked' }));

    expect(screen.getByText('Stuck flow')).toBeTruthy();
    expect(screen.queryByText('Draft flow')).toBeNull();
    expect(screen.queryByText('Live flow')).toBeNull();
  });

  it('clears the type and status facets with Clear filters', async () => {
    stubListingApi({
      flows: [
        flow({ id: 'f1', name: 'Nightly pipeline', flow_type: 'pipeline' }),
        flow({ id: 'f2', name: 'Support crew', flow_type: 'crew', published_version: 4 }),
      ],
    });
    await mountFlowsPage();

    await screen.findByText('Nightly pipeline');
    await addFilter('Type');
    openMenu(screen.getByRole('button', { name: /^Type/ }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'AI crew' }));
    await addFilter('Status');
    openMenu(screen.getByRole('button', { name: /^Status/ }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Draft' }));

    // Crew + Draft matches nothing — the crew is published.
    expect(screen.queryByText('Support crew')).toBeNull();
    // Two of them once the row is open: the row's own Clear and the
    // empty-state action. The row's comes first in the document.
    fireEvent.click(screen.getAllByRole('button', { name: 'Clear filters' })[0]!);

    expect(await screen.findByText('Nightly pipeline')).toBeTruthy();
    expect(screen.getByText('Support crew')).toBeTruthy();
  });

  it('sorts by recently updated', async () => {
    stubListingApi({
      flows: [
        flow({ id: 'f1', name: 'Old edit', updated_at: '2026-01-01T10:00:00' }),
        flow({ id: 'f2', name: 'Fresh edit', updated_at: '2026-08-01T10:00:00' }),
      ],
    });
    await mountFlowsPage();

    await screen.findByText('Old edit');
    openMenu(screen.getByRole('button', { name: /^Sort:/ }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Updated' }));

    const titles = screen.getAllByRole('link', { name: /edit/ });
    expect(titles[0]?.textContent).toBe('Fresh edit');
    expect(titles[1]?.textContent).toBe('Old edit');
  });

  it('tabs filter by recently updated and not-run-in-30-days, each with a live count', async () => {
    stubListingApi({
      flows: [
        flow({ id: 'f1', name: 'Just edited', updated_at: new Date().toISOString() }),
        flow({ id: 'f2', name: 'Old and idle', updated_at: '2020-01-01T10:00:00' }),
      ],
      rollup30: {
        items: [
          { flow_id: 'f1', runs: 0, runs_by_day: Array(30).fill(0), last_run_at: null, spend_usd: 0, failed_runs: 0 },
          { flow_id: 'f2', runs: 0, runs_by_day: Array(30).fill(0), last_run_at: null, spend_usd: 0, failed_runs: 0 },
        ],
      },
    });
    await mountFlowsPage();

    await screen.findByText('Just edited');

    const updatedTab = screen.getByRole('tab', { name: /Recently updated/ });
    expect(updatedTab.textContent).toContain('1');
    fireEvent.mouseDown(updatedTab, { button: 0 });
    fireEvent.click(updatedTab);
    expect(screen.getByText('Just edited')).toBeTruthy();
    expect(screen.queryByText('Old and idle')).toBeNull();

    const staleTab = screen.getByRole('tab', { name: /Not run in 30 days/ });
    expect(staleTab.textContent).toContain('2');
    fireEvent.mouseDown(staleTab, { button: 0 });
    fireEvent.click(staleTab);
    expect(screen.getByText('Just edited')).toBeTruthy();
    expect(screen.getByText('Old and idle')).toBeTruthy();
  });

  it('renders the list fine when localStorage throws on read or write', async () => {
    const getItemSpy = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('unavailable');
    });
    const setItemSpy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('unavailable');
    });
    try {
      stubListingApi({ flows: [flow({ id: 'f1', name: 'Support triage' })] });
      await mountFlowsPage();

      expect(await screen.findByText('Support triage')).toBeTruthy();
      // Unreadable storage lands on the default (the table); switching view is
      // itself a guarded write.
      expect(() => fireEvent.click(screen.getByRole('radio', { name: 'Cards' }))).not.toThrow();
      expect(() =>
        fireEvent.click(screen.getByRole('button', { name: 'Pin Support triage' })),
      ).not.toThrow();
    } finally {
      getItemSpy.mockRestore();
      setItemSpy.mockRestore();
    }
  });

  it('also exposes Pin/Unpin from the actions menu, shared with the table view', async () => {
    stubListingApi({ flows: [flow({ id: 'f1', name: 'Support triage' })] });
    await mountFlowsPage();
    await screen.findByText('Support triage');

    openMenu(screen.getByRole('button', { name: 'Actions for Support triage' }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Pin' }));

    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Unpin Support triage' })).toBeTruthy(),
    );
  });
});

describe('FlowsPage sub-workflow nesting (workflow-v3)', () => {
  const parent = { id: 'p', name: 'Support triage', sub_workflow_ids: ['c'] };
  const child = { id: 'c', name: 'Enrich leads', has_subworkflow_trigger: true };

  it('hides a child from the top level and reveals it under its parent', async () => {
    // The whole point: a loop body used to sit as an indistinguishable sibling
    // of the flow that owns it.
    stubListingApi({ flows: [flow(parent), flow(child)] });
    await mountFlowsPage();
    await screen.findByText('Support triage');
    expect(screen.queryByText('Enrich leads')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: /Show the 1 sub-workflow/ }));
    expect(await screen.findByText('Enrich leads')).toBeTruthy();
  });

  it('counts only the rows it shows', async () => {
    // "All 2" above one visible card is arithmetic nobody can reproduce.
    stubListingApi({ flows: [flow(parent), flow(child)] });
    await mountFlowsPage();
    await screen.findByText('Support triage');
    const allTab = screen.getByRole('tab', { name: /All/ });
    expect(allTab.textContent).toContain('1');
  });

  it('badges a child that more than one parent runs', async () => {
    stubListingApi({
      flows: [
        flow({ id: 'a', name: 'Parent A', sub_workflow_ids: ['c'] }),
        flow({ id: 'b', name: 'Parent B', sub_workflow_ids: ['c'] }),
        flow(child),
      ],
    });
    await mountFlowsPage();
    await screen.findByText('Parent A');
    fireEvent.click(screen.getAllByRole('button', { name: /Show the 1 sub-workflow/ })[0]);
    expect(await screen.findByText(/Shared · 2 parents/)).toBeTruthy();
  });

  it('keeps a sub-workflow nobody runs visible, chipped', async () => {
    // Hiding a flow with no visible parent would strand it.
    stubListingApi({ flows: [flow({ id: 'o', name: 'Stray body', has_subworkflow_trigger: true })] });
    await mountFlowsPage();
    expect(await screen.findByText('Stray body')).toBeTruthy();
    expect(screen.getByText('Sub-workflow')).toBeTruthy();
  });

  it('flattens the tree while a search is running, saying whose child is whose', async () => {
    // A child hidden under a collapsed parent is still a flow somebody is
    // looking for.
    stubListingApi({ flows: [flow(parent), flow(child)] });
    await mountFlowsPage();
    await screen.findByText('Support triage');

    fireEvent.change(screen.getByPlaceholderText(/Search/i), { target: { value: 'Enrich' } });
    expect(await screen.findByText('Enrich leads')).toBeTruthy();
    expect(screen.getByText(/in Support triage/)).toBeTruthy();
  });

  it('nests in table view too', async () => {
    stubListingApi({ flows: [flow(parent), flow(child)] });
    await mountFlowsPage();
    await screen.findByText('Support triage');
    fireEvent.click(screen.getByRole('radio', { name: 'Table' }));
    await screen.findByRole('table');
    expect(screen.queryByText('Enrich leads')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: /Show the 1 sub-workflow/ }));
    expect(await screen.findByText('Enrich leads')).toBeTruthy();
  });
});

function folderRow(id: string, name: string, project_id: string | null, parent_id: string | null = null) {
  return { id, name, parent_id, project_id, created_at: '2026-11-16T00:00:00Z', updated_at: '2026-11-16T00:00:00Z' };
}

function projectRow(id: string, name: string) {
  return { id, name, description: null, created_at: '2026-11-16T00:00:00Z', updated_at: '2026-11-16T00:00:00Z' };
}

const writes = (fetchMock: ReturnType<typeof vi.fn>, method: string) =>
  fetchMock.mock.calls
    .filter(([, init]) => (init as RequestInit | undefined)?.method === method)
    .map(([url, init]) => ({
      url: String(url),
      body: (init as RequestInit).body ? (JSON.parse(String((init as RequestInit).body)) as unknown) : undefined,
    }));

describe('FlowsPage projects (authz)', () => {
  const projectWorld = () => ({
    flows: [
      flow({ id: 'f1', name: 'Refund triage', folder_id: 'ops' }),
      flow({ id: 'f2', name: 'EU escalations', folder_id: 'ops-eu' }),
      flow({ id: 'f3', name: 'Lead scoring', folder_id: 'sales' }),
      flow({ id: 'f4', name: 'Scratch', folder_id: null }),
    ],
    folders: [
      folderRow('ops', 'Operations', 'p1'),
      folderRow('ops-eu', 'Operations EU', 'p1', 'ops'),
      folderRow('sales', 'Sales', null),
    ],
    projects: [projectRow('p1', 'Support')],
  });

  it('filters by project through the folder, subfolders included', async () => {
    stubListingApi(projectWorld());
    await mountFlowsPage();
    await screen.findByText('Scratch');

    openMenu(screen.getByRole('button', { name: /^Project/ }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Support' }));
    expect(screen.getByText('Refund triage')).toBeTruthy();
    expect(screen.getByText('EU escalations')).toBeTruthy();
    expect(screen.queryByText('Lead scoring')).toBeNull();
    expect(screen.queryByText('Scratch')).toBeNull();

    // The Folder chip now offers that project's folders only.
    openMenu(screen.getByRole('button', { name: /^Folder/ }));
    expect(await screen.findByRole('menuitem', { name: 'Operations' })).toBeTruthy();
    expect(screen.queryByRole('menuitem', { name: 'Sales' })).toBeNull();
  });

  it('filters to workflows in no project', async () => {
    stubListingApi(projectWorld());
    await mountFlowsPage();
    await screen.findByText('Scratch');

    openMenu(screen.getByRole('button', { name: /^Project/ }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'No project' }));
    expect(screen.getByText('Lead scoring')).toBeTruthy();
    expect(screen.getByText('Scratch')).toBeTruthy();
    expect(screen.queryByText('Refund triage')).toBeNull();
  });

  it('offers no Project chip while the workspace has no projects', async () => {
    stubListingApi({ ...projectWorld(), projects: [] });
    await mountFlowsPage();
    await screen.findByText('Scratch');
    expect(screen.queryByRole('button', { name: /^Project/ })).toBeNull();
  });

  it('shows the Projects action only to someone who may organize the workspace', async () => {
    stubListingApi({ ...projectWorld(), role: 'viewer' });
    await mountFlowsPage();
    await screen.findByText('Scratch');
    openMenu(screen.getByRole('button', { name: 'More workflow actions' }));
    await screen.findByRole('menuitem', { name: 'Import workflow' });
    expect(screen.queryByRole('menuitem', { name: 'Manage projects…' })).toBeNull();
  });

  it('creates a project and lists root folders only, each with a project picker', async () => {
    const fetchMock = stubListingApi({ ...projectWorld(), role: 'editor' });
    await mountFlowsPage();
    openMenu(await screen.findByRole('button', { name: 'More workflow actions' }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Manage projects…' }));

    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('1 folder · 2 workflows')).toBeTruthy();
    expect(within(dialog).getByRole('combobox', { name: 'Project for Operations' })).toBeTruthy();
    expect(within(dialog).getByRole('combobox', { name: 'Project for Sales' })).toBeTruthy();
    expect(within(dialog).queryByRole('combobox', { name: 'Project for Operations EU' })).toBeNull();

    fireEvent.change(within(dialog).getByLabelText('New project'), { target: { value: '  Growth ' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Add project' }));
    await waitFor(() =>
      expect(writes(fetchMock, 'POST')).toEqual([{ url: '/api/projects', body: { name: 'Growth' } }]),
    );
  });

  it('puts a root folder in a project', async () => {
    const fetchMock = stubListingApi({ ...projectWorld(), role: 'editor' });
    await mountFlowsPage();
    openMenu(await screen.findByRole('button', { name: 'More workflow actions' }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Manage projects…' }));

    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('combobox', { name: 'Project for Sales' }));
    fireEvent.click(await screen.findByRole('option', { name: 'Support' }));
    await waitFor(() =>
      expect(writes(fetchMock, 'PATCH')).toEqual([
        { url: '/api/folders/sales', body: { name: 'Sales', parent_id: null, project_id: 'p1' } },
      ]),
    );
  });

  it('renames a project', async () => {
    const fetchMock = stubListingApi({ ...projectWorld(), role: 'editor' });
    await mountFlowsPage();
    openMenu(await screen.findByRole('button', { name: 'More workflow actions' }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Manage projects…' }));

    fireEvent.click(await screen.findByRole('button', { name: 'Rename Support' }));
    fireEvent.change(screen.getByLabelText('New name for Support'), { target: { value: 'Customer care' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save name for Support' }));
    await waitFor(() =>
      expect(writes(fetchMock, 'PATCH')).toEqual([
        { url: '/api/projects/p1', body: { name: 'Customer care', description: null } },
      ]),
    );
  });

  it('deletes a project only after confirming', async () => {
    const fetchMock = stubListingApi({ ...projectWorld(), role: 'editor' });
    await mountFlowsPage();
    openMenu(await screen.findByRole('button', { name: 'More workflow actions' }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Manage projects…' }));

    fireEvent.click(await screen.findByRole('button', { name: 'Delete Support' }));
    expect(await screen.findByText('Delete “Support”?')).toBeTruthy();
    expect(writes(fetchMock, 'DELETE')).toEqual([]);
    fireEvent.click(screen.getByRole('button', { name: 'Delete project' }));
    await waitFor(() =>
      expect(writes(fetchMock, 'DELETE')).toEqual([{ url: '/api/projects/p1', body: undefined }]),
    );
  });
});

describe('FlowsPage catalog paging', () => {
  it('renders the first page, then follows next_cursor to the end', async () => {
    const row = (id: string, name: string) => ({
      id,
      name,
      flow_type: 'pipeline',
      step_count: 0,
      published_version: 1,
      is_active: true,
      publish_status: 'idle',
      folder_id: null,
      description: null,
      tags: [],
      created_at: '2026-07-01T10:00:00',
      updated_at: '2026-07-01T10:00:00',
    });
    const json = (body: unknown) =>
      new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } });
    const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://localhost');
      if (url.pathname.endsWith('/api/flows')) {
        expect(url.searchParams.get('limit')).toBe('200');
        return Promise.resolve(
          url.searchParams.get('cursor') === 'page-2'
            ? json({ items: [row('flow-b', 'Second page flow')], next_cursor: null })
            : json({ items: [row('flow-a', 'First page flow')], next_cursor: 'page-2' }),
        );
      }
      return Promise.resolve(json({ items: [] }));
    });
    vi.stubGlobal('fetch', fetchMock);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { FlowsPage } = await import('./FlowsPage');

    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/flows']}>
          <HeaderHarness>
            <FlowsPage />
          </HeaderHarness>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(await screen.findByText('First page flow')).toBeInTheDocument();
    expect(await screen.findByText('Second page flow')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText(/Loading more workflows/)).not.toBeInTheDocument());
  });
});
