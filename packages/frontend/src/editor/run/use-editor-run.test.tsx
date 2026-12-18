import { act, renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter, useLocation } from 'react-router';
import { describe, expect, it } from 'vitest';

import { newRunProgress, type RunProgress } from './run';
import { isRunInFlight, shortRunId, useEditorRun } from './use-editor-run';

function wrapper(entries: string[]) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return <MemoryRouter initialEntries={entries}>{children}</MemoryRouter>;
  };
}

/** The hook plus the location it wrote, so a test can assert on the URL rather
 *  than on the hook's own echo of it. */
function renderEditorRun(entries: string[], session?: RunProgress | null) {
  return renderHook(
    ({ progress }: { progress?: RunProgress | null }) => ({
      run: useEditorRun(progress),
      location: useLocation(),
    }),
    { wrapper: wrapper(entries), initialProps: { progress: session } },
  );
}

describe('useEditorRun', () => {
  it('is in build mode with no ?run=, and names the run when there is one', () => {
    const build = renderEditorRun(['/flows/f1/edit']);
    expect(build.result.current.run.runId).toBeNull();
    expect(build.result.current.run.mode).toBe('build');

    const pinned = renderEditorRun(['/flows/f1/edit?run=r-9']);
    expect(pinned.result.current.run.runId).toBe('r-9');
    // A bare `?run=` (runs list, run page, pasted link) views the run.
    expect(pinned.result.current.run.mode).toBe('view');

    const editing = renderEditorRun(['/flows/f1/edit?run=r-9&mode=edit']);
    expect(editing.result.current.run.mode).toBe('edit');

    // `?mode=` with no run is noise, not a mode.
    const stray = renderEditorRun(['/flows/f1/edit?mode=edit']);
    expect(stray.result.current.run.mode).toBe('build');
  });

  it('pins in view mode unless told otherwise, and switches mode through the URL', () => {
    const { result } = renderEditorRun(['/flows/f1/edit?node=step_2']);

    act(() => result.current.run.pin('r-1', { mode: 'edit' }));
    expect(result.current.run.mode).toBe('edit');
    expect(result.current.location.search).toBe('?node=step_2&run=r-1&mode=edit');

    act(() => result.current.run.setMode('view'));
    expect(result.current.run.mode).toBe('view');
    expect(result.current.location.search).toBe('?node=step_2&run=r-1');

    act(() => result.current.run.pin('r-2'));
    expect(result.current.run.mode).toBe('view');

    act(() => result.current.run.setMode('edit'));
    act(() => result.current.run.clear());
    // Clearing the run takes its mode with it.
    expect(result.current.location.search).toBe('?node=step_2');
  });

  it('pins and clears through the URL, leaving every other param alone', () => {
    const { result } = renderEditorRun(['/flows/f1/edit?node=step_2']);

    act(() => result.current.run.pin('r-1'));
    expect(result.current.run.runId).toBe('r-1');
    // `?run=X&node=Y` is exactly what "open the step that failed" needs, so
    // pinning must never be the thing that drops the step.
    expect(result.current.location.search).toBe('?node=step_2&run=r-1');

    act(() => result.current.run.clear());
    expect(result.current.run.runId).toBeNull();
    expect(result.current.location.search).toBe('?node=step_2');
  });

  it('leaves no search string behind when the run was the only param', () => {
    const { result } = renderEditorRun(['/flows/f1/edit?run=r-1']);
    act(() => result.current.run.clear());
    expect(result.current.location.search).toBe('');
  });

  it('hands back the live run only when it is the pinned one', () => {
    const session = newRunProgress('r-1', 3);
    const { result, rerender } = renderEditorRun(['/flows/f1/edit?run=r-1'], session);
    expect(result.current.run.live).toBe(session);

    // The user pinned an older run while their own is still going: the stream
    // no longer describes what is on screen, so it is withheld.
    act(() => result.current.run.pin('r-0'));
    expect(result.current.run.live).toBeNull();

    // …and a session run with no pin at all is build mode, not a run.
    const build = renderEditorRun(['/flows/f1/edit'], session);
    expect(build.result.current.run.live).toBeNull();
    expect(build.result.current.run.mode).toBe('build');

    rerender({ progress: null });
    expect(result.current.run.live).toBeNull();
  });

  it('never rewrites ?run= when the session run changes underneath it', () => {
    const mine = newRunProgress('r-mine', 2);
    const { result, rerender } = renderEditorRun(['/flows/f1/edit?run=r-mine'], mine);

    // A terminal transition: the run this editor pinned has finished.
    rerender({ progress: { ...mine, status: 'succeeded', endedAt: Date.now() } });
    expect(result.current.run.runId).toBe('r-mine');

    // A *different* run arrives — a schedule fired, a teammate pressed Run.
    // The old code would have swapped the whole canvas to it; the URL does not
    // move on its own.
    rerender({ progress: newRunProgress('r-theirs', 2) });
    expect(result.current.run.runId).toBe('r-mine');
    expect(result.current.run.live).toBeNull();
  });

  it('does not push a history entry for re-pinning the run already showing', () => {
    const { result } = renderEditorRun(['/flows/f1/edit?run=r-1']);
    const before = result.current.location.key;
    act(() => result.current.run.pin('r-1'));
    expect(result.current.location.key).toBe(before);
  });
});

describe('isRunInFlight', () => {
  it('is true for every status short of terminal', () => {
    expect(isRunInFlight('queued')).toBe(true);
    expect(isRunInFlight('running')).toBe(true);
    // `awaiting_human ↔ running` — a run waiting on a person has not
    // finished, and calling it finished would settle its open step rows.
    expect(isRunInFlight('awaiting_human')).toBe(true);
  });

  it('is false for terminal statuses, and for one we cannot describe', () => {
    expect(isRunInFlight('succeeded')).toBe(false);
    expect(isRunInFlight('failed')).toBe(false);
    expect(isRunInFlight('cancelled')).toBe(false);
    // A run whose record has not loaded must not leave the graph spinning.
    expect(isRunInFlight(null)).toBe(false);
    expect(isRunInFlight(undefined)).toBe(false);
  });
});

describe('shortRunId', () => {
  /* Two real run ids, minted seconds apart by `tamtree_kernel.ids.uuid7` — the
     shape this label is actually asked to distinguish, and the one that broke
     it. UUIDv7 leads with 48 bits of unix-epoch milliseconds, so these two
     share their first *eleven* hex digits; only the random tail differs. */
  const first = '01a014cf-dbc1-7233-bded-bf3d458b4072';
  const second = '01a014cf-fa02-7f51-9c3e-27ab1140e9d5';

  it('tells two runs of the same afternoon apart', () => {
    expect(shortRunId(first)).not.toBe(shortRunId(second));
  });

  it('is six characters of the id, with the dashes gone', () => {
    expect(shortRunId(first)).toHaveLength(6);
    expect(shortRunId(first)).toMatch(/^[0-9a-f]{6}$/);
    expect(shortRunId(first)).toBe('8b4072');
  });
});
