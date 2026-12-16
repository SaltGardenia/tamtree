import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import * as flows from '../../lib/api/flows';
import { DraftHistory, dayLabel, mergeEntries } from './DraftHistory';
import { DEFAULT_NODE_SETTINGS, type FlowDefinition, type NodeInstance } from '../types';

vi.mock('../../lib/api/flows', () => ({
  listDraftRevisions: vi.fn(),
  getDraftRevision: vi.fn(),
}));

const node = (id: string, params: Record<string, unknown> = {}): NodeInstance => ({
  id,
  type: 'tamtree.set',
  type_version: 1,
  params,
  position: [0, 0],
  settings: DEFAULT_NODE_SETTINGS,
  credentials: {},
});

const def = (nodes: NodeInstance[]): FlowDefinition => ({
  api_version: 'tamtree.dev/v1',
  flow_type: 'pipeline',
  nodes,
  connections: [],
  nodes_in_order: nodes.map((n) => n.id),
});

const revision = (id: string, at: string, overrides: Partial<flows.DraftRevision> = {}) => ({
  id,
  source: 'editor' as const,
  author_id: 'u1',
  author_name: 'Ada',
  summary: {},
  restored_from: null,
  created_at: at,
  updated_at: at,
  ...overrides,
});

afterEach(() => vi.clearAllMocks());

describe('mergeEntries', () => {
  it('places publish markers between revisions, newest first', () => {
    const entries = mergeEntries(
      [revision('new', '2026-10-23T12:00:00Z'), revision('old', '2026-10-23T09:00:00Z')],
      [{ version: 3, status: 'published', published_at: '2026-10-23T10:00:00Z' }],
    );
    expect(entries.map((e) => (e.kind === 'revision' ? e.revision.id : `v${e.marker.version}`))).toEqual(
      ['new', 'v3', 'old'],
    );
  });
});

describe('dayLabel', () => {
  it('says Today and Yesterday, then the date', () => {
    const now = new Date('2026-10-23T15:00:00');
    expect(dayLabel('2026-10-23T08:00:00', now)).toBe('Today');
    expect(dayLabel('2026-10-22T08:00:00', now)).toBe('Yesterday');
    expect(dayLabel('2026-10-01T08:00:00', now)).not.toMatch(/Today|Yesterday/);
  });
});

describe('DraftHistory', () => {
  function setup(onRestore = vi.fn().mockResolvedValue(undefined)) {
    vi.mocked(flows.listDraftRevisions).mockResolvedValue({
      items: [
        revision('now', '2026-10-23T12:00:00Z', {
          summary: { nodes_changed: ['seed'], params_removed: { seed: 1 } },
        }),
        revision('before', '2026-10-23T11:00:00Z', { source: 'baseline', summary: { initial: true, nodes: 1 } }),
      ],
      published: [],
      next_cursor: null,
    });
    vi.mocked(flows.getDraftRevision).mockResolvedValue({
      ...revision('before', '2026-10-23T11:00:00Z'),
      definition: def([node('seed', { fields: { a: '1' } }), node('gone')]),
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DraftHistory flowId="f1" currentDraft={def([node('seed')])} onRestore={onRestore} />
      </QueryClientProvider>,
    );
    return onRestore;
  }

  it('lists checkpoints with their summary and selects the one before now', async () => {
    setup();
    expect(await screen.findByText('Cleared 1 setting on seed')).toBeInTheDocument();
    expect(screen.getByText('Earliest saved draft')).toBeInTheDocument();
    // The default selection is the checkpoint before the current one; its diff loads.
    expect(await screen.findByText(/Added step/)).toBeInTheDocument();
    expect(flows.getDraftRevision).toHaveBeenCalledWith('f1', 'before');
  });

  it('restores only after the confirm', async () => {
    const onRestore = setup();
    fireEvent.click(await screen.findByRole('button', { name: 'Restore' }));
    expect(screen.getByText(/Your current draft stays in history/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Restore draft' }));
    await waitFor(() => expect(onRestore).toHaveBeenCalledWith('before'));
  });
});
