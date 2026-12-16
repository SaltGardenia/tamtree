import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '../../lib/api/api';
import type { EditLock } from '../../lib/api/flows';

const acquireEditLock = vi.fn<(id: string) => Promise<EditLock>>();
const takeOverEditLock = vi.fn<(id: string) => Promise<EditLock>>();
const releaseEditLock = vi.fn<(id: string) => Promise<void>>();

vi.mock('../../lib/api/flows', () => ({
  acquireEditLock: (id: string) => acquireEditLock(id),
  takeOverEditLock: (id: string) => takeOverEditLock(id),
  releaseEditLock: (id: string) => releaseEditLock(id),
}));

const { IDLE_MS, RECHECK_MS, RENEW_MS, lockFromRefusal, useEditLock } = await import('./useEditLock');

const mine: EditLock = {
  held: true,
  holder: { user_id: 'u1', name: 'Me' },
  acquired_at: '2026-10-25T10:00:00Z',
  renewed_at: '2026-10-25T10:00:00Z',
  stale: false,
};
const alices: EditLock = { ...mine, held: false, holder: { user_id: 'u2', name: 'Alice' } };

beforeEach(() => {
  vi.useFakeTimers();
  releaseEditLock.mockResolvedValue(undefined);
});
afterEach(() => {
  vi.useRealTimers();
  vi.clearAllMocks();
});

const flush = () => act(async () => {});

describe('useEditLock', () => {
  it('takes the lock on open, renews while active, and lets go on leaving', async () => {
    acquireEditLock.mockResolvedValue(mine);
    const { result, unmount } = renderHook(() => useEditLock('flow-1', { enabled: true }));
    await flush();
    expect(result.current.state.kind).toBe('held');
    expect(result.current.readOnly).toBe(false);
    expect(acquireEditLock).toHaveBeenCalledTimes(1);

    await act(async () => {
      vi.advanceTimersByTime(RENEW_MS);
    });
    expect(acquireEditLock).toHaveBeenCalledTimes(2);

    unmount();
    expect(releaseEditLock).toHaveBeenCalledWith('flow-1');
  });

  it('stops renewing once the author has been idle, so a forgotten tab lets go', async () => {
    acquireEditLock.mockResolvedValue(mine);
    renderHook(() => useEditLock('flow-1', { enabled: true }));
    await flush();
    await act(async () => {
      vi.advanceTimersByTime(IDLE_MS + RENEW_MS);
    });
    const calls = acquireEditLock.mock.calls.length;
    await act(async () => {
      vi.advanceTimersByTime(RENEW_MS * 3);
    });
    expect(acquireEditLock.mock.calls.length).toBe(calls);
    // Activity brings renewal back.
    window.dispatchEvent(new Event('pointerdown'));
    await act(async () => {
      vi.advanceTimersByTime(RENEW_MS);
    });
    expect(acquireEditLock.mock.calls.length).toBe(calls + 1);
  });

  it('is read-only while someone else holds it, and reloads when it comes back', async () => {
    acquireEditLock.mockResolvedValue(alices);
    const onRegained = vi.fn();
    const { result } = renderHook(() => useEditLock('flow-1', { enabled: true, onRegained }));
    await flush();
    expect(result.current.readOnly).toBe(true);

    // Alice leaves: the next ask takes the lock, and the page reloads the draft.
    acquireEditLock.mockResolvedValue(mine);
    await act(async () => {
      vi.advanceTimersByTime(RENEW_MS);
    });
    expect(result.current.readOnly).toBe(false);
    expect(onRegained).toHaveBeenCalledTimes(1);
  });

  /* A reload: the old page's keepalive release is still in flight when the new
     page first asks, so the first answer is "held". The early re-ask takes the
     lock without waiting out a 20 s renewal tick. */
  it('re-asks soon after a locked first answer, so a reload is not shut out', async () => {
    acquireEditLock.mockResolvedValueOnce(alices).mockResolvedValue(mine);
    const { result } = renderHook(() => useEditLock('flow-1', { enabled: true }));
    await flush();
    expect(result.current.readOnly).toBe(true);
    await act(async () => {
      vi.advanceTimersByTime(RECHECK_MS);
    });
    expect(acquireEditLock).toHaveBeenCalledTimes(2);
    expect(result.current.readOnly).toBe(false);
  });

  it('does not re-ask early when the first answer is the lock', async () => {
    acquireEditLock.mockResolvedValue(mine);
    renderHook(() => useEditLock('flow-1', { enabled: true }));
    await flush();
    await act(async () => {
      vi.advanceTimersByTime(RECHECK_MS);
    });
    expect(acquireEditLock).toHaveBeenCalledTimes(1);
  });

  it('takes over, and says why when it may not', async () => {
    acquireEditLock.mockResolvedValue(alices);
    const onRegained = vi.fn();
    const { result } = renderHook(() => useEditLock('flow-1', { enabled: true, onRegained }));
    await flush();

    takeOverEditLock.mockRejectedValueOnce(new ApiError(409, { code: 'conflict', message: 'live' }));
    await act(async () => {
      await result.current.takeOver();
    });
    expect(result.current.takeOverError).toMatch(/still editing/);
    expect(result.current.readOnly).toBe(true);

    takeOverEditLock.mockResolvedValueOnce(mine);
    await act(async () => {
      await result.current.takeOver();
    });
    expect(result.current.readOnly).toBe(false);
    expect(onRegained).toHaveBeenCalledTimes(1);
  });

  it('never asks when the canvas is not editable', async () => {
    const { result } = renderHook(() => useEditLock('flow-1', { enabled: false }));
    await flush();
    expect(acquireEditLock).not.toHaveBeenCalled();
    expect(result.current.readOnly).toBe(false);
  });

  it('reads a 423 as the lock someone else holds', () => {
    const refusal = new ApiError(423, {
      code: 'locked',
      message: 'Alice is editing',
      detail: { locked_by: { user_id: 'u2', name: 'Alice' }, renewed_at: 'x', stale: false },
    });
    expect(lockFromRefusal(refusal)?.holder?.name).toBe('Alice');
    expect(lockFromRefusal(new ApiError(409, { code: 'conflict', message: '' }))).toBeNull();
  });
});
