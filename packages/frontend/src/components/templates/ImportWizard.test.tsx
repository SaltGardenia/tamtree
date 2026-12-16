/**
 * The wizard's Names step. The first case here is the one that
 * matters most — with no collisions the step does not exist, and the install
 * stays the two-click path `TemplatesPage.test.tsx` already covers.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ImportWizard } from './ImportWizard';
import type { TemplateCollision } from '../../lib/api/templates';

const INSPECTION = {
  name: 'support-crew',
  version: '0.1.0',
  description: 'A friendly support crew.',
  resources: [{ kind: 'Flow', name: 'support-crew', display_name: 'Support crew' }],
  credentials: [],
  models: [],
  plugins: [],
  security: {
    skills_scanned_async: [],
    code_nodes: [],
    tools_expected: [],
    policies_installed_as_advisory: [],
  },
};

const IMPORT_RESULT = {
  install_id: 'install-1',
  flows: { 'support-crew': 'flow-9' },
  agents: {},
  skills: {},
  personas: {},
  knowledge_bases: {},
  policies: {},
};

const GATED_AGENT: TemplateCollision = {
  kind: 'agent',
  package_name: 'researcher',
  existing_id: 'agent-existing',
  existing_name: 'researcher',
  match: 'exact',
  reuse: 'gated',
  reuse_blocked_reason: null,
  delta: {
    missing_skills: ['web-search'],
    missing_policies: [],
    persona_conflict: false,
    verdict: 'additive',
  },
  suggested_name: 'researcher (copy)',
};

const PREFERRED_KB: TemplateCollision = {
  kind: 'knowledge_base',
  package_name: 'handbook',
  existing_id: 'kb-existing',
  existing_name: 'Company handbook',
  match: 'normalized',
  reuse: 'preferred',
  reuse_blocked_reason: null,
  delta: null,
  suggested_name: 'Company handbook (copy)',
};

const UNAVAILABLE_SKILL: TemplateCollision = {
  kind: 'skill',
  package_name: 'escalation-basics',
  existing_id: 'skill-existing',
  existing_name: 'escalation-basics',
  match: 'exact',
  reuse: 'unavailable',
  reuse_blocked_reason: 'skills are versioned content',
  delta: null,
  suggested_name: 'escalation-basics (copy)',
};

function stubApi(collisions?: TemplateCollision[]) {
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' },
    });
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
    const path = String(input).split('?')[0];
    if (path.endsWith('/api/templates/inspect'))
      return Promise.resolve(json(collisions ? { ...INSPECTION, collisions } : INSPECTION));
    if (path.endsWith('/api/templates/import')) return Promise.resolve(json(IMPORT_RESULT, 201));
    return Promise.resolve(json({ items: [] }));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

afterEach(() => vi.unstubAllGlobals());

function renderWizard() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ImportWizard source={{ gallery: 'support-crew' }} onClose={() => {}} onViewPackage={() => {}} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

/** The body the wizard POSTed to `/api/templates/import`. */
function importBody(fetchMock: ReturnType<typeof vi.fn>): Record<string, unknown> {
  const call = fetchMock.mock.calls.find(
    ([input, init]) =>
      String(input).endsWith('/api/templates/import') &&
      (init as RequestInit | undefined)?.method === 'POST',
  );
  expect(call).toBeTruthy();
  return JSON.parse(String((call![1] as RequestInit).body)) as Record<string, unknown>;
}

describe('ImportWizard — no collisions', () => {
  it('installs straight from the mapping step, with no Names step and no dispositions', async () => {
    const fetchMock = stubApi();
    renderWizard();

    await screen.findByText('A friendly support crew.');
    expect(screen.queryByRole('button', { name: 'Continue' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Install as drafts' }));

    await waitFor(() => expect(screen.getByText('Template installed')).toBeTruthy());
    expect(importBody(fetchMock).dispositions).toBeUndefined();
  });
});

describe('ImportWizard — Names step', () => {
  it('gates install behind Continue and defaults every collision to rename', async () => {
    const fetchMock = stubApi([GATED_AGENT, UNAVAILABLE_SKILL]);
    renderWizard();

    fireEvent.click(await screen.findByRole('button', { name: 'Continue' }));

    expect(screen.getByText(/2 things in this template share a name/)).toBeTruthy();
    // Rename is the default everywhere, seeded from suggested_name.
    expect(screen.getByRole('radio', { name: /Install a copy, named/ })).toHaveAttribute(
      'aria-checked',
      'true',
    );
    expect(
      (screen.getByLabelText('New name for researcher') as HTMLInputElement).value,
    ).toBe('researcher (copy)');
    // A skill can never be reused, so no reuse option is drawn at all.
    expect(screen.queryByRole('radio', { name: /escalation-basics/ })).toBeNull();
    expect(screen.getByText(/skills are versioned content/)).toBeTruthy();

    fireEvent.change(screen.getByLabelText('New name for researcher'), {
      target: { value: 'researcher v2' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Install as drafts' }));

    await waitFor(() => expect(screen.getByText('Template installed')).toBeTruthy());
    expect(importBody(fetchMock).dispositions).toEqual({
      'agent:researcher': { action: 'rename', name: 'researcher v2' },
      'skill:escalation-basics': { action: 'rename', name: 'escalation-basics (copy)' },
    });
  });

  it('offers reuse as the recommendation for a preferred kind, and sends the target id', async () => {
    const fetchMock = stubApi([PREFERRED_KB]);
    renderWizard();

    fireEvent.click(await screen.findByRole('button', { name: 'Continue' }));
    expect(screen.getByText(/recommended — it has your documents/)).toBeTruthy();

    fireEvent.click(screen.getByRole('radio', { name: /Use my existing/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Install as drafts' }));

    await waitFor(() => expect(screen.getByText('Template installed')).toBeTruthy());
    expect(importBody(fetchMock).dispositions).toEqual({
      'knowledge_base:handbook': {
        action: 'reuse',
        target_id: 'kb-existing',
        apply_delta: false,
      },
    });
  });

  it('never pre-ticks the gated agent delta consent, and carries it once ticked', async () => {
    const fetchMock = stubApi([GATED_AGENT]);
    renderWizard();

    fireEvent.click(await screen.findByRole('button', { name: 'Continue' }));
    fireEvent.click(screen.getByRole('radio', { name: /Use my existing/ }));

    expect(screen.getByText(/Needs 1 skill yours doesn't have: web-search/)).toBeTruthy();
    const consent = screen.getByRole('checkbox', {
      name: /Also add it to my agent/,
    }) as HTMLInputElement;
    expect(consent.checked).toBe(false);

    fireEvent.click(consent);
    fireEvent.click(screen.getByRole('button', { name: 'Install as drafts' }));

    await waitFor(() => expect(screen.getByText('Template installed')).toBeTruthy());
    expect(importBody(fetchMock).dispositions).toEqual({
      'agent:researcher': { action: 'reuse', target_id: 'agent-existing', apply_delta: true },
    });
  });
});
