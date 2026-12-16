import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { SkillUpdateReview } from './SkillUpdateReview';
import type { Skill } from '../../lib/api/skills';

const SKILL_ID = '01980000-0000-7000-8000-000000000001';
const CURRENT = ['---', 'name: humanizer', 'description: x', '---', '', 'Cut hedging.'].join('\n');
const UPSTREAM = [
  '---',
  'name: humanizer',
  'description: x',
  '---',
  '',
  'Cut hedging.',
  'Vary sentence length.',
].join('\n');

const imported: Skill = {
  id: SKILL_ID,
  name: 'humanizer',
  description: 'x',
  content_md: UPSTREAM,
  version: 4,
  skill_version_id: '01980000-0000-7000-8000-0000000000a4',
  scan_status: 'pending',
  scan_findings: [],
  created_at: '2026-08-01T10:00:00Z',
  updated_at: '2026-08-06T10:00:00Z',
  attached_agents: 1,
  source: null,
};

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function mount(fetchMock: ReturnType<typeof vi.fn>) {
  vi.stubGlobal('fetch', fetchMock);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <SkillUpdateReview
        skillId={SKILL_ID}
        skillName="humanizer"
        repo="github.com/blader/humanizer"
        isOpen
        onClose={() => {}}
      />
    </QueryClientProvider>,
  );
  return fetchMock;
}

afterEach(() => vi.unstubAllGlobals());

describe('SkillUpdateReview', () => {
  it('previews the change, and imports only when asked', async () => {
    const fetchMock = vi.fn().mockImplementation((path: string) =>
      Promise.resolve(
        path.endsWith('/preview-update')
          ? json({
              current_md: CURRENT,
              upstream_md: UPSTREAM,
              upstream_commit: 'abcdef1234567890',
              unchanged: false,
            })
          : json({ skill: imported, updated: true }),
      ),
    );
    mount(fetchMock);

    expect(await screen.findByText('Vary sentence length.')).toBeInTheDocument();
    expect(screen.getByText('1 line added')).toBeInTheDocument();
    expect(screen.getByText(/abcdef1234/)).toBeInTheDocument();
    // Preview writes nothing, and nothing has been imported yet.
    expect(fetchMock.mock.calls.map(([path]) => path)).toEqual([
      `/api/skills/${SKILL_ID}/preview-update`,
    ]);

    // Stated where the user is deciding: an update is re-scanned.
    expect(
      screen.getByText(/Importing creates a new version, and re-runs the check/),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Import update' }));
    expect(
      await screen.findByText('Imported as v4 — it’s being checked now.'),
    ).toBeInTheDocument();
    expect(fetchMock.mock.calls.map(([path]) => path)).toEqual([
      `/api/skills/${SKILL_ID}/preview-update`,
      `/api/skills/${SKILL_ID}/import-update`,
    ]);
  });

  it('offers to clear the alert when the file did not actually change', async () => {
    const fetchMock = vi.fn().mockImplementation((path: string) =>
      Promise.resolve(
        path.endsWith('/preview-update')
          ? json({
              current_md: CURRENT,
              upstream_md: CURRENT,
              upstream_commit: 'abcdef1',
              unchanged: true,
            })
          : json({ skill: { ...imported, version: 3 }, updated: false }),
      ),
    );
    mount(fetchMock);

    expect(await screen.findByText('Your copy matches the latest')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Mark as up to date' }));

    await waitFor(() =>
      expect(
        screen.getByText('Your copy already matched the repository — marked up to date.'),
      ).toBeInTheDocument(),
    );
  });

  it('surfaces a fetch failure rather than pretending there is no update', async () => {
    mount(
      vi
        .fn()
        .mockResolvedValue(
          json(
            { error: { code: 'gone_upstream', message: 'this skill no longer exists in the repository' } },
            409,
          ),
        ),
    );

    expect(
      await screen.findByText('this skill no longer exists in the repository'),
    ).toBeInTheDocument();
  });
});
