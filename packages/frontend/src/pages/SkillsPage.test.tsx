import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

import { MemoryRouter, useLocation } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../components/ui';

import type { Skill, SkillSource } from '../lib/api/skills';
import { SkillsPage } from './SkillsPage';
import { HeaderHarness } from '../test/header-harness';

/** `SkillsPage` hands its title and "New skill" action to the shell header via
 *  `usePageHeader`, so a bare mount renders neither — mirror just enough of
 *  `AppShell`'s header (the `AgentsPage.test.tsx` harness). */
/** Radix Tabs switches on mousedown, not click. */
function selectTab(name: RegExp) {
  const tab = screen.getByRole('tab', { name });
  fireEvent.mouseDown(tab, { button: 0 });
  fireEvent.click(tab);
}

/** Radix DropdownMenu opens on pointerdown; a trailing click toggles it shut. */
function openMenu(trigger: HTMLElement) {
  fireEvent.pointerDown(trigger, { button: 0, pointerType: 'mouse' });
}

let nextId = 1;

const skill = (overrides: Partial<Skill> = {}): Skill => ({
  id: `01980000-0000-7000-8000-00000000000${nextId++}`,
  name: 'refund-policy',
  description: 'When a customer asks for a refund.',
  content_md: '---\nname: refund-policy\ndescription: x\n---\n\nbody',
  version: 2,
  skill_version_id: '01980000-0000-7000-8000-0000000000a1',
  scan_status: 'clean',
  scan_findings: [],
  created_at: '2026-08-01T10:00:00Z',
  updated_at: '2026-08-05T10:00:00Z',
  attached_agents: 1,
  source: null,
  ...overrides,
});

const gitSource = (overrides: Partial<SkillSource> = {}): SkillSource => ({
  kind: 'git',
  repo_url: 'https://github.com/blader/humanizer.git',
  repo_ref: '',
  repo_path: '',
  upstream_state: 'current',
  last_checked_at: '2026-08-05T10:00:00Z',
  credential_bound: false,
  credential_name: null,
  ...overrides,
});

