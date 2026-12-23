import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import {
  RUN_STATUS_WORD,
  RunStatusBadge,
  startedByLabel,
  stoppedByLabel,
} from './RunStatusBadge';

describe('RunStatusBadge', () => {
  it('speaks the one vocabulary, for every surface that names a run', () => {
    expect(RUN_STATUS_WORD.succeeded).toBe('Done');
    expect(RUN_STATUS_WORD.cancelled).toBe('Stopped');
    render(<RunStatusBadge status="succeeded" />);
    expect(screen.getByText('Done')).toBeInTheDocument();
  });

  it('carries a shape as well as a tint, including where it once had neither', () => {
    /* The dot this replaced said only *there is a state here*, and three
       statuses had no dot at all — so `Stopped` and `Skipped` were told apart
       from `Queued` by their words and nothing else, on a badge whose whole job
       is to be read at a glance. */
    for (const status of ['succeeded', 'failed', 'running', 'queued', 'cancelled', 'skipped']) {
      const { container, unmount } = render(<RunStatusBadge status={status} />);
      expect(container.querySelector('svg')).not.toBeNull();
      // The word carries the meaning; the glyph must not announce it twice.
      expect(container.querySelector('svg')?.getAttribute('aria-hidden')).toBe('true');
      unmount();
    }
  });

  it('falls back to the wire word for a status nobody has named yet', () => {
    render(<RunStatusBadge status="quarantined" />);
    expect(screen.getByText('quarantined')).toBeInTheDocument();
  });

  it('calls a draft run what it is, whatever triggered it', () => {
    expect(startedByLabel({ flow_version: 0, trigger_type: 'api' })).toBe('Manual test');
    expect(startedByLabel({ flow_version: 3, trigger_type: 'webhook' })).toBe('Webhook');
  });
  it('says who stopped a stopped run, and nothing otherwise', () => {
    const stopped = (stopped_by: string | null, stopped_by_name: string | null = null) =>
      stoppedByLabel({ status: 'cancelled', stopped_by, stopped_by_name });
    expect(stopped('user:1f0c', 'Ada')).toBe('Ada');
    expect(stopped('user:1f0c')).toBe('a person');
    expect(stopped('budget')).toBe('the budget limit');
    expect(stopped('apikey:k1')).toBe('an API key');
    expect(stopped(null)).toBeNull();
    expect(stoppedByLabel({ status: 'failed', stopped_by: 'budget' })).toBeNull();
  });
});
