import { fireEvent } from '@testing-library/react';
import { renderHook } from '@testing-library/react';
import { act } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { __resetDialogStackForTests, useDialogStack } from './dialog-stack';

afterEach(() => {
  __resetDialogStackForTests();
});

describe('useDialogStack', () => {
  it('gives the first open dialog depth 0', () => {
    const onClose = vi.fn();
    const { result } = renderHook(() => useDialogStack(true, onClose));
    expect(result.current).toBe(0);
  });

  it('gives a second dialog opened while the first is still open a greater depth', () => {
    const onCloseA = vi.fn();
    const onCloseB = vi.fn();
    const a = renderHook(() => useDialogStack(true, onCloseA));
    const b = renderHook(() => useDialogStack(true, onCloseB));
    expect(a.result.current).toBe(0);
    expect(b.result.current).toBe(1);
  });

  it('Escape closes only the topmost dialog, not both', () => {
    const onCloseA = vi.fn();
    const onCloseB = vi.fn();
    renderHook(() => useDialogStack(true, onCloseA));
    renderHook(() => useDialogStack(true, onCloseB));

    act(() => {
      fireEvent.keyDown(window, { key: 'Escape' });
    });

    expect(onCloseB).toHaveBeenCalledTimes(1);
    expect(onCloseA).not.toHaveBeenCalled();
  });

  it('after the topmost closes, Escape reaches the next one down', () => {
    const onCloseA = vi.fn();
    const onCloseB = vi.fn();
    renderHook(() => useDialogStack(true, onCloseA));
    const b = renderHook(({ isOpen }) => useDialogStack(isOpen, onCloseB), {
      initialProps: { isOpen: true },
    });

    b.rerender({ isOpen: false });

    act(() => {
      fireEvent.keyDown(window, { key: 'Escape' });
    });

    expect(onCloseA).toHaveBeenCalledTimes(1);
  });

  it('a single dialog closes on Escape same as before', () => {
    const onClose = vi.fn();
    renderHook(() => useDialogStack(true, onClose));

    act(() => {
      fireEvent.keyDown(window, { key: 'Escape' });
    });

    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
