import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { AddMemberDialog, type CrewPick } from './AddMemberDialog';
import { CREW_ADD_LEAD_FIRST, CREW_ALREADY_HAS_LEAD } from '../palette-mode';
import type { FlowDefinition, NodeManifest } from '../types';

const LEAD: NodeManifest = {
  name: 'tamtree.agent',
  display_name: 'Agent',
  description: 'A lead agent that delegates to its crew.',
  category: 'AI',
  kind: 'ai_root',
  inputs: [{ name: 'main', type: 'main', required: false }],
  outputs: [{ name: 'main', type: 'main', required: false }],
  params: [],
};
const OTHER: NodeManifest = { ...LEAD, name: 'tamtree.set', display_name: 'Set Fields', kind: 'action', category: 'Data' };

const MANIFESTS = new Map([LEAD, OTHER].map((m) => [m.name, m]));

const AGENTS = [
  { id: 'ag-1', name: 'Billing Specialist', description: 'Invoices, refunds and dunning.' },
  { id: 'ag-2', name: 'Research Analyst', description: null },
];

function definition(withLead: boolean): FlowDefinition {
  return {
    schema_version: '1.0',
    flow_type: 'crew',
    nodes: withLead
      ? [{ id: 'lead', type: 'tamtree.agent', params: {}, position: { x: 0, y: 0 } }]
      : [],
    connections: [],
  } as unknown as FlowDefinition;
}

function setup(withLead = true) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  vi.stubGlobal(
    'fetch',
    vi.fn().mockImplementation(() =>
      Promise.resolve(
        new Response(JSON.stringify({ items: AGENTS }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      ),
    ),
  );
  const onPick = vi.fn<(pick: CrewPick) => void>();
  const onClose = vi.fn();
  render(
    <QueryClientProvider client={client}>
      <AddMemberDialog
        open
        onClose={onClose}
        definition={definition(withLead)}
        manifests={MANIFESTS}
        onPick={onPick}
      />
    </QueryClientProvider>,
  );
  return { onPick, onClose };
}

const dialog = () => screen.getByTestId('add-member-dialog');
/** A card in the grid, not the category row of the same name. */
const card = (name: RegExp) =>
  within(dialog())
    .getAllByRole('button', { name })
    .filter((button) => button.closest('nav') === null)[0];

beforeEach(() => {
  localStorage.clear();
  vi.unstubAllGlobals();
});

describe('AddMemberDialog', () => {
  it('offers the lead, a new agent and your agents', async () => {
    setup();
    expect(within(dialog()).getByRole('heading', { name: 'Lead agent' })).toBeInTheDocument();
    expect(within(dialog()).getByRole('heading', { name: 'Members' })).toBeInTheDocument();
    expect(
      await within(dialog()).findByRole('heading', { name: 'From your agents' }),
    ).toBeInTheDocument();
    expect(card(/Billing Specialist/)).toBeInTheDocument();
  });

  /* A crew has exactly one lead. Disabled with the reason, never
     hidden: "why can't I add another?" has to have an answer on screen. */
  it('refuses a second lead, and says why', () => {
    setup(true);
    const lead = card(/^Agent/);
    expect(lead).toBeDisabled();
    expect(lead).toHaveAttribute('title', CREW_ALREADY_HAS_LEAD);
    expect(within(lead).getByText(CREW_ALREADY_HAS_LEAD)).toBeInTheDocument();
  });

  it('refuses members until there is a lead to delegate from, and says why', async () => {
    setup(false);
    expect(card(/^Agent/)).toBeEnabled();
    const fresh = card(/^New agent/);
    expect(fresh).toBeDisabled();
    expect(fresh).toHaveAttribute('title', CREW_ADD_LEAD_FIRST);
    await waitFor(() => expect(card(/Billing Specialist/)).toBeDisabled());
  });

  it('adds the lead as a flow node, not as a member', () => {
    const { onPick, onClose } = setup(false);
    fireEvent.click(card(/^Agent/));
    expect(onPick).toHaveBeenCalledWith({ kind: 'lead', manifest: LEAD });
    expect(onClose).toHaveBeenCalled();
  });

  /* Every member is based on an agent, so there is no blank member to
     offer. New agent asks the canvas to create one first. */
  it('offers no blank member; New agent asks for an agent to be created', () => {
    const { onPick } = setup();
    expect(within(dialog()).queryByRole('button', { name: /Blank member/ })).toBeNull();
    fireEvent.click(card(/^New agent/));
    expect(onPick).toHaveBeenCalledWith({ kind: 'new-agent' });
  });

  /* The whole point of the "From your agents" section: build "Billing
     Specialist" once and drop it into any crew, in one gesture rather than
     add-then-find-the-picker. */
  it('seeds a member from a workspace agent — name, description and the reference', async () => {
    const { onPick } = setup();
    fireEvent.click(await screen.findByRole('button', { name: /Billing Specialist/ }));
    expect(onPick).toHaveBeenCalledWith({
      kind: 'member',
      seed: {
        name: 'Billing Specialist',
        description: 'Invoices, refunds and dunning.',
        agentId: 'ag-1',
      },
    });
  });

  it('carries no description rather than the word "null" when an agent has none', async () => {
    const { onPick } = setup();
    fireEvent.click(await screen.findByRole('button', { name: /Research Analyst/ }));
    expect((onPick.mock.calls[0][0] as { seed: { description: string } }).seed.description).toBe('');
  });

  it('searches across every section at once', async () => {
    setup();
    await screen.findByRole('button', { name: /Billing Specialist/ });
    fireEvent.change(screen.getByLabelText('Search agents and members'), {
      target: { value: 'billing' },
    });
    expect(within(dialog()).queryByRole('button', { name: /^New agent/ })).toBeNull();
    expect(within(dialog()).queryByRole('button', { name: /^Agent/ })).toBeNull();
    expect(card(/Billing Specialist/)).toBeInTheDocument();
  });

  it('says so when nothing matches', () => {
    setup();
    fireEvent.change(screen.getByLabelText('Search agents and members'), {
      target: { value: 'zzzz' },
    });
    expect(within(dialog()).getByText(/Nothing matches/)).toBeInTheDocument();
  });

  /* A crew's habits and a pipeline's are different habits — six agents at the
     top of the step catalogue would be six rows of noise. */
  it('remembers picks under its own key, not the step catalogue’s', () => {
    setup();
    fireEvent.click(card(/^New agent/));
    expect(localStorage.getItem('tamtree.editor.recent-steps')).toBeNull();
    expect(localStorage.getItem('tamtree.editor.recent-crew')).toContain('member:new-agent');
  });

  it('does not remember a refused pick', () => {
    setup(false);
    fireEvent.click(card(/^New agent/));
    expect(localStorage.getItem('tamtree.editor.recent-crew')).toBeNull();
  });
});
