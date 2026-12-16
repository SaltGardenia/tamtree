import { act, renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter, useLocation } from 'react-router';
import { describe, expect, it } from 'vitest';

import { useEditorRun } from '../run/use-editor-run';
import { useTestWith } from './use-test-with';

function renderTestWith(entry: string) {
  return renderHook(
    () => ({ testWith: useTestWith(), run: useEditorRun(), location: useLocation() }),
    {
      wrapper: ({ children }: { children: ReactNode }) => (
        <MemoryRouter initialEntries={[entry]}>{children}</MemoryRouter>
      ),
    },
  );
}

describe('useTestWith and run view modes', () => {
  it('testing with a past run edits the draft with its data', () => {
    const { result } = renderTestWith('/flows/f1/edit?case=c-1');
    act(() => result.current.testWith.chooseRun('r-1'));
    expect(result.current.location.search).toBe('?run=r-1&mode=edit');
    expect(result.current.run.mode).toBe('edit');
  });

  it('choosing a case, or nothing, drops the run and its mode', () => {
    const { result } = renderTestWith('/flows/f1/edit?run=r-1&mode=edit&node=a');
    act(() => result.current.testWith.chooseCase('c-1'));
    expect(result.current.location.search).toBe('?node=a&case=c-1');

    act(() => result.current.testWith.chooseRun('r-2'));
    act(() => result.current.testWith.clear());
    expect(result.current.location.search).toBe('?node=a');
    expect(result.current.run.mode).toBe('build');
  });
});
