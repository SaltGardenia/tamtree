import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import type { ReactElement } from 'react';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { StudioRun } from '../../lib/api/flows';
import { newRunProgress, type RunProgress } from './run';
import { RunChip } from './RunChip';

const T0 = 1_700_000_000_000;

function progress(overrides: Partial<RunProgress> = {}): RunProgress {
  return { ...newRunProgress('run-1', 2, T0), ...overrides };
}

function mount(ui: ReactElement) {
  return render(<MemoryRouter>{ui}</MemoryRouter>);
}

function openDetails() {
  fireEvent.pointerDown(screen.getByRole('button', { name: 'Run details' }), {
    button: 0,
    pointerType: 'mouse',
  });
}

describe('RunChip', () => {
  it('ticks elapsed on the rail while a run is in flight, with no dropdown', () => {
    mount(<RunChip progress={progress()} />);
    expect(screen.getByRole('status')).toHaveTextContent(/of 2 steps/);
    expect(screen.queryByRole('button', { name: 'Run details' })).not.toBeInTheDocument();
  });

  it('shows a short succeeded headline and hides the facts until the menu opens', () => {
    mount(
      <RunChip
        progress={progress({
          status: 'succeeded',
          endedAt: T0 + 8_000,
          nodes: {
            a: {
              status: 'succeeded',
              outputRef: null,
              durationMs: 4_000,
              stepStatus: 'succeeded',
              error: null,
              startedAt: null,
            },
            b: {
              status: 'succeeded',
              outputRef: null,
              durationMs: 4_000,
              stepStatus: 'succeeded',
              error: null,
              startedAt: null,
            },
          },
        })}
      />,
    );
    expect(screen.getByRole('status')).toHaveTextContent('Run finished');
    expect(screen.queryByText('8s · 2 of 2 steps')).not.toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: 'Open run page' })).not.toBeInTheDocument();

    openDetails();
    expect(screen.getByText('8s · 2 of 2 steps')).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: 'Open run page' })).toBeInTheDocument();
  });

  it('keeps a failure message out of the rail and in the dropdown', () => {
    mount(
      <RunChip
        progress={progress({
          status: 'failed',
          endedAt: T0 + 5_000,
          error: 'An internal error occurred while running this step.',
        })}
      />,
    );
    expect(screen.getByRole('status')).toHaveTextContent('Run failed');
    expect(
      screen.queryByText('An internal error occurred while running this step.'),
    ).not.toBeInTheDocument();

    openDetails();
    expect(
      screen.getByText('An internal error occurred while running this step.'),
    ).toBeInTheDocument();
    expect(screen.getByText(/5s/)).toBeInTheDocument();
  });

  it('surfaces a trigger error as a run that never started', () => {
    mount(<RunChip triggerError="Monthly budget reached" />);
    expect(screen.getByRole('status')).toHaveTextContent("Couldn't start");
    expect(screen.getByRole('status')).not.toHaveTextContent('Run failed');
    openDetails();
    expect(screen.getByText('Monthly budget reached')).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: 'Open run page' })).not.toBeInTheDocument();
  });

  /* The bug: a run whose stream died at step 3 of 5 kept spinning its icon
     over a number that would never change again, indistinguishable from a step
     legitimately taking a while. The freeze is correct — with no news, the last
     news is all there is — but it has to say so, and the spinner has to stop,
     because a spinner over a frozen number is exactly "stale state shown as
     current". */
  it('tags a run whose steps ran as dry runs', () => {
    const step = {
      status: 'succeeded' as const,
      outputRef: null,
      durationMs: 1,
      stepStatus: 'succeeded',
      error: null,
      startedAt: null,
    };
    mount(<RunChip progress={progress({ nodes: { a: step, b: { ...step, dryRun: true } } })} />);
    expect(screen.getByTestId('run-chip-dry-run')).toHaveTextContent('Dry run');
  });

  it('says what sent as well as what stayed dry, given the flow’s sends', () => {
    const step = {
      status: 'succeeded' as const,
      outputRef: null,
      durationMs: 1,
      stepStatus: 'succeeded',
      error: null,
      startedAt: null,
    };
    const nodes = { voice: step, s3: step, upload: { ...step, dryRun: true } };
    mount(<RunChip progress={progress({ nodes })} sending={['voice', 's3', 'upload']} />);
    expect(screen.getByTestId('run-chip-dry-run')).toHaveTextContent('2 sent · 1 dry');
  });

  it('carries no dry-run tag when every step ran for real', () => {
    mount(<RunChip progress={progress()} />);
    expect(screen.queryByTestId('run-chip-dry-run')).toBeNull();
  });

  it('says the connection dropped rather than spinning over a frozen count', () => {
    mount(<RunChip progress={progress({ connection: 'lost' })} />);
    const chip = screen.getByRole('status');
    // Put the run's id in front of every state the chip can be in, so the
    // "Reconnecting" reading starts one segment along.
    expect(chip).toHaveTextContent(/^#run1 · Reconnecting · /);
    // The last progress we had is still shown — it is still the best answer.
    expect(chip).toHaveTextContent(/of 2 steps/);
    expect(chip.querySelector('.animate-spin')).toBeNull();
  });

  /* It is a statement about this view's evidence, not about the run: the run
     on the server is unaffected by our socket, so a dropped connection must
     never colour or word itself as a failure. */
  it('does not dress a dropped connection as a failed run', () => {
    mount(<RunChip progress={progress({ connection: 'lost' })} />);
    const chip = screen.getByRole('status');
    expect(chip.className).not.toContain('danger');
    expect(chip).not.toHaveTextContent(/failed/i);
  });

  it('spins again once the stream is back', () => {
    mount(<RunChip progress={progress({ connection: 'live' })} />);
    expect(screen.getByRole('status').querySelector('.animate-spin')).not.toBeNull();
  });

  /* `1 of 2` has to be read and divided before it means anything; a bar
     half way along has already been read. It advances by completed steps, so
     it stops where the run stopped rather than racing to full. */
  it('draws the step count as a proportion, not only as a fraction', () => {
    const { container } = mount(
      <RunChip
        progress={progress({
          nodes: {
            a: {
              status: 'succeeded',
              outputRef: null,
              durationMs: 100,
              stepStatus: 'succeeded',
              error: null,
              startedAt: null,
            },
          },
        })}
      />,
    );
    const fill = container.querySelector<HTMLElement>('[aria-hidden] > span');
    expect(fill?.style.width).toBe('50%');
  });

  /* One `progressbar` role on screen, and it is the canvas hairline. Two would
     have a screen reader announce the same run twice, and the count is already
     in the chip's own text. */
  it('leaves the progressbar role to the canvas hairline', () => {
    mount(<RunChip progress={progress()} />);
    expect(screen.queryByRole('progressbar')).not.toBeInTheDocument();
  });

  /* "it failed" is never the whole question — "where" follows it every
     time, and the run already knows. */
  it('names the step a run failed at', () => {
    mount(
      <RunChip
        progress={progress({
          status: 'failed',
          endedAt: T0 + 5_000,
          nodes: {
            even: {
              status: 'failed',
              outputRef: null,
              durationMs: 100,
              stepStatus: 'failed',
              error: 'boom',
              startedAt: null,
            },
          },
        })}
      />,
    );
    expect(screen.getByRole('status')).toHaveTextContent('Failed at "even"');
  });
});

