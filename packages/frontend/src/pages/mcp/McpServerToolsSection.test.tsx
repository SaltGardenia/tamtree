import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type { Tool } from '../../lib/api/tools';
import { McpServerToolsSection } from './McpServerToolsSection';

const SERVER_ID = '01980000-0000-7000-8000-000000000009';

const tool = (overrides: Partial<Tool> = {}): Tool => ({
  id: '01980000-0000-7000-8000-000000000001',
  name: 'search_issues',
  description: 'Search issues in the tracker',
  kind: 'mcp_external',
  side_effecting: true,
  review_status: 'approved',
  mcp_server_id: SERVER_ID,
  mcp_server_name: 'CRM tools',
  endpoint: null,
  entrypoint: null,
  flow_id: null,
  input_schema: {},
  egress_allowlist: [],
  spec: { id: '01980000-0000-7000-8000-000000000001', kind: 'mcp_external', side_effecting: true },
  annotations: {},
  ...overrides,
});

function baseProps(overrides: Partial<Parameters<typeof McpServerToolsSection>[0]> = {}) {
  return {
    tools: [],
    loading: false,
    error: false,
    onRetry: vi.fn(),
    canGovern: true,
    onTest: vi.fn(),
    onToggleReadOnly: vi.fn(),
    pendingToolId: undefined,
    ...overrides,
  };
}

describe('McpServerToolsSection — "Asks a person" sub-grouping', () => {
  it('renders declared-read-only tools under their own sub-header with the bulk button', () => {
    const onBulkMarkReadOnly = vi.fn();
    render(
      <McpServerToolsSection
        {...baseProps({
          tools: [
            tool({ id: 't-1', name: 'read_ticket', annotations: { readOnlyHint: true } }),
            tool({ id: 't-2', name: 'send_email', annotations: {} }),
          ],
          onBulkMarkReadOnly,
        })}
      />,
    );

    expect(screen.getByText('Says it only reads data · 1')).toBeTruthy();
    expect(screen.getByText('Doesn’t say, or says it makes changes · 1')).toBeTruthy();

    const button = screen.getByRole('button', { name: 'Mark this tool read-only' });
    fireEvent.click(button);
    expect(onBulkMarkReadOnly).toHaveBeenCalledWith([expect.objectContaining({ id: 't-1' })]);
  });

  it('hides the bulk button when canGovern is false', () => {
    render(
      <McpServerToolsSection
        {...baseProps({
          canGovern: false,
          tools: [tool({ id: 't-1', name: 'read_ticket', annotations: { readOnlyHint: true } })],
          onBulkMarkReadOnly: vi.fn(),
        })}
      />,
    );

    expect(screen.getByText('Says it only reads data · 1')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /Mark this|Mark these/ })).toBeNull();
  });

  it('renders neither the read-only sub-header nor the bulk button when no tool declares read-only', () => {
    render(
      <McpServerToolsSection
        {...baseProps({
          tools: [
            tool({ id: 't-1', name: 'send_email', annotations: {} }),
            tool({ id: 't-2', name: 'delete_record', annotations: { destructiveHint: true } }),
          ],
          onBulkMarkReadOnly: vi.fn(),
        })}
      />,
    );

    expect(screen.queryByText(/Says it only reads data/)).toBeNull();
    expect(screen.queryByRole('button', { name: /Mark this|Mark these/ })).toBeNull();
    // Neither sub-header shows: with nothing to split, naming the whole group
    // "Doesn't say, or says it makes changes" is noise over what the group
    // header already said. An unannotated server looks untouched by phase 4.
    expect(screen.queryByText(/Doesn’t say, or says it makes changes/)).toBeNull();
    // The group itself still renders every tool — it just isn't split.
    expect(screen.getByText('send_email')).toBeTruthy();
    expect(screen.getByText('delete_record')).toBeTruthy();
  });

  it('the bulk count follows the active search rather than the full tool list', () => {
    render(
      <McpServerToolsSection
        {...baseProps({
          tools: [
            tool({ id: 't-1', name: 'read_ticket', description: 'Read a ticket', annotations: { readOnlyHint: true } }),
            tool({ id: 't-2', name: 'read_project', description: 'Read a project', annotations: { readOnlyHint: true } }),
          ],
          onBulkMarkReadOnly: vi.fn(),
        })}
      />,
    );

    expect(screen.getByRole('button', { name: 'Mark these 2 read-only' })).toBeTruthy();

    fireEvent.change(screen.getByLabelText('Search tools'), { target: { value: 'ticket' } });

    expect(screen.getByRole('button', { name: 'Mark this tool read-only' })).toBeTruthy();
    expect(screen.queryByText('read_project')).toBeNull();
  });
});
