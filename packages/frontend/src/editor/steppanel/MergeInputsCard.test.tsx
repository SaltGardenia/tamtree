import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { PortSpec } from '../types';
import { MergeInputsCard } from './MergeInputsCard';

vi.mock('../../lib/api/flows', () => ({
  getNodeOutput: vi.fn(),
}));

const { getNodeOutput } = await import('../../lib/api/flows');

const INPUTS: PortSpec[] = [
  { name: 'main', type: 'main', required: false },
  { name: 'secondary', type: 'main', required: false },
];

function card(props: Partial<Parameters<typeof MergeInputsCard>[0]> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MergeInputsCard
        title="Inputs"
        inputs={INPUTS}
        sources={[
          { port: 'main', from: 'fetch' },
          { port: 'secondary', from: 'lookup' },
        ]}
        {...props}
      />
    </QueryClientProvider>,
  );
}

afterEach(() => {
  vi.mocked(getNodeOutput).mockReset();
});

describe('MergeInputsCard', () => {
  it('names which step is on which input', () => {
    // The thing you would otherwise trace by eye across two edges.
    card();
    expect(screen.getByText('main')).toBeInTheDocument();
    expect(screen.getByText('fetch')).toBeInTheDocument();
    expect(screen.getByText('secondary')).toBeInTheDocument();
    expect(screen.getByText('lookup')).toBeInTheDocument();
  });

  it('calls out an input with nothing connected to it', () => {
    /* A merge missing a branch produces exactly half its items, and until this
       card nothing anywhere said why. */
    card({ sources: [{ port: 'main', from: 'fetch' }] });
    expect(screen.getByText(/Nothing is connected to this input/)).toBeInTheDocument();
  });

  it('prefers pinned data over a run, and says which it used', () => {
    card({
      runId: 'run_1',
      pinnedData: { fetch: [{ json: { a: 1 } }, { json: { a: 2 } }] },
      sources: [{ port: 'main', from: 'fetch' }],
    });
    expect(screen.getByText('2 items · pinned')).toBeInTheDocument();
    // Pinned wins, so nothing was fetched for that source.
    expect(getNodeOutput).not.toHaveBeenCalled();
  });

  it('counts what each source sent in the run', async () => {
    vi.mocked(getNodeOutput).mockResolvedValue({
      node_id: 'fetch',
      output_ref: null,
      ports: { main: [{ json: {} }] },
    });
    card({ runId: 'run_1', sources: [{ port: 'main', from: 'fetch' }] });
    expect(await screen.findByText('1 item')).toBeInTheDocument();
  });

  it('renders nothing for a step that declares no inputs', () => {
    const { container } = card({ inputs: [] });
    expect(container).toBeEmptyDOMElement();
  });
});
