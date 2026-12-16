/**
 * What the listing still owes, now that uploading and inspecting are pages.
 *
 * The upload test moved to `AssetNewPage.test.tsx` and everything the side
 * panel did — provenance, Download, the name/tags form, Delete — is
 * `AssetDetailPage.test.tsx`. What is left is the collection, its filters, and
 * the two ways into a record.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';
import type { Asset, AssetFacets, AssetGroup } from '../../lib/api/assets';
import { AssetsPage } from './AssetsPage';
import { withPermissions } from '../../test/permissions';

const asset = (overrides: Partial<Asset>): Asset => ({
  id: '01980000-0000-7000-8000-000000000001',
  name: 'logo.png',
  kind: 'logo',
  mime_type: 'image/png',
  size_bytes: 4096,
  metadata: { tags: ['brand'] },
  source: 'uploaded',
  created_by_run_id: null,
  content_hash: 'abc',
  created_at: '2026-07-08T10:00:00',
  updated_at: '2026-07-08T10:00:00',
  ...overrides,
});

/** Each asset as a group of one — what the server returns for uploads. */
const singles = (assets: Asset[]): AssetGroup[] =>
  assets.map((a) => ({
    key: a.id,
    run_id: a.created_by_run_id,
    flow_id: null,
    flow_name: null,
    title: a.name,
    created_at: a.created_at,
    size_bytes: a.size_bytes,
    cover: a.mime_type.startsWith('image/') ? a : null,
    items: [a],
  }));

/** What the server would count for `assets`, unfiltered. */
const facetsOf = (assets: Asset[]): AssetFacets => {
  const tally = (values: string[]) =>
    [...new Set(values)].map((value) => ({
      value,
      count: values.filter((v) => v === value).length,
    }));
  return {
    kinds: tally(assets.map((a) => a.kind)),
    sources: {
      uploaded: assets.filter((a) => a.source === 'uploaded').length,
      generated: assets.filter((a) => a.source === 'generated').length,
    },
    tags: tally(assets.flatMap((a) => (a.metadata.tags as string[] | undefined) ?? [])),
  };
};

const SUBTITLES = '1\n00:00:01,000 --> 00:00:02,000\nHello from the plant.\n';