/* The chip is the editor's attribution for whichever run is *pinned*, not
   only for one this session started. The drawer that would otherwise name the
   run can be collapsed while the canvas stays painted, so this is the one
   thing on screen that always answers "which execution am I looking at". */
describe('RunChip naming a pinned run', () => {
  function record(overrides: Partial<StudioRun> = {}): StudioRun {
    return {
      id: '01a00f00-0000-7000-8000-00000041c9d3',
      flow_id: 'flow-1',
      flow_version: 0,
      status: 'failed',
      error: null,
      created_at: new Date(Date.now() - 3 * 60 * 60_000).toISOString(),
      started_at: null,
      completed_at: null,
      flow_name: 'Nightly sync',
      trigger_type: 'manual',
      step_count: 2,
      tokens_in: 0,
      tokens_out: 0,
      total_cost_usd: 0,
      trust_status: 'clean',
      ...overrides,
    } as StudioRun;
  }

  it('names a run this session never started — id, status, trigger and when', () => {
    mount(<RunChip run={record()} />);
    const chip = screen.getByRole('status');
    expect(chip).toHaveTextContent('#41c9d3');
    // `startedByLabel` reads `flow_version: 0` as a manual test — the same
    // words the runs list uses for the same run.
    expect(chip).toHaveTextContent('Failed · Manual test · 3h ago');
  });

  it('says when the pinned run is the flow\u2019s newest, and stays quiet when it is not', () => {
    const { unmount } = mount(<RunChip run={record()} isLatest />);
    expect(screen.getByRole('status')).toHaveTextContent('Latest');
    unmount();

    mount(<RunChip run={record()} />);
    expect(screen.getByRole('status')).not.toHaveTextContent('Latest');
  });

  it('keeps the bar to glyph and id, the rest in the menu header (toolbar diet)', () => {
    mount(<RunChip run={record()} isLatest />);
    openDetails();
    expect(screen.getByText('Manual test · 3h ago · Latest · 2 steps')).toBeInTheDocument();
  });

  it('heads the menu with the run, its measures off the record, and why it failed', () => {
    const started = Date.now() - 3 * 60 * 60_000;
    mount(
      <RunChip
        run={record({
          started_at: new Date(started).toISOString(),
          completed_at: new Date(started + 14_000).toISOString(),
          error: { message: 'TimeoutError: upstream did not respond in 10s' },
        })}
      />,
    );
    openDetails();
    expect(screen.getByText('#41c9d3 · Failed')).toBeInTheDocument();
    expect(screen.getByText('Manual test · 3h ago · 14s · 2 steps')).toBeInTheDocument();
    expect(screen.getByText('TimeoutError: upstream did not respond in 10s')).toBeInTheDocument();
  });

  it('speaks the whole \u00a76.2 vocabulary, not just the stream\u2019s four', () => {
    mount(<RunChip run={record({ status: 'awaiting_human' })} />);
    // Plain language, and `RunStatusBadge`'s words — never the enum.
    expect(screen.getByRole('status')).toHaveTextContent('Waiting for you');
  });

  it('offers the run page and the way back to build mode', () => {
    const onClear = vi.fn();
    mount(<RunChip run={record()} onClear={onClear} />);
    openDetails();
    expect(screen.getByRole('menuitem', { name: 'Open run page' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('menuitem', { name: 'Clear run' }));
    expect(onClear).toHaveBeenCalled();
  });

  it('has nothing to clear when nothing is pinned', () => {
    mount(<RunChip triggerError="Monthly budget reached" />);
    openDetails();
    expect(
      screen.queryByRole('menuitem', { name: 'Clear run' }),
    ).not.toBeInTheDocument();
  });

  describe('run view modes', () => {
    function mountWithQueries(ui: ReactElement) {
      return mount(<QueryClientProvider client={new QueryClient()}>{ui}</QueryClientProvider>);
    }

    it('reads as read-only, with the version that ran, while a run is viewed', () => {
      mountWithQueries(<RunChip run={record()} readOnlyVersion="v7" />);
      const chip = screen.getByRole('status');
      expect(chip).toHaveTextContent('v7 ·');
      expect(chip).toHaveTextContent('Read-only');
    });

    it('says nothing about read-only outside view mode', () => {
      mountWithQueries(<RunChip run={record()} />);
      expect(screen.getByRole('status')).not.toHaveTextContent('Read-only');
    });

    it('offers editing the draft with the data, and a re-run of the draft', () => {
      const onEditWithData = vi.fn();
      const onRerun = vi.fn();
      mountWithQueries(
        <RunChip run={record()} readOnlyVersion="v7" onEditWithData={onEditWithData} onRerun={onRerun} />,
      );
      openDetails();
      // Saving as a test case is the header's while viewing, not the chip's.
      expect(screen.queryByRole('menuitem', { name: 'Save as test case' })).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole('menuitem', { name: 'Edit the draft with this data' }));
      expect(onEditWithData).toHaveBeenCalled();
      openDetails();
      fireEvent.click(screen.getByRole('menuitem', { name: 'Rerun' }));
      expect(onRerun).toHaveBeenCalled();
    });

    it('saves the run as a test case from its menu', () => {
      const onSaveAsCase = vi.fn();
      mountWithQueries(<RunChip run={record()} onSaveAsCase={onSaveAsCase} />);
      openDetails();
      fireEvent.click(screen.getByRole('menuitem', { name: 'Save as test case' }));
      expect(onSaveAsCase).toHaveBeenCalled();
    });

    it('offers the way back to the run as it ran, from the draft with its data', () => {
      const onViewAsRan = vi.fn();
      mountWithQueries(<RunChip run={record()} onViewAsRan={onViewAsRan} />);
      openDetails();
      fireEvent.click(screen.getByRole('menuitem', { name: 'View this run as it ran' }));
      expect(onViewAsRan).toHaveBeenCalled();
    });
  });
});
