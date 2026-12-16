/** Hovering an edge says what travels along it. */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { Position, ReactFlow, ReactFlowProvider } from '@xyflow/react';
import { fireEvent, render, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const getStepContract = vi.fn();
vi.mock('../../lib/api/flows', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api/flows')>()),
  getStepContract: (...args: unknown[]) => getStepContract(...args),
}));

const { DataEdge } = await import('./DataEdge');
const { CanvasActionsProvider } = await import('./canvas-actions');
const { describeDelta, shapeDelta } = await import('../steppanel/workbench-layout');

describe('edge shape (8.3)', () => {
  it('fetches the source contract on the first hover and shows it as the tooltip', async () => {
    getStepContract.mockResolvedValue({
      fields: [
        { name: 'email', type: 'string' },
        { name: 'total', type: 'number' },
      ],
      drift: [{ path: 'total' }],
    });
    const { container } = render(
      <QueryClientProvider client={new QueryClient()}>
        <CanvasActionsProvider value={{ flowId: 'f1', runId: 'r1' }}>
          <ReactFlowProvider>
            <ReactFlow nodes={[]} edges={[]} />
            <svg>
              <DataEdge
                id="a->b"
                source="a"
                target="b"
                sourceX={0}
                sourceY={0}
                targetX={200}
                targetY={0}
                sourcePosition={Position.Right}
                targetPosition={Position.Left}
                data={{}}
                // eslint-disable-next-line @typescript-eslint/no-explicit-any
                {...({} as any)}
              />
            </svg>
          </ReactFlowProvider>
        </CanvasActionsProvider>
      </QueryClientProvider>,
    );
    expect(getStepContract).not.toHaveBeenCalled();
    fireEvent.mouseEnter(container.querySelector('svg g')!);
    await waitFor(() => expect(container.querySelector('title')).not.toBeNull());
    expect(getStepContract).toHaveBeenCalledWith('f1', 'a', { runId: 'r1' });
    expect(container.querySelector('title')!.textContent).toBe(
      'Carries email: string, total: number\n⚠ 1 field drifted from what the step declares',
    );
  });
});

describe('shape delta (8.2)', () => {
  it('says what a step adds, passes through and drops', () => {
    const delta = shapeDelta(
      [{ json: { email: 'a', total: 1, draft: 'x' } }],
      [{ json: { email: 'a', total: 1, message_id: null } }],
    );
    expect(describeDelta(delta!)).toBe('adds `message_id` · passes 2 through · drops `draft`');
    expect(shapeDelta([], [{ json: {} }])).toBeNull();
  });
});
