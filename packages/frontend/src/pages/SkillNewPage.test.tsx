import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../components/ui';
import type { Skill } from '../lib/api/skills';
import { SkillNewPage } from './SkillNewPage';
import { HeaderHarness } from '../test/header-harness';

/** The shape `GENERATE_SYSTEM_PROMPT`'s few-shot example teaches: every
 *  paragraph and list item on one line. This is the fixture that keeps the
 *  server prompt and the editor's round-trip law honest about each other
 *  — if the prompt ever goes back to hand-wrapped prose, the WYSIWYG assertion
 *  below fails rather than the user silently getting raw mode. */
const GENERATED_MD = [
  '---',
  'name: meeting-notes-style',
  'description: Use when turning a raw meeting transcript into notes someone who missed the meeting can act on.',
  '---',
  '',
  '# Meeting notes',
  '',
  'Open with the decisions. Anything agreed goes in the first three lines, each as a sentence someone could repeat out loud.',
  '',
  'Then list the actions:',
  '',
  '- One line per action, in the form `owner — what — by when`.',
  '- Where a transcript never names an owner, write `owner unassigned` rather than guessing.',
  '',
].join('\n');

/** The same skill written with hand-wrapped paragraphs — what the editor's
 *  guard is for. */
const WRAPPED_MD = [
  '---',
  'name: meeting-notes-style',
  'description: Use when turning a transcript into notes.',
  '---',
  '',
  'Open with the decisions. Anything agreed goes in the first three lines, each as',
  'a sentence someone could repeat out loud.',
  '',
].join('\n');

const created: Skill = {
  id: '01980000-0000-7000-8000-000000000001',
  name: 'meeting-notes-style',
  description: '',
  content_md: GENERATED_MD,
  version: 1,
  skill_version_id: '01980000-0000-7000-8000-0000000000a1',
  scan_status: 'pending',
  scan_findings: [],
  created_at: '2026-08-01T10:00:00Z',
  updated_at: '2026-08-01T10:00:00Z',
  attached_agents: 0,
  source: null,
};

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

/** Generate answers with `markdown`; create answers 201; everything else is an
 *  empty list (the model-profile catalogue). */
