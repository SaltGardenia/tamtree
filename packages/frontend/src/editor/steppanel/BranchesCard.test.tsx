import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { PortSpec } from '../types';
import { BranchesCard } from './BranchesCard';

vi.mock('../../lib/api/flows', () => ({
  getNodeOutput: vi.fn(),
}));

const { getNodeOutput } = await import('../../lib/api/flows');

const OUTPUTS: PortSpec[] = [
  { name: 'true', type: 'main', required: false },
  { name: 'false', type: 'main', required: false },
];

function card(props: Partial<Parameters<typeof BranchesCard>[0]> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <BranchesCard title="Branches" nodeId="gate" outputs={OUTPUTS} {...props} />
    </QueryClientProvider>,
  );
}

afterEach(() => {
  vi.mocked(getNodeOutput).mockReset();
});

describe('BranchesCard', () => {
  it('names every branch before there is a run to count', () => {
    card();
    expect(screen.getByText('true')).toBeInTheDocument();
    expect(screen.getByText('false')).toBeInTheDocument();
    expect(screen.getByText(/Run the flow to see/)).toBeInTheDocument();
  });

  it('counts a branch that received nothing as 0, not as absent', async () => {
    /* The engine drops empty ports (`IfNode.execute` filters them), so a card
       built from the response alone would silently omit the branch nobody
       took — which is the branch people are looking for. */
    vi.mocked(getNodeOutput).mockResolvedValue({
      node_id: 'gate',
      output_ref: null,
      ports: { true: [{ json: { id: 1 } }, { json: { id: 2 } }] },
    });
    card({ runId: 'run_1' });

    // Twice: the row for `true`, and the card's total. The row for `false` is
    // the assertion that matters — it exists, and it says zero.
    expect(await screen.findAllByText('2 items')).toHaveLength(2);
    expect(screen.getByText('0 items')).toBeInTheDocument();
    expect(screen.queryByText(/Run the flow to see/)).not.toBeInTheDocument();
  });

  it('says one item, not 1 items', async () => {
    vi.mocked(getNodeOutput).mockResolvedValue({
      node_id: 'gate',
      output_ref: null,
      ports: { true: [{ json: {} }] },
    });
    card({ runId: 'run_1' });
    expect(await screen.findAllByText('1 item')).not.toHaveLength(0);
  });

  it('says so when the run could not be read', async () => {
    vi.mocked(getNodeOutput).mockRejectedValue(new Error('gone'));
    card({ runId: 'run_1' });
    expect(await screen.findByText(/Couldn’t load/)).toBeInTheDocument();
  });

  it('renders nothing for a step that declares no outputs', () => {
    const { container } = card({ outputs: [] });
    expect(container).toBeEmptyDOMElement();
  });
});
