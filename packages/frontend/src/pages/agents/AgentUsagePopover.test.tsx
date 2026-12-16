import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import { AgentUsagePopover, flowChangesAgent, referenceLine } from './AgentUsagePopover';

describe('AgentUsagePopover', () => {
  it('says how each place uses the agent', () => {
    expect(referenceLine({ role: 'lead', overridden: [] })).toBe('Lead · uses it as is');
    expect(
      referenceLine({ role: 'member', member_name: 'Researcher', overridden: ['tools', 'instructions'] }),
    ).toBe('Member Researcher · changes Instructions, Tools');
    expect(referenceLine({ role: 'step' })).toBe('Agent step · uses it as is');
    expect(referenceLine({ role: 'lead', overridden: ['builtin_tools'] })).toBe('Lead · changes Built-ins');
  });

  it('counts the workflows that change it beside the total', async () => {
    const items = [
      {
        flow_id: 'f1',
        name: 'Launch crew',
        flow_type: 'crew',
        updated_at: '',
        references: [
          { role: 'lead', member_name: null, overridden: [] },
          { role: 'member', member_name: 'Researcher', overridden: ['instructions'] },
        ],
      },
      // An older server sends no references: it reads as "uses it as is".
      { flow_id: 'f2', name: 'Support crew', flow_type: 'crew', updated_at: '' },
    ];
    expect(flowChangesAgent(items[0] as never)).toBe(true);
    expect(flowChangesAgent(items[1] as never)).toBe(false);
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ items }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      ),
    );
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <AgentUsagePopover agentId="a1" />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const trigger = await screen.findByText(/Used by 2 workflows · 1 of them changes it/);
    fireEvent.click(trigger);
    expect(await screen.findByText('Member Researcher · changes Instructions')).toBeInTheDocument();
    expect(screen.getByText('Lead · uses it as is')).toBeInTheDocument();
  });
});