function stubApi(
  assets: Asset[],
  role = 'editor',
  groups: AssetGroup[] = singles(assets),
  facets: AssetFacets = facetsOf(assets),
  trashed: Asset[] = [],
  folders: unknown[] = [],
) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    const json = (payload: unknown, status = 200) =>
      Promise.resolve(
        new Response(JSON.stringify(payload), {
          status,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    if (url.includes('/api/assets/facets')) return json(facets);
    if (url.includes('/api/assets/folders')) return json({ items: folders });
    if (url.endsWith('/content')) return Promise.resolve(new Response(SUBTITLES));
    if (url.endsWith('/api/auth/me')) {
      return json(withPermissions({
        id: 'u1',
        email: 'e@x.io',
        name: 'Ed',
        workspace_id: 'w1',
        workspace_name: 'Acme',
        role,
      }));
    }
    if (url.includes('/api/assets/bulk-delete')) {
      const body = JSON.parse(String(init?.body ?? '{}')) as { ids: string[] };
      return json({ trashed: body.ids });
    }
    if (url.includes('/api/assets/delete-impact')) {
      return json({
        items: assets.map((a) => ({
          asset_id: a.id,
          name: a.name,
          size_bytes: a.size_bytes,
          run_count: 1,
          run_ids: [],
          flows: [],
          load_by_name: 'unchanged',
        })),
      });
    }
    if (url.includes('/api/assets/trash/empty')) return json({ purged: 1 });
    if (url.includes('/api/assets/retention')) {
      return json({ retention_days: null, preview: null, keep_tag: 'keep' });
    }
    if (url.includes('/restore')) return json(trashed[0]);
    if (url.includes('/api/assets/trash')) {
      return json({
        items: trashed,
        total_files: trashed.length,
        total_bytes: trashed.reduce((sum, a) => sum + a.size_bytes, 0),
        purge_after_days: 30,
      });
    }
    if (url.includes('/api/assets') && method === 'POST') return json(assets[0] ?? asset({}), 201);
    if (url.includes('/api/assets') && method === 'PATCH')
      return json(asset({ name: 'renamed.png' }));
    if (url.includes('/api/assets') && method === 'DELETE')
      return Promise.resolve(new Response(null, { status: 204 }));
    if (url.includes('/api/assets/groups')) return json({ items: groups, total: groups.length });
    if (url.includes('/api/assets')) return json({ items: assets });
    return json({ items: assets });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function LocationProbe() {
  return <span data-testid="location">{useLocation().pathname}</span>;
}

function mount(entry = '/assets') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
      <MemoryRouter initialEntries={[entry]}>
        <LocationProbe />
        <Routes>
          <Route path="/assets" element={<AssetsPage />} />
          <Route path="/assets/new" element={<p>Upload page</p>} />
          <Route path="/assets/outputs/:runId" element={<p>Output page</p>} />
          <Route path="/assets/:id" element={<p>Detail page</p>} />
        </Routes>
      </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

const RUN = '01980000-0000-7000-8000-0000000000aa';
const skit = (name: string, mime_type: string, kind: string, id: string) =>
  asset({ id, name, mime_type, kind, source: 'generated', created_by_run_id: RUN, metadata: {} });
const skitFiles = [
  skit('The Plant.cover.png', 'image/png', 'image', 's1'),
  skit('The Plant.mp4', 'video/mp4', 'video', 's2'),
  skit('The Plant.srt', 'application/x-subrip', 'other', 's3'),
  skit('The Plant.thumbnail.png', 'image/png', 'image', 's4'),
];
const skitGroup: AssetGroup = {
  key: RUN,
  run_id: RUN,
  flow_id: 'f1',
  flow_name: 'Stick skits',
  title: 'The Plant',
  created_at: '2026-07-08T10:00:00',
  size_bytes: 4 * 4096,
  cover: skitFiles[0],
  items: skitFiles,
};

describe('AssetsPage', () => {
  /* The header flip, at runtime. The source rule in `page-conformance.test.ts`
     says this page renders its own `PageHeader` and never calls `usePageHeader`;
     this says what that buys — the shell bar is left showing a breadcrumb, so
     there is exactly one `<h1>` on screen rather than two saying the same thing. */
  it('renders exactly one <h1> — the shell bar keeps its breadcrumb', async () => {
    stubApi([asset({})]);
    mount();
    await screen.findByText('logo.png');
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });


  it('lists assets with kind and size', async () => {
    stubApi([asset({}), asset({ id: 'a2', name: 'song.mp3', kind: 'audio', mime_type: 'audio/mpeg', size_bytes: 2_000_000 })]);
    mount();
    expect(await screen.findByText('logo.png')).toBeTruthy();
    expect(screen.getByText('song.mp3')).toBeTruthy();
    expect(screen.getByText(/Logo · 4\.0 KB/)).toBeTruthy();
  });

  it('shows the empty state when nothing is stored', async () => {
    stubApi([]);
    mount();
    expect(await screen.findByText('No assets yet.')).toBeTruthy();
    expect(screen.getByText('Upload your first file')).toBeTruthy();
  });

  it('offers a viewer no way to upload', async () => {
    // The UI never offers an action the authz matrix would reject. What
    // a viewer sees *on the record* is `AssetDetailPage.test.tsx`.
    stubApi([asset({})], 'viewer');
    mount();
    await screen.findByText('logo.png');
    expect(screen.queryByText('Upload files')).toBeNull();
  });

  it('offers upload for an editor', async () => {
    stubApi([asset({})], 'editor');
    mount();
    expect(await screen.findByText('Upload files')).toBeTruthy();
  });

  it('sends the kind filter as a query param', async () => {
    const fetchMock = stubApi([asset({})]);
    mount();
    await screen.findByText('logo.png');
    // Kind is a dropdown chip in the toolbar (round 6), offering only the
    // kinds the library holds, each with its count.
    fireEvent.pointerDown(screen.getByRole('button', { name: /^Kind/ }), {
      button: 0,
      pointerType: 'mouse',
    });
    expect(await screen.findByRole('menuitem', { name: 'Logo (1)' })).toBeTruthy();
    expect(screen.queryByRole('menuitem', { name: /^Audio/ })).toBeNull();
    fireEvent.click(screen.getByRole('menuitem', { name: 'Logo (1)' }));

    const call = await vi.waitFor(() => {
      const hit = fetchMock.mock.calls.find(([u]) => String(u).includes('kind=logo'));
      if (!hit) throw new Error('no filtered request yet');
      return hit;
    });
    expect(String(call[0])).toContain('kind=logo');
    expect(await screen.findByRole('button', { name: /^Logo/ })).toBeTruthy();
  });

  it('opens an asset from its card', async () => {
    stubApi([asset({})]);
    mount();
    fireEvent.click(await screen.findByRole('link', { name: /logo\.png/ }));
    expect(await screen.findByText('Detail page')).toBeTruthy();
    expect(screen.getByTestId('location').textContent).toBe(
      '/assets/01980000-0000-7000-8000-000000000001',
    );
  });

  it('opens an asset from its row in the table view', async () => {
    stubApi([asset({})]);
    mount();
    await screen.findByText('logo.png');
    fireEvent.click(screen.getByRole('radio', { name: /Table/ }));
    // The whole row opens it, as on every other table (round 6).
    fireEvent.click(within(screen.getByRole('table')).getByText('logo.png'));
    expect(await screen.findByText('Detail page')).toBeTruthy();
  });

  it('sends the primary to the upload page rather than unfolding a drop target', async () => {
    stubApi([asset({})]);
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Upload files' }));
    expect(await screen.findByText('Upload page')).toBeTruthy();
    expect(screen.getByTestId('location').textContent).toBe('/assets/new');
  });

  it('switches to the table view', async () => {
    stubApi([asset({})]);
    mount();
    await screen.findByText('logo.png');
    // The shared `ViewToggle` renders radios, not buttons, and the values are
    // the same cards/table pair every other listing uses.
    fireEvent.click(screen.getByRole('radio', { name: /Table/ }));
    expect(screen.getByRole('table')).toBeTruthy();
    expect(within(screen.getByRole('table')).getByText('Uploaded')).toBeTruthy();
  });

  /* The library's unit is the output: a run's six files used to be six
     unrelated cards. */
  it('shows a run as one output card, with its workflow and what it holds', async () => {
    stubApi(skitFiles, 'editor', [skitGroup]);
    mount();
    const card = await screen.findByRole('link', { name: /The Plant/ });
    expect(screen.getByText('Stick skits')).toBeTruthy();
    // `CountChip` splits the count into its own span, so match the chip whole.
    const chip = (text: string) =>
      screen.getByText(
        (_, node) => node?.textContent === text && node.tagName === 'SPAN' && node.children.length === 1,
      );
    expect(chip('1 video')).toBeTruthy();
    expect(chip('2 images')).toBeTruthy();
    expect(chip('1 subtitle track')).toBeTruthy();
    expect(screen.queryByText('The Plant.srt')).toBeNull();
    fireEvent.click(card);
    expect(await screen.findByText('Output page')).toBeTruthy();
    expect(screen.getByTestId('location').textContent).toBe(`/assets/outputs/${RUN}`);
  });

  it('asks the server for groups by default and the flat list under Group by: Files', async () => {
    const fetchMock = stubApi(skitFiles, 'editor', [skitGroup]);
    mount();
    await screen.findByRole('link', { name: /The Plant/ });
    expect(fetchMock.mock.calls.some(([u]) => String(u).includes('/api/assets/groups'))).toBe(true);

    fireEvent.pointerDown(screen.getByRole('button', { name: /Group by: Outputs/ }), {
      button: 0,
      pointerType: 'mouse',
    });
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Files' }));
    expect(await screen.findByText('The Plant.srt')).toBeTruthy();
    expect(localStorage.getItem('tamtree.assets.groupBy')).toBe('file');
  });

  it('remembers Group by across a remount', async () => {
    localStorage.setItem('tamtree.assets.groupBy', 'file');
    stubApi(skitFiles, 'editor', [skitGroup]);
    mount();
    expect(await screen.findByText('The Plant.srt')).toBeTruthy();
  });

  it('lists outputs in the table view with their workflow and contents', async () => {
    stubApi(skitFiles, 'editor', [skitGroup]);
    mount();
    await screen.findByRole('link', { name: /The Plant/ });
    fireEvent.click(screen.getByRole('radio', { name: /Table/ }));
    const table = screen.getByRole('table');
    expect(within(table).getByText('Stick skits')).toBeTruthy();
    expect(within(table).getByText('1 video, 2 images, 1 subtitle track')).toBeTruthy();
  });

  it('counts the library by kind and tag, and picks a tag into the query', async () => {
    const fetchMock = stubApi([
      asset({}),
      asset({ id: 'a2', name: 'hero.png', kind: 'image', metadata: { tags: ['brand', 'hero'] } }),
    ]);
    mount();
    await screen.findByText('logo.png');
    fireEvent.pointerDown(screen.getByRole('button', { name: /^Kind/ }), {
      button: 0,
      pointerType: 'mouse',
    });
    expect(await screen.findByRole('menuitem', { name: 'Image (1)' })).toBeTruthy();
    fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' });
    fireEvent.pointerDown(screen.getByRole('button', { name: /^Tag/ }), {
      button: 0,
      pointerType: 'mouse',
    });
    fireEvent.click(await screen.findByRole('menuitem', { name: '#hero (1)' }));
    await vi.waitFor(() => {
      if (!fetchMock.mock.calls.some(([u]) => String(u).includes('groups?tag=hero'))) {
        throw new Error('no tagged request yet');
      }
    });
    expect(await screen.findByRole('button', { name: /^#hero/ })).toBeTruthy();
  });

  it('hides Source until something has been uploaded', async () => {
    stubApi(skitFiles, 'editor', [skitGroup]);
    mount();
    await screen.findByRole('link', { name: /The Plant/ });
    expect(screen.queryByRole('button', { name: /^Source/ })).toBeNull();
  });

  it('offers Source once an upload exists', async () => {
    stubApi([asset({})]);
    mount();
    await screen.findByText('logo.png');
    expect(screen.getByRole('button', { name: /^Source/ })).toBeTruthy();
  });

  it('lists outputs without date sections, like every other listing (round 6)', async () => {
    stubApi([
      asset({}),
      asset({ id: 'a2', name: 'old.png', created_at: '2026-05-02T10:00:00' }),
    ]);
    mount();
    await screen.findByText('logo.png');
    expect(screen.queryByRole('heading', { level: 2 })).toBeNull();
    fireEvent.click(screen.getByRole('radio', { name: /Table/ }));
    const table = screen.getByRole('table');
    expect(within(table).getAllByRole('row')).toHaveLength(3);
    expect(within(table).getByRole('button', { name: 'More actions for logo.png' })).toBeTruthy();
  });

  it('shows what a text file says instead of a glyph', async () => {
    localStorage.setItem('tamtree.assets.groupBy', 'file');
    stubApi(skitFiles, 'editor', [skitGroup]);
    mount();
    const snippet = await screen.findByTestId('asset-snippet');
    expect(snippet.textContent).toBe('Hello from the plant.');
    expect(screen.getByText('SRT')).toBeTruthy();
  });

  it('selects an output and moves all its files to the trash', async () => {
    const fetchMock = stubApi(skitFiles, 'editor', [skitGroup]);
    mount();
    await screen.findByRole('link', { name: /The Plant/ });

    fireEvent.click(screen.getByRole('button', { name: 'Select' }));
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select The Plant' }));
    expect(screen.getByText(/1 selected · 4 files/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    expect(await screen.findByTestId('delete-impact')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Move to trash' }));

    expect(await screen.findByText('4 files moved to the trash.')).toBeTruthy();
    const bulk = fetchMock.mock.calls.find(([u]) => String(u).includes('/bulk-delete'));
    expect(JSON.parse(String((bulk?.[1] as RequestInit).body)).ids).toEqual(['s1', 's2', 's3', 's4']);
  });

  it('offers a viewer no way to select', async () => {
    stubApi([asset({})], 'viewer');
    mount();
    await screen.findByText('logo.png');
    expect(screen.queryByRole('button', { name: 'Select' })).toBeNull();
  });

  it('asks for the largest first under Sort', async () => {
    const fetchMock = stubApi(skitFiles, 'editor', [skitGroup]);
    mount();
    await screen.findByRole('link', { name: /The Plant/ });
    fireEvent.pointerDown(screen.getByRole('button', { name: /Sort: Newest/ }), {
      button: 0,
      pointerType: 'mouse',
    });
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Largest first' }));
    await screen.findByRole('button', { name: /Sort: Largest first/ });
    expect(fetchMock.mock.calls.some(([u]) => String(u).includes('order=largest'))).toBe(true);
  });

  it('restores from the Trash tab', async () => {
    const gone = asset({ id: 't1', name: 'old.png', deleted_at: '2026-07-08T10:00:00' });
    const fetchMock = stubApi([asset({})], 'editor', undefined, undefined, [gone]);
    mount();
    await screen.findByText('logo.png');

    fireEvent.mouseDown(screen.getByRole('tab', { name: 'Trash' }), { button: 0 });
    fireEvent.click(screen.getByRole('tab', { name: 'Trash' }));
    expect(await screen.findByText('old.png')).toBeTruthy();
    expect(screen.getByText(/still counted toward your storage/)).toBeTruthy();
    // Retention is off by default, and says what it never touches.
    expect(await screen.findByText('Move unused workflow outputs to the trash')).toBeTruthy();
    expect(screen.getByText(/Uploads and files tagged #keep are never moved/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Restore old.png' }));

    expect(await screen.findByText('Restored “old.png”.')).toBeTruthy();
    expect(fetchMock.mock.calls.some(([u]) => String(u).includes('/api/assets/t1/restore'))).toBe(
      true,
    );
  });

  // -- Folders and "Deletes in" ------------------------

  const KNOWLEDGE = {
    name: 'knowledge',
    files: 2,
    size_bytes: 2048,
    updated_at: '2026-10-30T00:00:00Z',
    next_expiry: new Date(Date.now() + 20 * 3_600_000).toISOString(),
    managed: true,
  };

  it('shows the folders as tiles, and opens one into the filter', async () => {
    const fetchMock = stubApi([asset({})], 'editor', undefined, undefined, [], [KNOWLEDGE]);
    mount();
    const tile = await screen.findByRole('button', { name: /knowledge/ });
    expect(tile).toHaveTextContent('2 files');
    expect(tile).toHaveTextContent('Deleted 24 hours after upload');
    fireEvent.click(tile);
    expect(await screen.findByText('Files here are deleted 24 hours after upload')).toBeInTheDocument();
    await vi.waitFor(() =>
      expect(
        fetchMock.mock.calls.some(([u]) => String(u).includes('folder=knowledge')),
      ).toBe(true),
    );
  });

  it('opens straight into a folder from the address', async () => {
    const fetchMock = stubApi([asset({})], 'editor', undefined, undefined, [], [KNOWLEDGE]);
    mount('/assets?folder=knowledge');
    expect(await screen.findByRole('button', { name: 'All assets' })).toBeInTheDocument();
    await vi.waitFor(() =>
      expect(
        fetchMock.mock.calls.some(([u]) => String(u).includes('folder=knowledge')),
      ).toBe(true),
    );
  });

  it('says when a file deletes itself', async () => {
    const soon = new Date(Date.now() + 23.5 * 3_600_000).toISOString();
    const expiring = asset({ deletes_at: soon, folder: 'knowledge' });
    stubApi([expiring]);
    mount();
    expect(await screen.findByText('Deletes in 23 hours')).toBeInTheDocument();
  });
});

