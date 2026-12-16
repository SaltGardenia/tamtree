import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { SkillImportDialog, importedSummary } from './SkillImportDialog';
import type { Skill } from '../../lib/api/skills';

const skill = (name: string): Skill => ({
  id: '01980000-0000-7000-8000-000000000001',
  name,
  description: '',
  content_md: `---\nname: ${name}\ndescription: x\n---\n\nbody`,
  version: 1,
  skill_version_id: '01980000-0000-7000-8000-0000000000a1',
  scan_status: 'pending',
  scan_findings: [],
  created_at: '2026-08-01T10:00:00Z',
  updated_at: '2026-08-01T10:00:00Z',
  attached_agents: 0,
  source: null,
});

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const credential = (id: string, name: string, type = 'basic_auth') => ({
  id,
  name,
  type,
  has_secret: true,
  created_at: '2026-08-01T10:00:00Z',
  updated_at: '2026-08-01T10:00:00Z',
});

/** The dialog lists credentials as well as importing, so every test needs
 *  `/api/credentials` answered — and no test may assume the import is call 0. */
function stubApi(
  items: ReturnType<typeof credential>[],
  handler: (path: string, init: RequestInit) => Response = () => json({}),
) {
  const fetchMock = vi.fn((path: string, init: RequestInit) =>
    Promise.resolve(path === '/api/credentials' ? json({ items }) : handler(path, init)),
  );
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

/** The calls that changed something — the credential listing is a GET. */
function writes(fetchMock: ReturnType<typeof stubApi>): [string, RequestInit][] {
  return fetchMock.mock.calls.filter(
    ([, init]) => (init as RequestInit | undefined)?.method === 'POST',
  ) as [string, RequestInit][];
}

function bodyOf(call: [string, RequestInit]): Record<string, unknown> {
  return JSON.parse(String(call[1].body)) as Record<string, unknown>;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <SkillImportDialog isOpen onClose={() => {}} />
      </QueryClientProvider>
    </MemoryRouter>,
  );
}

/** Radix Select drives itself with pointer capture and `scrollIntoView`, neither
 *  of which jsdom implements. */
function enableSelects() {
  Element.prototype.hasPointerCapture = () => false;
  Element.prototype.releasePointerCapture = () => {};
  Element.prototype.scrollIntoView = () => {};
}

/** Radix Tabs switches on mousedown, not click. */
function selectTab(name: string) {
  const tab = screen.getByRole('tab', { name });
  fireEvent.mouseDown(tab, { button: 0 });
  fireEvent.click(tab);
}

afterEach(() => vi.unstubAllGlobals());

