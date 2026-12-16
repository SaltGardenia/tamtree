import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { NEUTRAL_AGENT_INSTRUCTIONS } from './create-agent-in-place';
import { NewMemberAgentDialog } from './NewMemberAgentDialog';

const json = (body: unknown, status = 200) =>
  Promise.resolve(
    new Response(JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' },
    }),
  );

function setup(createStatus = 201) {
  const onCreated = vi.fn();
  const onClose = vi.fn();
  const fetchMock = vi.fn((url: string, init?: RequestInit) => {
    if (url.startsWith('/api/agents') && init?.method === 'POST') {
      return createStatus === 201
        ? json({ id: 'ag-new', name: JSON.parse(String(init.body)).name }, 201)
        : json({ error: { code: 'internal', message: 'boom' } }, createStatus);
    }
    return json({ items: [] });
  });
  vi.stubGlobal('fetch', fetchMock);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  // The canvas has the agents list cached; the free-name pick reads it.
  client.setQueryData(['agents'], { items: [{ id: 'ag-1', name: 'Researcher' }] });
  render(
    <QueryClientProvider client={client}>
      <NewMemberAgentDialog open onClose={onClose} onCreated={onCreated} />
    </QueryClientProvider>,
  );
  const post = () => {
    const call = fetchMock.mock.calls.find(([, init]) => init?.method === 'POST');
    return call ? JSON.parse(String(call[1]?.body)) : null;
  };
  return { onCreated, onClose, post };
}

describe('NewMemberAgentDialog', () => {
  it('needs a name before it creates anything', () => {
    setup();
    expect(screen.getByRole('button', { name: 'Create and add' })).toBeDisabled();
  });

  it('creates an agent from the name, description and instructions, and adds the member', async () => {
    const { onCreated, onClose, post } = setup();
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Researcher' } });
    fireEvent.change(screen.getByLabelText('Description'), {
      target: { value: 'Finds sources' },
    });
    fireEvent.change(screen.getByLabelText('Instructions'), {
      target: { value: 'Cite everything.' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Create and add' }));

    await waitFor(() =>
      expect(onCreated).toHaveBeenCalledWith({
        // The member keeps the typed name; the agent took the next free one.
        name: 'Researcher',
        description: 'Finds sources',
        agentId: 'ag-new',
      }),
    );
    expect(post()).toEqual({
      name: 'Researcher 2',
      description: 'Finds sources',
      instructions: 'Cite everything.',
    });
    expect(onClose).toHaveBeenCalled();
  });

  it('starts on neutral instructions when none are given, never the lead sentence', async () => {
    const { onCreated, post } = setup();
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Writer' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create and add' }));
    await waitFor(() => expect(onCreated).toHaveBeenCalled());
    expect(post()).toEqual({ name: 'Writer', instructions: NEUTRAL_AGENT_INSTRUCTIONS });
  });

  it('says so and stays open when the create fails', async () => {
    const { onCreated, onClose } = setup(500);
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Writer' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create and add' }));
    expect(await screen.findByText('Couldn’t create the agent. Try again.')).toBeInTheDocument();
    expect(onCreated).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
  });
});
