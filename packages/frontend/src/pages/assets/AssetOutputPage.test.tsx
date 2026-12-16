import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { Asset } from '../../lib/api/assets';
import { AssetOutputPage } from './AssetOutputPage';

const RUN = '01980000-0000-7000-8000-0000000000aa';

const file = (id: string, name: string, mime_type: string, kind: string): Asset => ({
  id,
  name,
  kind,
  mime_type,
  size_bytes: 2048,
  metadata: {},
  source: 'generated',
  created_by_run_id: RUN,
  content_hash: null,
  created_at: '2026-07-08T10:00:00',
  updated_at: '2026-07-08T10:00:00',
});

const FILES = [
  file('a1', 'The Plant.srt', 'application/x-subrip', 'other'),
  file('a2', 'The Plant.mp4', 'video/mp4', 'video'),
  file('a3', 'The Plant.cover.png', 'image/png', 'image'),
];

function stubApi(items: Asset[], run: 'ok' | 'missing' = 'ok') {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
    const url = String(input);
    const json = (payload: unknown, status = 200) =>
      Promise.resolve(
        new Response(JSON.stringify(payload), {
          status,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    if (url.includes(`/api/runs/${RUN}`)) {
      return run === 'ok'
        ? json({ id: RUN, flow_id: 'f1', flow_name: 'Stick skits' })
        : json({ error: { code: 'not_found', message: 'gone' } }, 404);
    }
    if (url.includes('/api/assets')) return json({ items });
    return json({});
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[`/assets/outputs/${RUN}`]}>
        <Routes>
          <Route path="/assets/outputs/:runId" element={<AssetOutputPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe('AssetOutputPage', () => {
  it('asks for exactly this run’s files', async () => {
    const fetchMock = stubApi(FILES);
    mount();
    await screen.findByRole('heading', { level: 1 });
    expect(
      fetchMock.mock.calls.some(([u]) => String(u).includes(`/api/assets?run_id=${RUN}`)),
    ).toBe(true);
  });

  it('titles the output by its shared name and leads with the video', async () => {
    stubApi(FILES);
    mount();
    expect((await screen.findByRole('heading', { level: 1 })).textContent).toContain('The Plant');
    expect(await screen.findAllByText('Stick skits')).not.toHaveLength(0);
    // The video is the hero; the rest are listed as files saved with it.
    expect(screen.getByRole('heading', { name: 'The Plant.mp4' })).toBeTruthy();
    expect(screen.getByRole('link', { name: 'The Plant.srt' }).getAttribute('href')).toBe(
      '/assets/a1',
    );
    expect(screen.getByRole('link', { name: 'Download MP4' })).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Download The Plant.srt' })).toBeTruthy();
  });

  it('still shows the files when the run can’t be read', async () => {
    stubApi(FILES, 'missing');
    mount();
    expect(await screen.findByRole('link', { name: 'The Plant.srt' })).toBeTruthy();
    expect(await screen.findByText(/workflow’s name isn’t available/)).toBeTruthy();
  });

  it('says so when the output has no files', async () => {
    stubApi([]);
    mount();
    expect(await screen.findByText('This output has no files.')).toBeTruthy();
  });
});