describe('SkillImportDialog', () => {
  it('imports from a git URL with the branch and folder as source config', async () => {
    const fetchMock = stubApi([], () =>
      json({ created: ['humanizer'], updated: [], items: [skill('humanizer')] }, 201),
    );
    mount();

    fireEvent.change(screen.getByLabelText('Repository URL'), {
      target: { value: 'https://github.com/blader/humanizer' },
    });
    fireEvent.change(screen.getByLabelText('Branch or tag'), { target: { value: 'main' } });
    fireEvent.change(screen.getByLabelText('Folder'), { target: { value: 'skills' } });
    fireEvent.click(screen.getByRole('button', { name: 'Import from Git' }));

    await screen.findByText('Imported 1 skill — they’re being safety-checked now.');
    const [path, init] = writes(fetchMock)[0];
    expect(path).toBe('/api/skills/import-source');
    // No `credential_id` key at all: a public import must put exactly the bytes
    // on the wire it did before credentials existed.
    expect(JSON.parse(String(init.body))).toEqual({
      source: 'git',
      config: { url: 'https://github.com/blader/humanizer', ref: 'main', path: 'skills' },
    });
    expect(screen.getByText('New: humanizer')).toBeInTheDocument();
  });

  it('refuses a non-https URL before it ever reaches the server', () => {
    const fetchMock = stubApi([]);
    mount();

    fireEvent.change(screen.getByLabelText('Repository URL'), {
      target: { value: 'git@github.com:blader/humanizer.git' },
    });

    expect(screen.getByText('Only https:// repository URLs can be imported.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Import from Git' })).toBeDisabled();
    expect(writes(fetchMock)).toHaveLength(0);
  });

  it('surfaces the server’s plain-language git failure', async () => {
    stubApi([], () =>
      json(
        { error: { code: 'skill_source_error', message: 'could not reach that repository' } },
        422,
      ),
    );
    mount();

    fireEvent.change(screen.getByLabelText('Repository URL'), {
      target: { value: 'https://github.com/nope/nope' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Import from Git' }));

    expect(await screen.findByText('could not reach that repository')).toBeInTheDocument();
  });

  it('uploads each file on its own row, so one bad file does not stop the rest', async () => {
    const fetchMock = stubApi([], (_path, init) => {
      const body = JSON.parse(String(init.body)) as { content_md: string; origin: string };
      if (body.content_md.startsWith('---')) return json(skill('good-skill'), 201);
      return json(
        {
          error: {
            code: 'validation_error',
            message: "SKILL.md must start with a '---' frontmatter block declaring 'name'",
          },
        },
        422,
      );
    });
    mount();
    selectTab('Upload files');

    fireEvent.change(screen.getByLabelText('Markdown files'), {
      target: {
        files: [
          new File(['---\nname: good-skill\ndescription: x\n---\n\nbody'], 'good.md'),
          new File(['no frontmatter here'], 'bad.md'),
        ],
      },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Import 2 files' }));

    expect(await screen.findByText('Imported as “good-skill”')).toBeInTheDocument();
    expect(
      screen.getByText("SKILL.md must start with a '---' frontmatter block declaring 'name'"),
    ).toBeInTheDocument();
    expect(bodyOf(writes(fetchMock)[0]).origin).toBe('upload');
  });

  it('says so when a selection is trimmed to the upload limit', () => {
    // Keeping the first 20 of 30 in silence is the worst version of this: the
    // import reports success and ten files were never read.
    mount();
    selectTab('Upload files');

    fireEvent.change(screen.getByLabelText('Markdown files'), {
      target: {
        files: Array.from(
          { length: 23 },
          (_, index) => new File([`---\nname: s${index}\n---\n\nbody`], `s${index}.md`),
        ),
      },
    });

    expect(screen.getByText(/Only the first 20 of your 23 files/)).toBeInTheDocument();
    expect(screen.getByText(/Bring the other 3 over in a second batch/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Import 20 files' })).toBeInTheDocument();
  });

  it('gives same-named files from different folders distinct rows', async () => {
    // Picking `a/SKILL.md` and `b/SKILL.md` is the ordinary case for the
    // skill-per-directory layout, and `file` is only the basename — so keying
    // the rows on it collides. React tolerates a duplicate key on first paint
    // and complains, which is the observable worth pinning.
    const warn = vi.spyOn(console, 'error').mockImplementation(() => {});
    let created = 0;
    stubApi([], () => json(skill(created++ === 0 ? 'first' : 'second'), 201));
    mount();
    selectTab('Upload files');

    fireEvent.change(screen.getByLabelText('Markdown files'), {
      target: {
        files: [
          new File(['---\nname: first\n---\n\nbody'], 'SKILL.md'),
          new File(['---\nname: second\n---\n\nbody'], 'SKILL.md'),
        ],
      },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Import 2 files' }));

    expect(await screen.findByText('Imported as “first”')).toBeInTheDocument();
    expect(screen.getByText('Imported as “second”')).toBeInTheDocument();
    expect(screen.getAllByText('SKILL.md')).toHaveLength(2);
    expect(warn.mock.calls.flat().join(' ')).not.toMatch(/same key|duplicate key/i);
    warn.mockRestore();
  });

  it('creates a pasted document with origin "paste" — never a forged git cue', async () => {
    const fetchMock = stubApi([], () => json(skill('pasted-skill'), 201));
    mount();
    selectTab('Paste');

    fireEvent.change(screen.getByLabelText('SKILL.md'), {
      target: { value: '---\nname: pasted-skill\ndescription: x\n---\n\nbody' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Import skill' }));

    await waitFor(() => expect(writes(fetchMock)).toHaveLength(1));
    expect(bodyOf(writes(fetchMock)[0]).origin).toBe('paste');
    expect(await screen.findByText(/Imported 1 skill/)).toBeInTheDocument();
  });

  it('names the marketplace escape hatch without offering a registry tab', () => {
    stubApi([]);
    mount();
    expect(
      screen.getByText(/Marketplace pages usually point at a GitHub repository/),
    ).toBeInTheDocument();
    expect(screen.queryByRole('tab', { name: /marketplace/i })).toBeNull();
  });
});

describe('SkillImportDialog — private repositories', () => {
  it('sends the chosen credential as an id beside the config, never inside it', async () => {
    enableSelects();
    const fetchMock = stubApi(
      [credential('01980000-0000-7000-8000-0000000000c1', 'GitHub read-only')],
      () => json({ created: ['internal'], updated: [], items: [skill('internal')] }, 201),
    );
    mount();

    fireEvent.change(screen.getByLabelText('Repository URL'), {
      target: { value: 'https://github.com/acme/internal' },
    });
    fireEvent.pointerDown(await screen.findByLabelText('Credential'), {
      button: 0,
      pointerType: 'mouse',
    });
    fireEvent.click(await screen.findByRole('option', { name: 'GitHub read-only' }));
    fireEvent.click(screen.getByRole('button', { name: 'Import from Git' }));

    await screen.findByText(/Imported 1 skill/);
    // Top level, not `config`: the server resolves the id and injects the secret
    // itself, and a `credential` key from the client would be a way in.
    expect(bodyOf(writes(fetchMock)[0])).toEqual({
      source: 'git',
      config: { url: 'https://github.com/acme/internal', ref: '', path: '' },
      credential_id: '01980000-0000-7000-8000-0000000000c1',
    });
  });

  it('offers only basic_auth credentials — git over https is basic auth', async () => {
    enableSelects();
    stubApi([
      credential('01980000-0000-7000-8000-0000000000c1', 'GitHub read-only'),
      credential('01980000-0000-7000-8000-0000000000c2', 'Slack bot', 'bearer'),
      credential('01980000-0000-7000-8000-0000000000c3', 'Drive', 'oauth2'),
    ]);
    mount();

    fireEvent.pointerDown(await screen.findByLabelText('Credential'), {
      button: 0,
      pointerType: 'mouse',
    });

    expect(await screen.findByRole('option', { name: 'GitHub read-only' })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: 'Slack bot' })).toBeNull();
    expect(screen.queryByRole('option', { name: 'Drive' })).toBeNull();
  });

  it('tells a workspace with no basic_auth credential where to make one', async () => {
    // An empty dropdown is the failure mode this replaces: it says a choice
    // exists and gives the user nothing to do about it.
    stubApi([credential('01980000-0000-7000-8000-0000000000c2', 'Slack bot', 'bearer')]);
    mount();

    expect(await screen.findByText(/To import a private one, save a/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Credentials' })).toHaveAttribute(
      'href',
      '/credentials',
    );
    expect(screen.queryByLabelText('Credential')).toBeNull();
  });

  it('refuses a URL carrying a token and points at the picker', () => {
    const fetchMock = stubApi([credential('01980000-0000-7000-8000-0000000000c1', 'GitHub')]);
    mount();

    fireEvent.change(screen.getByLabelText('Repository URL'), {
      target: { value: 'https://ghp_supersecret@github.com/acme/internal.git' },
    });

    const message = screen.getByText(/Remove the username or token before/);
    expect(message).toBeInTheDocument();
    expect(message.textContent).not.toContain('ghp_supersecret');
    expect(screen.getByRole('button', { name: 'Import from Git' })).toBeDisabled();
    expect(writes(fetchMock)).toHaveLength(0);
  });

  it('leaves an “@” outside the authority alone — a ref may contain one', () => {
    stubApi([]);
    mount();

    fireEvent.change(screen.getByLabelText('Repository URL'), {
      target: { value: 'https://github.com/acme/internal.git?ref=v1@2' },
    });

    expect(screen.queryByText(/Remove the username or token before/)).toBeNull();
    expect(screen.getByRole('button', { name: 'Import from Git' })).toBeEnabled();
  });
});

describe('importedSummary', () => {
  it('counts created and updated together and pluralises', () => {
    expect(importedSummary({ created: ['a'], updated: [], items: [] })).toContain('1 skill —');
    expect(importedSummary({ created: ['a'], updated: ['b'], items: [] })).toContain('2 skills —');
  });
});