function stubApi({ markdown, generateError }: { markdown?: string; generateError?: Response } = {}) {
  const fetchMock = vi.fn().mockImplementation((path: string, init?: RequestInit) => {
    if (path === '/api/skills/generate') {
      return Promise.resolve(
        generateError ??
          json({ skill_markdown: markdown ?? GENERATED_MD, model_used: 'gpt-x', source: 'builtin' }),
      );
    }
    if (path === '/api/skills' && init?.method === 'POST') {
      return Promise.resolve(json(created, 201));
    }
    return Promise.resolve(json({ items: [] }));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function LocationProbe() {
  return <span data-testid="location">{useLocation().pathname}</span>;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={['/skills/new']}>
          <HeaderHarness>
            <LocationProbe />
            <Routes>
              <Route path="/skills/new" element={<SkillNewPage />} />
              <Route path="/skills/:id" element={<p>Detail page</p>} />
            </Routes>
          </HeaderHarness>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const posts = (fetchMock: ReturnType<typeof vi.fn>) =>
  fetchMock.mock.calls.filter(
    ([path, init]) => path === '/api/skills' && (init as RequestInit | undefined)?.method === 'POST',
  );

const createButton = () => screen.getByRole('button', { name: /Create skill|Creating/ });

async function generateDraft() {
  fireEvent.change(screen.getByLabelText('What should this skill teach your agents?'), {
    target: { value: 'Turn a meeting transcript into notes.' },
  });
  fireEvent.click(screen.getByRole('button', { name: /Generate draft/ }));
  await screen.findByText('AI-generated draft — review it, then create');
}

afterEach(() => vi.unstubAllGlobals());

describe('SkillNewPage', () => {
  /* The point of the page: the fields are there on arrival. The modal this
     replaced made you pick "blank page" or "describe it" before showing you
     anything, so choosing to write one by hand was a click that taught you
     nothing. */
  it('lands on the writable form, with the generator offered above it', async () => {
    stubApi();
    mount();

    expect(await screen.findByRole('heading', { name: 'New skill', level: 1 })).toBeTruthy();
    expect(screen.getByLabelText('Name')).toBeTruthy();
    expect(screen.getByLabelText('When should agents use this?')).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Start from a description' })).toBeTruthy();
    // No fork to get through first.
    expect(screen.queryByRole('button', { name: /Blank page/ })).toBeNull();
  });

  /* Two columns, like the page it becomes — the rail is `SkillDetailPage`'s
     rail in the state it will show a second after Create, rather than a blank
     half-wrapper the layout then jumps out of. */
  it('carries the detail page’s rail, in its pre-creation state', async () => {
    stubApi();
    mount();

    expect(await screen.findByRole('heading', { name: 'Where it came from' })).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'In use' })).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Version history' })).toBeTruthy();
    // Nothing generated, so this is what the detail page will read back.
    expect(screen.getByText('Written here')).toBeTruthy();
  });

  it('disables Create until the skill has a name', async () => {
    stubApi();
    mount();

    expect(await screen.findByRole('button', { name: 'Create skill' })).toBeDisabled();
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'refund-policy' } });
    expect(createButton()).toBeEnabled();
  });

  it('creates a hand-written skill with origin "inline" and lands on its detail page', async () => {
    const fetchMock = stubApi();
    mount();

    fireEvent.change(await screen.findByLabelText('Name'), {
      target: { value: 'refund-policy' },
    });
    fireEvent.change(screen.getByLabelText('When should agents use this?'), {
      target: { value: 'When a customer asks for a refund.' },
    });
    fireEvent.click(createButton());

    await waitFor(() => expect(posts(fetchMock)).toHaveLength(1));
    const body = JSON.parse(String((posts(fetchMock)[0][1] as RequestInit).body));
    expect(body.origin).toBe('inline');
    expect(body.content_md).toContain('name: refund-policy');
    expect(body.content_md).toContain('description: When a customer asks for a refund.');

    expect(await screen.findByText('Detail page')).toBeTruthy();
    expect(screen.getByTestId('location')).toHaveTextContent(`/skills/${created.id}`);
  });

  it('A generated draft exists nowhere but the browser until Create', async () => {
    const fetchMock = stubApi();
    mount();
    await screen.findByLabelText('Name');
    await generateDraft();

    // The draft is on screen…
    expect(screen.getByLabelText('Name')).toHaveValue('meeting-notes-style');
    // …and nothing has been created.
    expect(posts(fetchMock)).toHaveLength(0);

    fireEvent.click(createButton());
    await waitFor(() => expect(posts(fetchMock)).toHaveLength(1));
    const body = JSON.parse(String((posts(fetchMock)[0][1] as RequestInit).body));
    expect(body.origin).toBe('generated');
    // Untouched, it saves exactly what the model wrote — byte for byte.
    expect(body.content_md).toBe(GENERATED_MD);
  });

  it('sends the workspace default when no model profile is picked', async () => {
    const fetchMock = stubApi();
    mount();
    await screen.findByLabelText('Name');
    await generateDraft();

    const call = fetchMock.mock.calls.find(([path]) => path === '/api/skills/generate');
    expect(JSON.parse(String((call?.[1] as RequestInit).body))).toEqual({
      prompt: 'Turn a meeting transcript into notes.',
    });
  });

  it('opens the generated draft in the formatted editor, because the prompt asks for prose that survives it', async () => {
    stubApi();
    mount();
    await screen.findByLabelText('Name');
    await generateDraft();

    expect(screen.getByRole('button', { name: 'Raw markdown' })).toHaveAttribute(
      'aria-pressed',
      'false',
    );
  });

  it('opens a hand-wrapped draft as markdown rather than silently reformatting it', async () => {
    stubApi({ markdown: WRAPPED_MD });
    mount();
    await screen.findByLabelText('Name');
    await generateDraft();

    expect(screen.getByRole('button', { name: 'Raw markdown' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    expect(screen.getByText(/uses formatting the visual editor would change/)).toBeInTheDocument();
  });

  it('surfaces a 502 in the server’s own words, with a retry', async () => {
    const fetchMock = stubApi({
      generateError: json(
        {
          error: {
            code: 'generation_failed',
            message: 'The model didn’t return a usable skill. Try rewording your prompt.',
          },
        },
        502,
      ),
    });
    mount();

    fireEvent.change(await screen.findByLabelText('What should this skill teach your agents?'), {
      target: { value: 'something' },
    });
    fireEvent.click(screen.getByRole('button', { name: /Generate draft/ }));

    expect(
      await screen.findByText('The model didn’t return a usable skill. Try rewording your prompt.'),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    await waitFor(() =>
      expect(fetchMock.mock.calls.filter(([path]) => path === '/api/skills/generate')).toHaveLength(
        2,
      ),
    );
    expect(posts(fetchMock)).toHaveLength(0);
  });

  /* The shell bar carries a breadcrumb, the hero carries the back control, and
     the page has exactly one `<h1>` — what `detail-shell-header` and
     `detail-hero-back` enforce in source, proven here at runtime. */
  it('has one h1 and a back control to the listing', async () => {
    stubApi();
    mount();

    await screen.findByRole('heading', { name: 'New skill', level: 1 });
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
    expect(screen.getAllByRole('link', { name: /Skills/ })[0]).toHaveAttribute('href', '/skills');
  });
});
