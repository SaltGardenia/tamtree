import { renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { __resetDialogStackForTests, useDialogStack } from '../../lib/ui/dialog-stack';
import {
  ESCAPE_ORDER,
  runEscapeChain,
  useEscapeChain,
  useEscapeLayer,
  type EscapeLayer,
} from './keyboard';

afterEach(() => {
  __resetDialogStackForTests();
  document.body.innerHTML = '';
});

/** Press Escape at the document, the way a user does — and report whether
 *  anything claimed it. */
function pressEscape(target: EventTarget = document): boolean {
  const event = new KeyboardEvent('keydown', {
    key: 'Escape',
    bubbles: true,
    cancelable: true,
  });
  target.dispatchEvent(event);
  return event.defaultPrevented;
}

/* `isEditableTarget` moved here from `FlowCanvas`; its tests stayed there, in
   `describe('isEditableTarget (undo/redo key scoping)')`, because that is still
   where its loudest caller is and two homes for one set of assertions is one
   too many. */

describe('the escape chain', () => {
  it('dismisses only the topmost layer that has something to dismiss', () => {
    const calls: EscapeLayer[] = [];
    const layer = (name: EscapeLayer, active: boolean) => () => {
      if (!active) return false;
      calls.push(name);
      return true;
    };

    expect(
      runEscapeChain({
        menu: layer('menu', false),
        'expanded-drawer': layer('expanded-drawer', true),
        selection: layer('selection', true),
      }),
    ).toBe('expanded-drawer');
    // One press, one layer: the selection is still there for the next press.
    expect(calls).toEqual(['expanded-drawer']);
  });

  it('reports nothing handled when every layer is quiet, so the press is not swallowed', () => {
    expect(runEscapeChain({ menu: () => false, selection: () => false })).toBeNull();
    expect(runEscapeChain({})).toBeNull();
  });

  it('puts destroying a proposal last, behind every cheap dismissal', () => {
    // The order is the contract the keyboard map exists to write down; assert the shape of
    // it rather than the fact that an array has five entries.
    expect(ESCAPE_ORDER.indexOf('menu')).toBeLessThan(ESCAPE_ORDER.indexOf('expanded-drawer'));
    expect(ESCAPE_ORDER.indexOf('expanded-drawer')).toBeLessThan(
      ESCAPE_ORDER.indexOf('selection'),
    );
    expect(ESCAPE_ORDER.indexOf('proposal')).toBe(ESCAPE_ORDER.length - 1);
  });
});

describe('useEscapeChain', () => {
  it('reaches the layers even from a focused text field', () => {
    /* Deliberate, and found in a browser: the inspector autofocuses when you
       select a step, so a chain that stood aside for any focused field
       would be dead in the editor's commonest state. A field that means
       something by Escape claims it below, rather than being deferred to on
       sight. */
    const selection = vi.fn(() => true);
    renderHook(() => useEscapeChain({ selection }));
    const input = document.createElement('input');
    document.body.append(input);
    input.focus();

    expect(pressEscape(input)).toBe(true);
    expect(selection).toHaveBeenCalledTimes(1);
  });

  it('stands down for a field that claimed the press with preventDefault', () => {
    const selection = vi.fn(() => true);
    renderHook(() => useEscapeChain({ selection }));

    const input = document.createElement('input');
    input.addEventListener('keydown', (event) => event.preventDefault());
    document.body.append(input);

    pressEscape(input);
    expect(selection).not.toHaveBeenCalled();
  });

  it('stands down while a dialog is open, so one press closes one thing', () => {
    const selection = vi.fn(() => true);
    renderHook(() => useEscapeChain({ selection }));
    renderHook(() => useDialogStack(true, vi.fn()));

    expect(pressEscape()).toBe(false);
    expect(selection).not.toHaveBeenCalled();
  });

  it('leaves a press nothing handled alone, rather than preventing it', () => {
    renderHook(() => useEscapeChain({ selection: () => false }));
    expect(pressEscape()).toBe(false);
  });

  it('reads the handlers of the render it fires in, not the one it bound in', () => {
    // The listener binds once; a stale closure here would dismiss a layer
    // using the previous render's idea of whether it was showing.
    const first = vi.fn(() => true);
    const second = vi.fn(() => true);
    const { rerender } = renderHook(
      ({ handler }: { handler: () => boolean }) => useEscapeChain({ selection: handler }),
      { initialProps: { handler: first } },
    );
    rerender({ handler: second });

    pressEscape();
    expect(first).not.toHaveBeenCalled();
    expect(second).toHaveBeenCalledTimes(1);
  });

  it('unbinds on unmount', () => {
    const selection = vi.fn(() => true);
    const { unmount } = renderHook(() => useEscapeChain({ selection }));
    unmount();
    pressEscape();
    expect(selection).not.toHaveBeenCalled();
  });
});

describe('useEscapeLayer (a layer claimed from outside the chain)', () => {
  /* The workspace is owned by `ParamPanel`, three components below the canvas
     that binds the chain. Registering rather than passing up is what keeps one
     boolean about the panel from becoming state on the canvas — and the order
     is still decided in exactly one place. */
  function bind(handlers: Parameters<typeof useEscapeChain>[0] = {}) {
    return renderHook(() => useEscapeChain(handlers));
  }

  it('is reached by a press the chain owner knows nothing about', () => {
    const workspace = vi.fn(() => true);
    bind();
    renderHook(() => useEscapeLayer('code-workspace', workspace));

    expect(pressEscape()).toBe(true);
    expect(workspace).toHaveBeenCalledTimes(1);
  });

  it('keeps its place in ESCAPE_ORDER against the layers passed in', () => {
    // The workspace sits above the expanded drawer, so one press leaves the
    // workspace and the drawer behind it is still open.
    const drawer = vi.fn(() => true);
    const workspace = vi.fn(() => true);
    bind({ 'expanded-drawer': drawer });
    renderHook(() => useEscapeLayer('code-workspace', workspace));

    pressEscape();
    expect(workspace).toHaveBeenCalledTimes(1);
    expect(drawer).not.toHaveBeenCalled();
  });

  it('falls through when the layer is not showing', () => {
    const selection = vi.fn(() => true);
    const workspace = vi.fn(() => false);
    bind({ selection });
    renderHook(() => useEscapeLayer('code-workspace', workspace));

    pressEscape();
    expect(workspace).toHaveBeenCalledTimes(1);
    expect(selection).toHaveBeenCalledTimes(1);
  });

  it('unregisters on unmount', () => {
    const workspace = vi.fn(() => true);
    bind();
    const { unmount } = renderHook(() => useEscapeLayer('code-workspace', workspace));
    unmount();

    expect(pressEscape()).toBe(false);
    expect(workspace).not.toHaveBeenCalled();
  });
});
