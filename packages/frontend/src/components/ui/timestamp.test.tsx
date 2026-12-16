import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import { setDisplayPreferences } from '../../lib/ui/format';
import { Timestamp } from './timestamp';

const NOW = Date.parse('2026-11-21T12:00:00Z');

afterEach(() => setDisplayPreferences({}));

describe('Timestamp', () => {
  it('shows a relative time with the full moment and zone on hover', () => {
    setDisplayPreferences({ timezone: 'Asia/Tokyo', timeFormat: '24h' });
    render(<Timestamp iso="2026-11-21T11:55:00Z" format="relative" now={NOW} />);
    const time = screen.getByText('5 min ago');
    expect(time.tagName).toBe('TIME');
    expect(time.getAttribute('dateTime')).toBe('2026-11-21T11:55:00Z');
    expect(time.getAttribute('title')).toContain('20:55');
    expect(time.getAttribute('title')).toMatch(/Japan|Tokyo|GMT\+9/);
  });

  it('reads epoch milliseconds and the compact and short forms', () => {
    setDisplayPreferences({ timezone: 'UTC', timeFormat: '24h' });
    const { rerender } = render(
      <Timestamp iso={NOW - 3 * 3_600_000} format="compact" now={NOW} />,
    );
    expect(screen.getByText('3h')).toBeInTheDocument();
    rerender(<Timestamp iso="2026-11-21T09:00:00Z" now={NOW} />);
    expect(screen.getByText('Today 09:00')).toBeInTheDocument();
  });
});
