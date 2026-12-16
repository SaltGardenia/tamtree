/**
 * Everything the 22rem side panel did, on the page that replaced it —
 * provenance, Download, the name/tags form, Delete, and the viewer's read-only
 * view. Ported from `AssetsPage.test.tsx`.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';
import type { Asset } from '../../lib/api/assets';
import { HeaderHarness } from '../../test/header-harness';
import { AssetDetailPage } from './AssetDetailPage';
import { withPermissions } from '../../test/permissions';

const asset = (overrides: Partial<Asset> = {}): Asset => ({
  id: 'a1',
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

function stubApi(record: Asset | null = asset(), role = 'editor') {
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
    if (method === 'DELETE') return Promise.resolve(new Response(null, { status: 204 }));
    if (url.includes('/api/assets/bulk-delete')) return json({ trashed: [(record ?? asset()).id] });
    if (url.includes('/api/assets/delete-impact')) {
      const r = record ?? asset();
      return json({
        items: [
          {
            asset_id: r.id,
            name: r.name,
            size_bytes: r.size_bytes,
            run_count: 2,
            run_ids: ['run-a', 'run-b'],
            flows: [{ id: 'f1', name: 'Brand reel' }],
            load_by_name: 'repoints',
          },
        ],
      });
    }
    if (method === 'PATCH') return json({ ...(record ?? asset()), name: 'brand-logo.png' });
    if (url.includes('/api/assets/')) {
      return record
        ? json(record)
        : json({ error: { code: 'not_found', message: 'No such asset.' } }, 404);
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
        <MemoryRouter initialEntries={['/assets/a1']}>
          <HeaderHarness>
            <Routes>
              <Route path="/assets" element={<p>Listing</p>} />
              <Route path="/assets/:id" element={<AssetDetailPage />} />
            </Routes>
          </HeaderHarness>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const saveButton = () => screen.getByRole('button', { name: /Save changes|Saving/ });

beforeAll(() => {
  Element.prototype.hasPointerCapture = () => false;
  Element.prototype.releasePointerCapture = () => {};
  Element.prototype.scrollIntoView = () => {};
});

afterEach(() => vi.unstubAllGlobals());

describe('AssetDetailPage', () => {
  it('renders the asset name as the only <h1>, with its facts in the eyebrow', async () => {
    stubApi();
    mount();
    const heading = await screen.findByRole('heading', { level: 1 });
    expect(heading.textContent).toContain('logo.png');
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
    // The eyebrow and the rail's File widget both report them.
    expect(screen.getAllByText('Logo').length).toBeGreaterThan(0);
    expect(screen.getAllByText('4.0 KB').length).toBeGreaterThan(0);
  });

  it('serves the bytes from the attachment endpoint, for preview and download', async () => {
    stubApi();
    mount();
    // `<img>` ignores Content-Disposition, so the same URL previews here and
    // downloads from the hero.
    expect((await screen.findByAltText('logo.png')).getAttribute('src')).toBe(
      '/api/assets/a1/content',
    );
    expect(screen.getByRole('link', { name: /Download/ }).getAttribute('href')).toBe(
      '/api/assets/a1/content',
    );
  });

  it('links a generated asset back to the run that made it', async () => {
    stubApi(asset({ source: 'generated', created_by_run_id: 'run-123' }));
    mount();
    expect((await screen.findByText('Open the run →')).getAttribute('href')).toBe('/runs/run-123');
  });

  it('seeds the form and PATCHes name and tags together', async () => {
    const fetchMock = stubApi();
    mount();
    const name = (await screen.findByLabelText('Name')) as HTMLInputElement;
    expect(name.value).toBe('logo.png');
    expect((screen.getByLabelText('Tags') as HTMLInputElement).value).toBe('brand');
    expect((saveButton() as HTMLButtonElement).disabled).toBe(true);

    fireEvent.change(name, { target: { value: 'brand-logo.png' } });
    fireEvent.change(screen.getByLabelText('Tags'), { target: { value: 'brand, hero' } });
    fireEvent.click(saveButton());

    const patch = await vi.waitFor(() => {
      const hit = fetchMock.mock.calls.find(
        ([, init]) => (init as RequestInit)?.method === 'PATCH',
      );
      expect(hit).toBeTruthy();
      return hit!;
    });
    expect(JSON.parse(String((patch[1] as RequestInit).body))).toEqual({
      name: 'brand-logo.png',
      metadata: { tags: ['brand', 'hero'] },
    });
  });

  it('moves a file between folders, sending the folder only when it changed', async () => {
    const fetchMock = stubApi(asset({ folder: 'knowledge' }));
    mount();
    const folder = (await screen.findByLabelText('Folder')) as HTMLInputElement;
    expect(folder.value).toBe('knowledge');
    expect(screen.getByText(/deleted 24 hours after upload/)).toBeInTheDocument();

    fireEvent.change(folder, { target: { value: 'Brand kit' } });
    fireEvent.click(saveButton());

    const patch = await vi.waitFor(() => {
      const hit = fetchMock.mock.calls.find(
        ([, init]) => (init as RequestInit)?.method === 'PATCH',
      );
      expect(hit).toBeTruthy();
      return hit!;
    });
    expect(JSON.parse(String((patch[1] as RequestInit).body))).toMatchObject({
      folder: 'Brand kit',
    });
  });

  it('shows the unsaved-changes bar only while dirty, and Discard restores', async () => {
    stubApi();
    mount();
    await screen.findByLabelText('Name');
    expect(screen.queryByText(/You have unsaved changes/)).toBeNull();

    fireEvent.change(screen.getByLabelText('Tags'), { target: { value: 'brand, hero' } });
    expect(screen.getByText(/You have unsaved changes/)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Discard' }));
    expect((screen.getByLabelText('Tags') as HTMLInputElement).value).toBe('brand');
  });

  it('moves to the trash behind a confirm showing the impact, then returns to the listing', async () => {
    const fetchMock = stubApi();
    mount();
    fireEvent.pointerDown(await screen.findByRole('button', { name: 'More actions for logo.png' }), {
      button: 0,
      pointerType: 'mouse',
    });
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Delete asset' }));
    // The dialog says what else reaches the file before anything moves.
    expect(await screen.findByText(/used by 2 runs/)).toBeTruthy();
    expect(screen.getByText(/Brand reel/)).toBeTruthy();
    expect(screen.getByText(/will load an older file with the same name/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Move to trash' }));

    expect(await screen.findByText('Listing')).toBeTruthy();
    expect(
      fetchMock.mock.calls.some(
        ([url, init]) =>
          String(url).includes('/api/assets/bulk-delete') && (init as RequestInit)?.method === 'POST',
      ),
    ).toBe(true);
  });

  /* The UI never offers an action the authz matrix would reject. */
  it('gives a viewer the preview and Download, and nothing that writes', async () => {
    stubApi(asset(), 'viewer');
    mount();
    expect(await screen.findByRole('link', { name: /Download/ })).toBeTruthy();
    expect(screen.queryByLabelText('Name')).toBeNull();
    expect(screen.queryByRole('button', { name: /Save changes/ })).toBeNull();
    expect(screen.queryByRole('button', { name: /More actions/ })).toBeNull();
    // Tags are still readable, just not editable.
    expect(screen.getByText('brand')).toBeTruthy();
  });

  it('says so plainly when the asset is gone', async () => {
    stubApi(null);
    mount();
    expect(await screen.findByText('This asset no longer exists.')).toBeTruthy();
  });
});
