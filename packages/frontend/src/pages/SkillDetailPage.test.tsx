import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../components/ui';

import type { Skill, SkillSource, SkillVersionSummary } from '../lib/api/skills';
import { SkillDetailPage } from './SkillDetailPage';
import { HeaderHarness } from '../test/header-harness';

const SKILL_ID = '01980000-0000-7000-8000-000000000001';

/** A humanizer-shaped document: extra frontmatter keys the strict parser
 *  ignores, which is exactly what the round-trip law has to preserve on an untouched save. */
const STORED_MD = [
  '---',
  'name: humanizer',
  'description: Rewrite AI-sounding prose so it reads like a person wrote it.',
  'version: 2.8.2',
  'license: MIT',
  '---',
  '',
  '# Humanizer',
  '',
  '- Cut hedging',
  '- Vary sentence length',
  '',
].join('\n');

const skill = (overrides: Partial<Skill> = {}): Skill => ({
  id: SKILL_ID,
  name: 'humanizer',
  description: 'Rewrite AI-sounding prose so it reads like a person wrote it.',
  content_md: STORED_MD,
  version: 3,
  skill_version_id: '01980000-0000-7000-8000-000000000010',
  scan_status: 'clean',
  scan_findings: [],
  created_at: '2026-07-07T10:00:00Z',
  updated_at: '2026-07-07T10:00:00Z',
  attached_agents: 0,
  source: null,
  ...overrides,
});

const gitSource = (overrides: Partial<SkillSource> = {}): SkillSource => ({
  kind: 'git',
  repo_url: 'https://github.com/blader/humanizer.git',
  repo_ref: 'main',
  repo_path: '',
  upstream_state: 'current',
  last_checked_at: '2026-08-05T10:00:00Z',
  credential_bound: false,
  credential_name: null,
  ...overrides,
});

const version = (overrides: Partial<SkillVersionSummary> = {}): SkillVersionSummary => ({
  version: 3,
  skill_version_id: '01980000-0000-7000-8000-000000000010',
  description: 'Rewrite AI-sounding prose.',
  scan_status: 'clean',
  created_at: '2026-07-07T10:00:00Z',
  is_active: true,
  ...overrides,
});

function openMenu(trigger: HTMLElement) {
  fireEvent.pointerDown(trigger, { button: 0, pointerType: 'mouse' });
}

interface StubOptions {
  items: Skill[];
  versions?: SkillVersionSummary[];
  deleteResponse?: Response;
  onPatch?: (body: { content_md: string }) => void;
}