function stubApi({
  items,
  deleteResponse,
}: {
  items: Skill[];
  deleteResponse?: Response;
}) {
  const fetchMock = vi.fn().mockImplementation((_input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === 'POST') {
      return Promise.resolve(
        new Response(JSON.stringify(skill({ id: 'created', name: 'new-skill' })), {
          status: 201,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    }
    if (init?.method === 'DELETE') {
      return Promise.resolve(deleteResponse ?? new Response(null, { status: 204 }));
    }
    return Promise.resolve(
      new Response(JSON.stringify({ items }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

/** Prints the current path, so a test can assert where a button navigated to
 *  without mounting the real destination page and its whole query surface. */
function LocationProbe() {
  return <span data-testid="location">{useLocation().pathname}</span>;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={['/skills']}>
          <HeaderHarness>
            <LocationProbe />
            <SkillsPage />
          </HeaderHarness>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

/* The listing defaults to the table. Most tests
   here were written against the card grid and check its anatomy, so they
   start from a stored `cards` preference, which is what a user who picked
   cards would have. The default itself is tested on its own below. */
beforeEach(() => {
  vi.restoreAllMocks();
  localStorage.setItem('tamtree.skills.view', 'cards');
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
  localStorage.clear();
});

describe('SkillsPage', () => {
  /* The header flip, at runtime. The source rule in `page-conformance.test.ts`
     says this page renders its own `PageHeader` and never calls `usePageHeader`;
     this says what that buys — the shell bar is left showing a breadcrumb, so
     there is exactly one `<h1>` on screen rather than two saying the same thing. */
  it('renders exactly one <h1> — the shell bar keeps its breadcrumb', async () => {
    stubApi({ items: [skill({ name: 'ready-skill', scan_status: 'clean' })] });
    mount();
    await screen.findByText('ready-skill');
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });


  it('renders each scan state in plain language, never the enum', async () => {
    stubApi({
      items: [
        skill({ name: 'ready-skill', scan_status: 'clean' }),
        skill({ name: 'checking-skill', scan_status: 'pending' }),
        skill({
          name: 'blocked-skill',
          scan_status: 'quarantined',
          scan_findings: [
            { rule: 'aws_access_key_id', detail: 'matches the aws access key id pattern', severity: 'block' },
          ],
        }),
      ],
    });
    mount();

    expect(await screen.findByText('ready-skill')).toBeInTheDocument();
    // A clean skill's status is the footer's quiet word; the rest are badges.
    expect(screen.getByText('Checked ·')).toBeInTheDocument();
    expect(screen.getByText('Checking…')).toBeInTheDocument();
    expect(screen.getByText('Quarantined')).toBeInTheDocument();
    // `CountChip` splits the count from its label across two spans.
    expect(screen.getByText('problem found')).toBeInTheDocument();
  });

  it('says a warning-toned card has something to look at, never colour alone', async () => {
    stubApi({
      items: [
        skill({
          name: 'wordy-skill',
          scan_status: 'clean',
          scan_findings: [
            { rule: 'large_body', detail: 'the body is over 32 KB', severity: 'warn' },
            { rule: 'external_urls', detail: 'links to 1 external domain', severity: 'info' },
          ],
        }),
      ],
    });
    mount();

    expect(await screen.findByText('wordy-skill')).toBeInTheDocument();
    expect(screen.getByText('to look at')).toBeInTheDocument();
    // Advisory findings never read as blocked.
    expect(screen.getByText('Checked ·')).toBeInTheDocument();
    expect(screen.queryByText('problems found')).not.toBeInTheDocument();
    expect(screen.queryByText(/scan_status/)).not.toBeInTheDocument();
  });

  it('shows the provenance line and an update chip for a git skill whose upstream moved', async () => {
    stubApi({
      items: [
        skill({ name: 'humanizer', source: gitSource({ upstream_state: 'update_available' }) }),
        skill({ name: 'written-here' }),
      ],
    });
    mount();

    expect(await screen.findByText(/^from Git: github\.com\/blader\/humanizer ·/)).toBeInTheDocument();
    expect(screen.getByText('Update available')).toBeInTheDocument();
    // A skill written here names no source on its card: "Written here" on
    // most cards said nothing (Flows-card rule).
    expect(screen.queryByText('Written here')).not.toBeInTheDocument();
  });

  it('keeps resting marks quiet: no Checked badge, no v1, usage only when there is some', async () => {
    stubApi({
      items: [
        skill({ name: 'quiet-skill', scan_status: 'clean', version: 1, attached_agents: 0 }),
        skill({ name: 'used-skill', scan_status: 'clean', version: 3, attached_agents: 2 }),
      ],
    });
    mount();

    expect(await screen.findByText('quiet-skill')).toBeInTheDocument();
    expect(screen.queryByText('v1')).not.toBeInTheDocument();
    expect(screen.getByText('v3')).toBeInTheDocument();
    expect(screen.getByText('In 2 agents')).toBeInTheDocument();
    expect(screen.queryByText(/not attached to a published agent/)).not.toBeInTheDocument();
    // "Checked" is the footer's quiet word, never a badge.
    expect(screen.getAllByText('Checked ·')).toHaveLength(2);
  });

  it('carries the safety-check explanation above the list', async () => {
    stubApi({ items: [skill({})] });
    mount();
    expect(
      await screen.findByText(/Every new or edited skill is safety-checked first/),
    ).toBeInTheDocument();
    expect(screen.getByText(/usually under a minute/)).toBeInTheDocument();
  });

  it('measures the collection without fabricating a zero', async () => {
    stubApi({
      items: [
        skill({ name: 'a', attached_agents: 2 }),
        skill({ name: 'b', attached_agents: 0, scan_status: 'quarantined' }),
        skill({ name: 'c', attached_agents: 0, source: gitSource({ upstream_state: 'update_available' }) }),
      ],
    });
    mount();

    expect(await screen.findByText(/added in the last 30 days/)).toBeInTheDocument();
    expect(screen.getByText('2 attachments across your published agents')).toBeInTheDocument();
    expect(screen.getByText('Blocked until the content is fixed and re-checked')).toBeInTheDocument();
    expect(screen.getByText('1 with a newer version upstream')).toBeInTheDocument();
  });

  it('searches name and description', async () => {
    stubApi({ items: [skill({ name: 'refund-policy' }), skill({ name: 'house-style', description: 'Tone of voice.' })] });
    mount();
    await screen.findByText('refund-policy');

    fireEvent.change(screen.getByLabelText('Search skills'), { target: { value: 'tone' } });
    expect(screen.queryByText('refund-policy')).not.toBeInTheDocument();
    expect(screen.getByText('house-style')).toBeInTheDocument();
  });

  it('filters by status', async () => {
    stubApi({
      items: [skill({ name: 'ready-one' }), skill({ name: 'blocked-one', scan_status: 'quarantined' })],
    });
    mount();
    await screen.findByText('ready-one');

    openMenu(screen.getByRole('button', { name: /Status/ }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Quarantined' }));

    await waitFor(() => expect(screen.queryByText('ready-one')).not.toBeInTheDocument());
    expect(screen.getByText('blocked-one')).toBeInTheDocument();
  });

  it('filters by source', async () => {
    stubApi({
      items: [skill({ name: 'from-repo', source: gitSource() }), skill({ name: 'hand-written' })],
    });
    mount();
    await screen.findByText('from-repo');

    openMenu(screen.getByRole('button', { name: /Source/ }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'From Git' }));

    await waitFor(() => expect(screen.queryByText('hand-written')).not.toBeInTheDocument());
    expect(screen.getByText('from-repo')).toBeInTheDocument();
  });

  it('slices by tab, with counts that come from the data', async () => {
    stubApi({
      items: [
        skill({ name: 'fine-one', attached_agents: 3 }),
        skill({ name: 'blocked-one', scan_status: 'quarantined', attached_agents: 0 }),
      ],
    });
    mount();
    await screen.findByText('fine-one');

    expect(screen.getByRole('tab', { name: /Needs attention 1/ })).toBeInTheDocument();
    selectTab(/Needs attention/);
    await waitFor(() => expect(screen.queryByText('fine-one')).not.toBeInTheDocument());
    expect(screen.getByText('blocked-one')).toBeInTheDocument();
  });

  it('distinguishes an empty workspace from an empty filter result', async () => {
    stubApi({ items: [] });
    const { unmount } = mount();
    expect(await screen.findByText('No skills yet.')).toBeInTheDocument();
    unmount();

    stubApi({ items: [skill({ name: 'refund-policy' })] });
    mount();
    await screen.findByText('refund-policy');
    fireEvent.change(screen.getByLabelText('Search skills'), { target: { value: 'zzz' } });
    expect(screen.getByText('No skills match “zzz”.')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }));
    expect(await screen.findByText('refund-policy')).toBeInTheDocument();
  });

  /* The listing no longer creates anything — the header primary and the empty
     state's button both route to `/skills/new`, whose form is covered by
     `SkillNewPage.test.tsx`. What matters here is that neither writes. */
  it('routes to /skills/new from the header action without posting', async () => {
    const fetchMock = stubApi({ items: [] });
    mount();
    await screen.findByText('No skills yet.');

    fireEvent.click(screen.getByRole('button', { name: 'New skill' }));

    expect(await screen.findByTestId('location')).toHaveTextContent('/skills/new');
    expect(
      fetchMock.mock.calls.some(([, init]) => (init as RequestInit | undefined)?.method === 'POST'),
    ).toBe(false);
  });

  it('routes to /skills/new from the empty state', async () => {
    stubApi({ items: [] });
    mount();

    fireEvent.click(await screen.findByText('Create your first skill'));

    expect(await screen.findByTestId('location')).toHaveTextContent('/skills/new');
  });

  it('opens the import dialog from the header — the one external intake', async () => {
    stubApi({ items: [] });
    mount();
    await screen.findByText('No skills yet.');

    fireEvent.click(screen.getByRole('button', { name: 'Import' }));

    expect(await screen.findByRole('dialog', { name: 'Import skills' })).toBeInTheDocument();
    expect(screen.getByLabelText('Repository URL')).toBeInTheDocument();
  });

  it('checks upstream once per load, for git-imported skills only', async () => {
    const fetchMock = stubApi({
      items: [
        skill({ name: 'humanizer', source: gitSource() }),
        skill({ name: 'written-here' }),
      ],
    });
    mount();
    await screen.findByText('humanizer');

    await waitFor(() =>
      expect(
        fetchMock.mock.calls.filter(([path]) => String(path).endsWith('/check-upstream')),
      ).toHaveLength(1),
    );
    // Not a poller: one pass, and the body asks for the throttled answer.
    const [, init] = fetchMock.mock.calls.find(([path]) =>
      String(path).endsWith('/check-upstream'),
    )!;
    expect(JSON.parse(String((init as RequestInit).body))).toEqual({ force: false });
  });

  it('lets a failing upstream check pass in silence rather than alarm the list', async () => {
    const fetchMock = vi.fn().mockImplementation((path: RequestInfo | URL) => {
      if (String(path).endsWith('/check-upstream')) {
        return Promise.resolve(
          new Response(JSON.stringify({ error: { code: 'skill_source_error', message: 'nope' } }), {
            status: 422,
            headers: { 'Content-Type': 'application/json' },
          }),
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items: [skill({ name: 'humanizer', source: gitSource() })] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    });
    vi.stubGlobal('fetch', fetchMock);
    mount();

    expect(await screen.findByText('humanizer')).toBeInTheDocument();
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(([path]) => String(path).endsWith('/check-upstream')),
      ).toBe(true),
    );
    expect(screen.queryByText('nope')).toBeNull();
  });

  it('deletes only after confirming', async () => {
    const fetchMock = stubApi({ items: [skill({ name: 'refund-policy' })] });
    mount();
    await screen.findByText('refund-policy');

    openMenu(screen.getByRole('button', { name: 'Actions for refund-policy' }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Remove' }));

    expect(await screen.findByText('Delete “refund-policy”?')).toBeInTheDocument();
    expect(
      fetchMock.mock.calls.some(([, init]) => (init as RequestInit | undefined)?.method === 'DELETE'),
    ).toBe(false);

    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(([, init]) => (init as RequestInit | undefined)?.method === 'DELETE'),
      ).toBe(true),
    );
  });

  it('explains the delete guard when agents still pin the skill', async () => {
    stubApi({
      items: [skill({ name: 'refund-policy', attached_agents: 2 })],
      deleteResponse: new Response(
        JSON.stringify({
          error: {
            code: 'skill_attached',
            message: 'this skill is attached to 2 agents — detach it first',
          },
        }),
        { status: 409, headers: { 'Content-Type': 'application/json' } },
      ),
    });
    mount();
    await screen.findByText('refund-policy');

    openMenu(screen.getByRole('button', { name: 'Actions for refund-policy' }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Remove' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Delete' }));

    expect(
      await screen.findByText(/attached to 2 agents — detach it first/),
    ).toBeInTheDocument();
    expect(screen.getByText(/remove this skill from its Skills section first/)).toBeInTheDocument();
  });

  it('renders the same set in both views and remembers the choice', async () => {
    stubApi({ items: [skill({ name: 'refund-policy' }), skill({ name: 'house-style' })] });
    const { unmount } = mount();
    await screen.findByText('refund-policy');

    fireEvent.click(screen.getByRole('radio', { name: 'Table' }));
    expect(screen.getByRole('table')).toBeInTheDocument();
    expect(screen.getByText('refund-policy')).toBeInTheDocument();
    expect(screen.getByText('house-style')).toBeInTheDocument();
    unmount();

    stubApi({ items: [skill({ name: 'refund-policy' })] });
    mount();
    expect(await screen.findByRole('table')).toBeInTheDocument();
  });

  it('falls back to the table when the stored view is garbage', async () => {
    localStorage.setItem('tamtree.skills.view', '{{{');
    stubApi({ items: [skill({ name: 'refund-policy' })] });
    mount();
    await screen.findByText('refund-policy');
    expect(screen.getByRole('table')).toBeInTheDocument();
  });

  it('polls only while a skill is still being checked', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const fetchMock = stubApi({ items: [skill({ name: 'checking', scan_status: 'pending' })] });
    mount();
    await screen.findByText('checking');
    const afterFirstLoad = fetchMock.mock.calls.length;

    await vi.advanceTimersByTimeAsync(5100);
    await waitFor(() => expect(fetchMock.mock.calls.length).toBeGreaterThan(afterFirstLoad));

    vi.useRealTimers();
  });

  it('does not poll once every skill has settled', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const fetchMock = stubApi({ items: [skill({ name: 'settled', scan_status: 'clean' })] });
    mount();
    await screen.findByText('settled');
    const afterFirstLoad = fetchMock.mock.calls.length;

    await vi.advanceTimersByTimeAsync(15000);
    expect(fetchMock.mock.calls.length).toBe(afterFirstLoad);

    vi.useRealTimers();
  });
});
