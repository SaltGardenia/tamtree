import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { newRunProgress, type NodeRunState, type RunProgress } from './run';
import { runChipTag, runModeBanner } from './run-mode';
import { RunModeBanner } from './RunModeBanner';

const done = (overrides: Partial<NodeRunState> = {}): NodeRunState => ({
  status: 'succeeded',
  outputRef: null,
  durationMs: 1,
  stepStatus: 'succeeded',
  error: null,
  startedAt: null,
  ...overrides,
});

function progress(nodes: Record<string, NodeRunState>, overrides: Partial<RunProgress> = {}): RunProgress {
  return { ...newRunProgress('run-1', 6, 0), nodes, ...overrides };
}

const SENDING = ['voice', 's3', 'yt'];
describe('runModeBanner while the run is going', () => {
  const going = progress({ topic: done() }, { status: 'running' });

  it('reads the run from its steps', () => {
    const elsewhere = progress({ voice: done({ dryRun: true }) }, { status: 'running' });
    expect(runModeBanner(elsewhere, SENDING)).toMatchObject({ tone: 'dry' });
  });

  it('says nothing for a run that touches nothing outside Tamtree', () => {
    expect(runModeBanner(going, [])).toBeNull();
    expect(runModeBanner(null, SENDING)).toBeNull();
  });
});

describe('runModeBanner once the run has ended', () => {
  it('goes still and past tense', () => {
    const ended = progress({ topic: done(), voice: done({ dryRun: true }) }, { status: 'succeeded' });
    expect(runModeBanner(ended, SENDING)).toEqual({
      tone: 'dry',
      text: 'Dry run · nothing was sent',
      dryNote: null,
      meta: '2 steps',
      running: false,
    });
  });

  it('counts what was sent, and names where a failed run stopped', () => {
    const stopped = progress(
      { voice: done(), s3: done(), yt: done({ status: 'failed', stepStatus: 'failed' }) },
      { status: 'failed' },
    );
    expect(runModeBanner(stopped, SENDING)).toMatchObject({
      tone: 'sending',
      text: 'Live · 2 sent',
      meta: 'stopped at yt',
      running: false,
    });
  });

  it('does not call a live run that failed at its send a dry run', () => {
    const failed = progress({ voice: done({ status: 'failed', stepStatus: 'failed' }) }, { status: 'failed' });
    expect(runModeBanner(failed, SENDING)).toMatchObject({
      tone: 'sending',
      text: 'Live · nothing was sent',
      meta: 'stopped at voice',
    });
  });
});

describe('runChipTag', () => {
  it('is Dry run, a mix, or nothing for an all-live run', () => {
    expect(runChipTag(progress({ voice: done({ dryRun: true }) }), SENDING)).toBe('Dry run');
    expect(runChipTag(progress({ voice: done(), s3: done({ dryRun: true }) }), SENDING)).toBe('1 sent · 1 dry');
    expect(runChipTag(progress({ voice: done() }), SENDING)).toBeNull();
  });
});

describe('RunModeBanner', () => {
  it('breathes while the run is going, in the run’s colour', () => {
    render(<RunModeBanner banner={{ tone: 'sending', text: 'Live · 2 sending', dryNote: '· 1 dry', meta: 'step 3 of 6', running: true }} />);
    const banner = screen.getByRole('status');
    expect(banner).toHaveTextContent('Live · 2 sending· 1 drystep 3 of 6');
    expect(banner.className).toContain('tamtree-banner-sending');
    expect(banner.querySelector('svg')!.getAttribute('class')).toContain('tamtree-sending-glow');
  });

  it('is still once the run has ended', () => {
    render(<RunModeBanner banner={{ tone: 'dry', text: 'Dry run · nothing was sent', dryNote: null, meta: '6 steps', running: false }} />);
    const banner = screen.getByRole('status');
    expect(banner.className).not.toContain('tamtree-banner');
    expect(banner.querySelector('svg')!.getAttribute('class')).not.toContain('glow');
  });
});
