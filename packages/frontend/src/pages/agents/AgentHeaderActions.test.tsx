import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { NONE, type AgentFormState } from '../../components/attachments/agent-form';
import { ToastProvider } from '../../components/ui';
import { AgentHeaderActions } from './AgentHeaderActions';

const FORM: AgentFormState = {
  name: 'Support Lead',
  description: '',
  instructions: 'Help customers.',
  model_profile_id: NONE,
  persona_id: NONE,
  policy_ids: [],
  skill_version_ids: [],
  tool_ids: [],
  knowledge_base_ids: [],
  allow_general_subagents: false,
  memory_mode: 'long_term',
  model_tier: NONE,
  tool_allow_autonomous: {},
  builtin_tools: [],
  builtin_allow_autonomous: {},
  code_run_approval: 'after_untrusted_content',
};

function body(payload: unknown, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function mount(fetchMock: ReturnType<typeof vi.fn>) {
  vi.stubGlobal('fetch', fetchMock);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={['/agents/a1']}>
          <Routes>
            <Route path="/agents/a1" element={<AgentHeaderActions agentId="a1" form={FORM} />} />
            <Route path="/agents" element={<p>Agents list</p>} />
            <Route path="/agents/:id" element={<p>Duplicated page</p>} />
          </Routes>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

// Radix DropdownMenu opens on pointerdown, not click (AgentsPage.test.tsx
// precedent) — a plain `fireEvent.click` never opens it in jsdom.
function openMenu(trigger: HTMLElement) {
  fireEvent.pointerDown(trigger, { button: 0, pointerType: 'mouse' });
}

describe('AgentHeaderActions', () => {
  it('duplicate: creates "Copy of {name}" and navigates to it', async () => {
    const fetchMock = vi
      .fn()
      .mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
        if (init?.method === 'POST' && String(input) === '/api/agents') {
          const sent = JSON.parse(String(init.body));
          expect(sent.name).toBe('Copy of Support Lead');
          return Promise.resolve(body({ id: 'a2', name: sent.name }, 201));
        }
        return Promise.resolve(body({}));
      });
    mount(fetchMock);
    fireEvent.click(screen.getByRole('button', { name: 'Duplicate' }));
    await screen.findByText('Duplicated page');
  });

  it('duplicate: retries with " 2" on a 409 name collision, once', async () => {
    let posts = 0;
    const fetchMock = vi
      .fn()
      .mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
        if (init?.method === 'POST' && String(input) === '/api/agents') {
          posts += 1;
          const sent = JSON.parse(String(init.body));
          if (posts === 1) {
            expect(sent.name).toBe('Copy of Support Lead');
            return Promise.resolve(
              body({ code: 'conflict', message: 'name taken' }, 409),
            );
          }
          expect(sent.name).toBe('Copy of Support Lead 2');
          return Promise.resolve(body({ id: 'a2', name: sent.name }, 201));
        }
        return Promise.resolve(body({}));
      });
    mount(fetchMock);
    fireEvent.click(screen.getByRole('button', { name: 'Duplicate' }));
    await screen.findByText('Duplicated page');
    expect(posts).toBe(2);
  });

  it('delete: zero usage is a plain confirm, no typed name required', async () => {
    const fetchMock = vi
      .fn()
      .mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url === '/api/agents/a1/usage') return Promise.resolve(body({ items: [] }));
        if (init?.method === 'DELETE') return Promise.resolve(new Response(null, { status: 204 }));
        return Promise.resolve(body({}));
      });
    mount(fetchMock);
    openMenu(screen.getByRole('button', { name: /More actions/ }));
    fireEvent.click(await screen.findByText('Delete'));
    await screen.findByText('This can’t be undone.');
    expect(screen.queryByLabelText(/Type .* to confirm/)).toBeNull();

    const dialog = screen.getByRole('dialog', { name: 'Delete this agent?' });
    // The confirm button reads "Working…" and stays disabled until the usage
    // query settles (even at zero results) — same non-obvious point as the
    // description text above, `findByRole` here is the wait, not a formality.
    fireEvent.click(await within(dialog).findByRole('button', { name: 'Delete' }));
    await screen.findByText('Agents list');
  });

  it('delete: an agent in use lists the workflows and offers no delete', async () => {
    const deletes: string[] = [];
    const fetchMock = vi
      .fn()
      .mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url === '/api/agents/a1/usage') {
          return Promise.resolve(
            body({
              items: [
                { flow_id: 'f1', name: 'Support triage', flow_type: 'crew', updated_at: '' },
                { flow_id: 'f2', name: 'Escalation crew', flow_type: 'crew', updated_at: '' },
              ],
            }),
          );
        }
        if (init?.method === 'DELETE') deletes.push(url);
        return Promise.resolve(body({}));
      });
    mount(fetchMock);
    openMenu(screen.getByRole('button', { name: /More actions/ }));
    fireEvent.click(await screen.findByText('Delete'));

    const dialog = await screen.findByRole('dialog', { name: 'This agent is in use' });
    expect(
      within(dialog).getByText('2 workflows use it. Pick another agent in each, then delete this one.'),
    ).toBeTruthy();
    expect(within(dialog).getByText('Support triage')).toBeTruthy();
    expect(within(dialog).getByText('Escalation crew')).toBeTruthy();
    expect(within(dialog).queryByRole('button', { name: 'Delete' })).toBeNull();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Done' }));
    expect(deletes).toEqual([]);
  });
});
