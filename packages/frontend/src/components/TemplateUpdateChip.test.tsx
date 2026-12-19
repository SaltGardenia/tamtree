import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '../lib/api/api';
import * as updates from '../lib/api/template-updates';
import { TemplateUpdatesPanel as TemplatesPanelForTest } from './templates/TemplateUpdatesPanel';
import { TemplateUpdateChip } from './TemplateUpdateChip';

vi.mock('../lib/api/template-updates', async (importActual) => ({
  ...(await importActual<typeof import('../lib/api/template-updates')>()),
  getTemplateUpdate: vi.fn(),
  actOnTemplateUpdate: vi.fn(),
  listTemplateUpdates: vi.fn(),
  applyTemplateUpdates: vi.fn(),
  setTemplateAutoUpdate: vi.fn(),
}));

const AVAILABLE: updates.TemplateUpdate = {
  managed: true,
  status: 'available',
  flow_id: 'f-1',
  install_id: 'i-1',
  package: 'data-stamper',
  installed_version: '1.0.0',
  available_version: '1.1.0',
  edited: true,
  auto_update: false,
  theirs: { added: [], removed: [], changed: ['seed'] },
  yours: { added: [], removed: [], changed: ['label'] },
};

function mount(node: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>{node}</MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => vi.clearAllMocks());

describe('TemplateUpdateChip', () => {
  it('stays away from a flow with no update', async () => {
    vi.mocked(updates.getTemplateUpdate).mockResolvedValue({ ...AVAILABLE, status: 'current' });
    const { container } = mount(<TemplateUpdateChip flowId="f-1" />);
    await waitFor(() => expect(updates.getTemplateUpdate).toHaveBeenCalled());
    expect(container.textContent).toBe('');
  });

  it('shows both sides of an edited copy and takes the update after consent', async () => {
    vi.mocked(updates.getTemplateUpdate).mockResolvedValue(AVAILABLE);
    vi.mocked(updates.actOnTemplateUpdate)
      .mockRejectedValueOnce(
        new ApiError(422, { code: 'grants_not_acknowledged', message: 'It can reach api.example.com.' }),
      )
      .mockResolvedValue({ action: 'take', flow_id: 'f-1', install_id: 'i-2' });
    mount(<TemplateUpdateChip flowId="f-1" />);
    fireEvent.click(await screen.findByRole('button', { name: /Update available · v1.1.0/ }));
    const panel = screen.getByRole('dialog', { name: 'Template update' });
    expect(panel.textContent).toContain('seed changed');
    expect(panel.textContent).toContain('label changed');
    expect(panel.textContent).toContain('replaces your changes');

    fireEvent.click(screen.getByRole('button', { name: 'Take update' }));
    fireEvent.click(await screen.findByRole('button', { name: 'I understand, continue' }));
    await waitFor(() =>
      expect(updates.actOnTemplateUpdate).toHaveBeenLastCalledWith('f-1', {
        action: 'take',
        version: '1.1.0',
        acknowledged_grants: true,
      }),
    );
  });

  it('keeps this copy', async () => {
    vi.mocked(updates.getTemplateUpdate).mockResolvedValue(AVAILABLE);
    vi.mocked(updates.actOnTemplateUpdate).mockResolvedValue({
      action: 'keep',
      flow_id: 'f-1',
      install_id: 'i-1',
    });
    mount(<TemplateUpdateChip flowId="f-1" />);
    fireEvent.click(await screen.findByRole('button', { name: /Update available/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Keep mine' }));
    await waitFor(() =>
      expect(updates.actOnTemplateUpdate).toHaveBeenCalledWith('f-1', {
        action: 'keep',
        version: '1.1.0',
        acknowledged_grants: false,
      }),
    );
  });
});

describe('TemplateUpdatesPanel', () => {
  it('applies unedited updates, says what it skipped, and toggles auto-update', async () => {
    vi.mocked(updates.listTemplateUpdates).mockResolvedValue({ items: [AVAILABLE] });
    vi.mocked(updates.applyTemplateUpdates).mockResolvedValue({
      applied: [],
      skipped: [{ package: 'data-stamper', reason: 'edited', flow_ids: ['f-1'], message: null }],
    });
    vi.mocked(updates.setTemplateAutoUpdate).mockResolvedValue({ enabled: true });
    mount(<TemplatesPanelForTest />);
    expect(await screen.findByText('Changed here')).toBeTruthy();
    fireEvent.click(screen.getByRole('checkbox', { name: 'Publish updates automatically' }));
    await waitFor(() => expect(updates.setTemplateAutoUpdate).toHaveBeenCalledWith('i-1', true));
    fireEvent.click(screen.getByRole('button', { name: 'Update all unedited' }));
    expect(await screen.findByText(/data-stamper skipped: changed here/)).toBeTruthy();
  });
});
