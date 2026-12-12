import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../lib/knowledge', async () => {
  const actual = await vi.importActual<typeof import('../../lib/knowledge')>('../../lib/knowledge');
  return { ...actual, answerFromKnowledgeBase: vi.fn() };
});
vi.mock('../../lib/agents', async () => {
  const actual = await vi.importActual<typeof import('../../lib/agents')>('../../lib/agents');
  return { ...actual, listAgents: vi.fn(async () => ({ items: [{ id: 'agent-1', name: 'HR helper' }] })) };
});
vi.mock('../../lib/models', async () => {
  const actual = await vi.importActual<typeof import('../../lib/models')>('../../lib/models');
  return { ...actual, listModelProfiles: vi.fn(async () => ({ items: [] })) };
});

const { answerFromKnowledgeBase } = await import('../../lib/knowledge');
const { AnswerPreview } = await import('./AnswerPreview');
const answerMock = vi.mocked(answerFromKnowledgeBase);

afterEach(() => vi.clearAllMocks());

describe('AnswerPreview (4.8)', () => {
  it('answers as an agent, in its voice and model', async () => {
    Object.assign(Element.prototype, {
      hasPointerCapture: () => false,
      releasePointerCapture: () => undefined,
      scrollIntoView: () => undefined,
    });
    answerMock.mockResolvedValue({
      answer: 'Twenty five days [1].',
      citations: [],
      passages: 1,
      search: { chunks: [], used: {} } as never,
      agent_name: 'HR helper',
    });
    render(
      <QueryClientProvider client={new QueryClient()}>
        <AnswerPreview kbId="kb-1" request={() => ({ query: 'leave' })} />
      </QueryClientProvider>,
    );
    fireEvent.pointerDown(screen.getByRole('combobox', { name: 'Answer as' }), {
      button: 0,
      pointerType: 'mouse',
    });
    fireEvent.click(await screen.findByRole('option', { name: 'HR helper' }));
    expect(screen.queryByRole('combobox', { name: 'Answer with' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Answer' }));
    await waitFor(() => expect(answerMock).toHaveBeenCalled());
    expect(answerMock.mock.calls[0][1]).toEqual({ query: 'leave', agent_id: 'agent-1' });
    expect(await screen.findByText('HR helper answered:')).toBeTruthy();
  });
});
