import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '../../lib/api/api';

const previewSchedule = vi.fn();
vi.mock('../../lib/api/flows', () => ({
  previewSchedule: (...args: unknown[]) => previewSchedule(...args),
}));

const { NextRunsCard, formatFireTime } = await import('./NextRunsCard');

function mount(cron: string, timezone: string | null = 'Asia/Colombo') {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <NextRunsCard title="Next runs" flowId="flow-1" cron={cron} timezone={timezone} />
    </QueryClientProvider>,
  );
}

afterEach(() => vi.clearAllMocks());

describe('NextRunsCard', () => {
  it('lists when the schedule fires, in its own timezone', async () => {
    previewSchedule.mockResolvedValue({
      next_runs: ['2026-10-26T04:00:00+00:00', '2026-10-27T04:00:00+00:00'],
      timezone: 'Asia/Colombo',
    });
    mount('30 9 * * 1-5');
    const list = await screen.findByTestId('next-runs', {}, { timeout: 2000 });
    expect(previewSchedule).toHaveBeenCalledWith('flow-1', '30 9 * * 1-5', 'Asia/Colombo');
    expect(list.querySelectorAll('li')).toHaveLength(2);
    // 04:00 UTC is 09:30 in Colombo.
    expect(list).toHaveTextContent('09:30');
  });

  it('says why Temporal refused a cron', async () => {
    previewSchedule.mockRejectedValue(
      new ApiError(422, { code: 'invalid_cron', message: 'CronString does not have 5-7 fields' }),
    );
    mount('every morning');
    expect(await screen.findByTestId('next-runs-error', {}, { timeout: 2000 })).toHaveTextContent(
      'does not have 5-7 fields',
    );
  });

  it('asks nothing until there is a cron', async () => {
    mount('  ', null);
    expect(screen.getByText('Set a cron expression to see when it runs.')).toBeInTheDocument();
    await new Promise((resolve) => setTimeout(resolve, 600));
    await waitFor(() => expect(previewSchedule).not.toHaveBeenCalled());
  });

  it('formats a fire time in the schedule’s zone', () => {
    expect(formatFireTime('2026-10-26T04:00:00Z', 'Asia/Colombo')).toMatch(/09:30/);
  });
});