function stubApi({ items, versions = [version()], deleteResponse, onPatch }: StubOptions) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === 'DELETE') {
      return Promise.resolve(deleteResponse ?? new Response(null, { status: 204 }));
    }
    if (init?.method === 'PATCH') {
      const body = JSON.parse(String(init.body)) as { content_md: string };
      onPatch?.(body);
      return Promise.resolve(
        new Response(JSON.stringify(skill({ ...items[0], content_md: body.content_md, version: 4 })), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    }
    if (init?.method === 'POST' && url.includes('/restore')) {
      return Promise.resolve(
        new Response(JSON.stringify(skill({ ...items[0], version: 4, scan_status: 'pending' })), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    }
    if (url.endsWith('/check-upstream')) {
      return Promise.resolve(
        new Response(
          JSON.stringify({
            state: 'update_available',
            imported_commit_sha: 'aaa',
            upstream_commit_sha: 'bbb',
            checked_at: '2026-08-08T10:00:00Z',
            throttled: false,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      );
    }
    if (url.endsWith('/preview-update')) {
      return Promise.resolve(
        new Response(
          JSON.stringify({
            current_md: STORED_MD,
            upstream_md: `${STORED_MD}- Prefer short words\n`,
            upstream_commit: 'bbb',
            unchanged: false,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      );
    }
    if (/\/versions\/\d+$/.test(url)) {
      return Promise.resolve(
        new Response(
          JSON.stringify({ ...version({ version: 2, is_active: false }), content_md: STORED_MD, scan_findings: [] }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      );
    }
    if (url.endsWith('/versions')) {
      return Promise.resolve(
        new Response(JSON.stringify({ items: versions }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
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

function mount(id = SKILL_ID) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={[`/skills/${id}`]}>
          <HeaderHarness>
            <Routes>
              <Route path="/skills/:id" element={<SkillDetailPage />} />
              <Route path="/skills" element={<div>Skills list</div>} />
            </Routes>
          </HeaderHarness>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('SkillDetailPage', () => {
  it('splits the stored document into the three fields it is made of', async () => {
    stubApi({ items: [skill()] });
    mount();

    expect(await screen.findByLabelText('Name')).toHaveValue('humanizer');
    expect(screen.getByLabelText('When should agents use this?')).toHaveValue(
      'Rewrite AI-sounding prose so it reads like a person wrote it.',
    );
    // The body reaches the WYSIWYG parsed, not as source text.
    expect(screen.getByRole('heading', { name: 'Humanizer' })).toBeInTheDocument();
  });

  it('shows the safety verdict in plain language', async () => {
    stubApi({
      items: [
        skill({
          scan_status: 'quarantined',
          scan_findings: [
            { rule: 'aws_access_key_id', detail: 'matches the aws access key id pattern', severity: 'block' },
          ],
        }),
      ],
    });
    mount();

    // The hero's status dot says what the server decided; the report says what
    // that means for the reader.
    expect(await screen.findByText('Quarantined')).toBeInTheDocument();
    expect(screen.getByText('Blocked')).toBeInTheDocument();
    expect(screen.getByText('An AWS access key is written into this skill')).toBeInTheDocument();
    expect(screen.getByText(/There’s no override/)).toBeInTheDocument();
  });

  it('hides the save bar until something actually changes', async () => {
    stubApi({ items: [skill()] });
    mount();
    await screen.findByLabelText('Name');

    expect(screen.queryByRole('region', { name: 'Unsaved changes' })).not.toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'humanizer-2' } });
    expect(await screen.findByRole('region', { name: 'Unsaved changes' })).toBeInTheDocument();
    // Save lives in the sticky hero now, so it is on screen from the start —
    // what an edit changes is whether it can be pressed.
    expect(screen.getByRole('button', { name: 'Save changes' })).toBeEnabled();
  });

  it('opening a skill and saving it back is not even reachable while untouched', async () => {
    stubApi({ items: [skill()] });
    mount();
    await screen.findByLabelText('Name');

    // Nothing was edited, so there is nothing to save: the bar never appears,
    // Save is disabled, and the stored string cannot be rewritten by looking at
    // it. The guarantee is the same one it always was — the button moved into
    // the hero, so "unreachable" is now "cannot be pressed" rather than "is not
    // rendered".
    expect(screen.getByRole('button', { name: 'Save changes' })).toBeDisabled();

    // Edit, then undo the edit by hand — still clean, still nothing to save.
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'humanize' } });
    expect(await screen.findByRole('region', { name: 'Unsaved changes' })).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'humanizer' } });
    await waitFor(() =>
      expect(screen.queryByRole('region', { name: 'Unsaved changes' })).not.toBeInTheDocument(),
    );
    expect(screen.getByRole('button', { name: 'Save changes' })).toBeDisabled();
  });

  it('composes the frontmatter back on save, and only then drops unknown keys', async () => {
    const patched: { content_md: string }[] = [];
    stubApi({ items: [skill()], onPatch: (body) => patched.push(body) });
    mount();
    await screen.findByLabelText('Name');

    fireEvent.change(screen.getByLabelText('When should agents use this?'), {
      target: { value: 'Use when a draft reads like a press release.' },
    });
    fireEvent.click(await screen.findByRole('button', { name: 'Save changes' }));

    await waitFor(() => expect(patched).toHaveLength(1));
    expect(patched[0].content_md).toContain('name: humanizer');
    expect(patched[0].content_md).toContain(
      'description: Use when a draft reads like a press release.',
    );
    expect(patched[0].content_md).toContain('- Cut hedging');
    // Documented loss, and only once a field was actually edited.
    expect(patched[0].content_md).not.toContain('version: 2.8.2');
  });

  it('discards back to the stored document', async () => {
    stubApi({ items: [skill()] });
    mount();
    await screen.findByLabelText('Name');

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'something else' } });
    fireEvent.click(await screen.findByRole('button', { name: 'Discard' }));

    await waitFor(() => expect(screen.getByLabelText('Name')).toHaveValue('humanizer'));
    expect(screen.queryByRole('region', { name: 'Unsaved changes' })).not.toBeInTheDocument();
  });

  it('offers a raw-markdown escape hatch over the body', async () => {
    stubApi({ items: [skill()] });
    mount();
    await screen.findByLabelText('Name');

    fireEvent.click(screen.getByRole('button', { name: 'Raw markdown' }));
    const raw = screen.getByRole('textbox', { name: 'Instructions' });
    expect(raw.tagName).toBe('TEXTAREA');
    expect((raw as HTMLTextAreaElement).value).toContain('# Humanizer');
  });

  it('names where a git-imported skill came from, read-only', async () => {
    stubApi({ items: [skill({ source: gitSource({ upstream_state: 'update_available' }) })] });
    mount();

    expect(await screen.findByText('Where it came from')).toBeInTheDocument();
    expect(screen.getByText('github.com/blader/humanizer')).toBeInTheDocument();
    expect(screen.getByText('main')).toBeInTheDocument();
    expect(screen.getByText('A newer version is available upstream.')).toBeInTheDocument();
  });

  it('names the bound credential, and nothing else about it', async () => {
    stubApi({
      items: [
        skill({
          source: gitSource({ credential_bound: true, credential_name: 'GitHub read-only' }),
        }),
      ],
    });
    mount();

    expect(await screen.findByText('Credential')).toBeInTheDocument();
    expect(screen.getByText('GitHub read-only')).toBeInTheDocument();
    // A name is the whole of it: no id, no masked secret, no "reveal" that
    // suggests there is something here to read.
    expect(screen.queryByText(/•••|\*\*\*|Reveal/)).toBeNull();
  });

  it('says a deleted credential is why updates stopped, and that the fix is a re-import', async () => {
    // There is no attach-to-existing endpoint by decision, so the message must
    // not offer one — and "could not reach" would send the user to their VPN.
    stubApi({
      items: [skill({ source: gitSource({ credential_bound: true, credential_name: null }) })],
    });
    mount();

    expect(await screen.findByText(/has been deleted/)).toBeInTheDocument();
    expect(screen.getByText(/Import the skill again with a current one/)).toBeInTheDocument();
    expect(screen.queryByText('Credential')).toBeNull();
  });

  it('says nothing about credentials for a public repository', async () => {
    stubApi({ items: [skill({ source: gitSource() })] });
    mount();

    await screen.findByText('Where it came from');
    expect(screen.queryByText('Credential')).toBeNull();
    expect(screen.queryByText(/has been deleted/)).toBeNull();
  });

  it('hints at re-importing when the skill predates update tracking', async () => {
    stubApi({
      items: [skill({ source: gitSource({ last_checked_at: null, upstream_state: 'unknown' }) })],
    });
    mount();
    expect(await screen.findByText(/Imported before update tracking/)).toBeInTheDocument();
  });

  it('calls out an available update and opens the review before changing anything', async () => {
    const fetchMock = stubApi({
      items: [skill({ source: gitSource({ upstream_state: 'update_available' }) })],
    });
    mount();

    expect(
      await screen.findByText('A newer version is available from github.com/blader/humanizer'),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Review update' }));

    expect(await screen.findByRole('dialog', { name: 'Update “humanizer”?' })).toBeInTheDocument();
    expect(await screen.findByText('- Prefer short words')).toBeInTheDocument();
    // Nothing was imported by looking.
    expect(
      fetchMock.mock.calls.some(([path]) => String(path).endsWith('/import-update')),
    ).toBe(false);
  });

  it('re-checks the repository on request, skipping the daily throttle', async () => {
    const fetchMock = stubApi({ items: [skill({ source: gitSource() })] });
    mount();
    await screen.findByLabelText('Name');

    openMenu(screen.getByRole('button', { name: 'More actions for humanizer' }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Check for updates' }));

    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(([path]) => String(path).endsWith('/check-upstream')),
      ).toBe(true),
    );
    const [, init] = fetchMock.mock.calls.find(([path]) =>
      String(path).endsWith('/check-upstream'),
    )!;
    expect(JSON.parse(String((init as RequestInit).body))).toEqual({ force: true });
  });

  it('offers no update controls for a skill that was never imported', async () => {
    stubApi({ items: [skill()] });
    mount();
    await screen.findByLabelText('Name');

    openMenu(screen.getByRole('button', { name: 'More actions for humanizer' }));
    expect(await screen.findByRole('menuitem', { name: 'Refine with AI' })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: 'Check for updates' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Review update' })).toBeNull();
  });

  it('says nothing has attached it rather than showing a zero', async () => {
    stubApi({ items: [skill({ attached_agents: 0 })] });
    mount();
    expect(await screen.findByText('No published agent has attached this skill yet')).toBeInTheDocument();
  });

  it('lists versions and restores one after confirming', async () => {
    const fetchMock = stubApi({
      items: [skill()],
      versions: [version(), version({ version: 2, is_active: false, scan_status: 'clean' })],
    });
    mount();
    await screen.findByLabelText('Name');

    fireEvent.click(await screen.findByRole('button', { name: /^v2 ·/ }));
    const restoreButton = await screen.findByRole('button', { name: 'Restore this version' });
    await waitFor(() => expect(restoreButton).toBeEnabled());
    fireEvent.click(restoreButton);

    expect(await screen.findByText('Restore version 2?')).toBeInTheDocument();
    expect(screen.getByText(/agents keep the version they pinned/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Restore' }));
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(([url]) => String(url).endsWith('/versions/2/restore')),
      ).toBe(true),
    );
  });

  it('deletes from the overflow menu, after confirming, and returns to the list', async () => {
    const fetchMock = stubApi({ items: [skill()] });
    mount();
    await screen.findByLabelText('Name');

    openMenu(screen.getByRole('button', { name: 'More actions for humanizer' }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Delete skill' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Delete' }));

    expect(await screen.findByText('Skills list')).toBeInTheDocument();
    expect(
      fetchMock.mock.calls.some(([, init]) => (init as RequestInit | undefined)?.method === 'DELETE'),
    ).toBe(true);
  });

  it('explains the delete guard instead of failing silently', async () => {
    stubApi({
      items: [skill({ attached_agents: 2 })],
      deleteResponse: new Response(
        JSON.stringify({
          error: { code: 'skill_attached', message: 'this skill is attached to 2 agents — detach it first' },
        }),
        { status: 409, headers: { 'Content-Type': 'application/json' } },
      ),
    });
    mount();
    await screen.findByLabelText('Name');

    openMenu(screen.getByRole('button', { name: 'More actions for humanizer' }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Delete skill' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Delete' }));

    expect(await screen.findByText(/attached to 2 agents — detach it first/)).toBeInTheDocument();
  });

  it('shows a not-found message for an unknown id', async () => {
    stubApi({ items: [] });
    mount('does-not-exist');
    expect(
      await screen.findByText('This skill doesn’t exist, or it was removed.'),
    ).toBeInTheDocument();
  });

  it('keeps the editor usable when the stored document will not parse', async () => {
    stubApi({ items: [skill({ content_md: 'no frontmatter at all' })] });
    mount();

    expect(await screen.findByLabelText('Name')).toHaveValue('humanizer');
    fireEvent.click(screen.getByRole('button', { name: 'Raw markdown' }));
    expect(screen.getByRole('textbox', { name: 'Instructions' })).toHaveValue(
      'no frontmatter at all',
    );
  });
});
