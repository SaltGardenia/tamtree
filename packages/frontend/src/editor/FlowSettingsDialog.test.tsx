import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { FlowSettingsDialog } from './FlowSettingsDialog';
import * as flows from '../lib/api/flows';

vi.mock('../lib/api/flows', () => ({
  listFlows: vi.fn(),
}));

const flow = (id: string, name: string, flowType: flows.StudioFlowSummary['flow_type']): flows.StudioFlowSummary => ({
  id,
  name,
  flow_type: flowType,
  step_count: 0,
  published_version: 0,
  is_active: false,
  publish_status: 'idle',
  has_subworkflow_trigger: false,
  sub_workflow_ids: [],
  folder_id: null,
  description: null,
  tags: [],
  managed_by: null,
  created_at: '2026-07-01T00:00:00Z',
  updated_at: '2026-07-01T00:00:00Z',
});

const FLOWS: flows.StudioFlowSummary[] = [
  flow('flow-1', 'This flow', 'pipeline'),
  flow('flow-err', 'Error handler', 'pipeline'),
  flow('flow-crew', 'Support crew', 'crew'),
];

function setup(overrides: Partial<Parameters<typeof FlowSettingsDialog>[0]> = {}) {
  vi.mocked(flows.listFlows).mockResolvedValue({ items: FLOWS, next_cursor: null });
  const props = {
    flowId: 'flow-1',
    settings: undefined,
    onClose: vi.fn(),
    onSave: vi.fn(),
    ...overrides,
  };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <FlowSettingsDialog {...props} />
    </QueryClientProvider>,
  );
  return props;
}

afterEach(() => vi.clearAllMocks());

describe('FlowSettingsDialog', () => {
  it('offers only other pipeline flows as error handlers', async () => {
    setup();
    expect(await screen.findByRole('option', { name: 'Error handler' })).toBeInTheDocument();
    // The current flow and crews are excluded; "Do nothing" is always present.
    expect(screen.queryByRole('option', { name: 'This flow' })).not.toBeInTheDocument();
    expect(screen.queryByRole('option', { name: 'Support crew' })).not.toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'Do nothing' })).toBeInTheDocument();
  });

  it('saves the chosen error flow id', async () => {
    const props = setup();
    await screen.findByRole('option', { name: 'Error handler' });
    fireEvent.change(screen.getByLabelText('If this flow fails'), {
      target: { value: 'flow-err' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() =>
      expect(props.onSave).toHaveBeenCalledWith({ error_flow_id: 'flow-err' }, []),
    );
  });

  it('saves null when "Do nothing" is chosen', async () => {
    const props = setup({ settings: { error_flow_id: 'flow-err' } });
    await screen.findByRole('option', { name: 'Error handler' });
    fireEvent.change(screen.getByLabelText('If this flow fails'), { target: { value: '' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(props.onSave).toHaveBeenCalledWith({ error_flow_id: null }, []));
  });

  it('has no Type section without the conversion prop', () => {
    setup();
    expect(screen.queryByText('Type')).not.toBeInTheDocument();
  });

  it('offers a trivial type switch and fires it', () => {
    const onChangeType = vi.fn();
    setup({
      conversion: {
        flowType: 'pipeline',
        eligibility: 'trivial',
        published: false,
        pending: false,
        onChangeType,
        onCompose: vi.fn(),
      },
    });
    fireEvent.click(screen.getByRole('button', { name: /Change to AI crew/ }));
    expect(onChangeType).toHaveBeenCalledTimes(1);
  });

  it('offers crew → pipeline composition when the crew is published', () => {
    const onCompose = vi.fn();
    setup({
      conversion: {
        flowType: 'crew',
        eligibility: 'compose_only',
        published: true,
        pending: false,
        onChangeType: vi.fn(),
        onCompose,
      },
    });
    expect(screen.getByText('Use this crew from a pipeline')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Create pipeline' }));
    expect(onCompose).toHaveBeenCalledTimes(1);
  });

  it('blocks composition until the flow is published, with a reason', () => {
    const onCompose = vi.fn();
    setup({
      conversion: {
        flowType: 'pipeline',
        eligibility: 'compose_only',
        published: false,
        pending: false,
        onChangeType: vi.fn(),
        onCompose,
      },
    });
    expect(screen.getByText(/Publish this pipeline first/)).toBeInTheDocument();
    const button = screen.getByRole('button', { name: 'Create crew' });
    expect(button).toBeDisabled();
    fireEvent.click(button);
    expect(onCompose).not.toHaveBeenCalled();
  });
});

describe('variables section', () => {
  it('shows an empty state and adds a row', () => {
    setup();
    expect(screen.getByText('This flow has no variables yet.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Add variable' }));
    expect(screen.getByLabelText('Variable 1 name')).toBeInTheDocument();
    expect(screen.getByLabelText('Variable 1 type')).toHaveValue('string');
  });

  it('round-trips declarations through save', async () => {
    const props = setup({
      variables: [{ name: 'draft_ready', type: 'string', default: 'NO' }],
    });
    expect(screen.getByLabelText('Variable 1 name')).toHaveValue('draft_ready');
    expect(screen.getByLabelText('Variable 1 starting value')).toHaveValue('NO');
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() =>
      expect(props.onSave).toHaveBeenCalledWith({ error_flow_id: null }, [
        { name: 'draft_ready', type: 'string', default: 'NO' },
      ]),
    );
  });

  it('parses a starting value into its declared type', async () => {
    const props = setup({ variables: [{ name: 'retries', type: 'number', default: null }] });
    fireEvent.change(screen.getByLabelText('Variable 1 starting value'), {
      target: { value: '3' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    // Stored as a number, not "3" — otherwise the engine's type check refuses
    // the declaration the author just typed.
    await waitFor(() =>
      expect(props.onSave).toHaveBeenCalledWith(expect.anything(), [
        { name: 'retries', type: 'number', default: 3 },
      ]),
    );
  });

  it('blocks Save on a name the expression language could not address', () => {
    setup({ variables: [{ name: 'draft ready', type: 'string' }] });
    expect(screen.getByText(/letters, numbers and underscores only/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
  });

  it('blocks Save on a duplicate name', () => {
    setup({
      variables: [
        { name: 'flag', type: 'string' },
        { name: 'flag', type: 'number' },
      ],
    });
    // Both rows are flagged: neither is "the" duplicate, and pointing at only
    // the second would tell the author to fix the wrong one half the time.
    expect(screen.getAllByText('Another variable already has this name')).toHaveLength(2);
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
  });

  it('removes a row', () => {
    setup({ variables: [{ name: 'flag', type: 'string' }] });
    fireEvent.click(screen.getByRole('button', { name: 'Remove variable 1' }));
    expect(screen.queryByLabelText('Variable 1 name')).not.toBeInTheDocument();
    expect(screen.getByText('This flow has no variables yet.')).toBeInTheDocument();
  });
});
