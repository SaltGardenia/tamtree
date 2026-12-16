import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { useUpstreamSweep } from './useUpstreamSweep';
import type { Skill } from '../../lib/api/skills';

const checkSkillUpstream = vi.hoisted(() => vi.fn());
vi.mock('../../lib/api/skills', () => ({ checkSkillUpstream }));

function gitSkill(index: number): Skill {
  return {
    id: `01980000-0000-7000-8000-${String(index).padStart(12, '0')}`,
    name: `skill-${index}`,
    description: '',
    content_md: '',
    version: 1,
    skill_version_id: `01980000-0000-7000-8000-${String(index).padStart(12, 'a')}`,
    scan_status: 'clean',
    scan_findings: [],
    created_at: '2026-08-01T10:00:00Z',
    updated_at: '2026-08-01T10:00:00Z',
    attached_agents: 0,
    source: { kind: 'git' },
  } as unknown as Skill;
}

function wrapper({ children }: { children: React.ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

afterEach(() => {
  vi.clearAllMocks();
});

describe('useUpstreamSweep', () => {
  it('caps how many checks are in flight at once', async () => {
    // Each check spawns a server-side `git ls-remote` with a 30 s timeout, and
    // one import can create 200 skills — the throttle covers the steady state
    // but not the first load after a bulk import.
    let inFlight = 0;
    let peak = 0;
    const release: (() => void)[] = [];
    checkSkillUpstream.mockImplementation(() => {
      inFlight += 1;
      peak = Math.max(peak, inFlight);
      return new Promise((resolve) => {
        release.push(() => {
          inFlight -= 1;
          resolve({ throttled: true });
        });
      });
    });

    const skills = Array.from({ length: 40 }, (_, index) => gitSkill(index));
    renderHook(() => useUpstreamSweep(skills), { wrapper });

    await waitFor(() => expect(release.length).toBeGreaterThan(0));
    // Drain, letting the workers pick up their next task as each resolves.
    for (let drained = 0; drained < skills.length; drained += 1) {
      await waitFor(() => expect(release.length).toBeGreaterThan(drained));
      release[drained]();
    }

    await waitFor(() => expect(checkSkillUpstream).toHaveBeenCalledTimes(skills.length));
    expect(peak).toBeLessThanOrEqual(4);
  });

  it('checks only the git-imported skills, and not at all when there are none', async () => {
    checkSkillUpstream.mockResolvedValue({ throttled: true });
    const skills = [gitSkill(1), { ...gitSkill(2), source: null } as Skill];
    renderHook(() => useUpstreamSweep(skills), { wrapper });

    await waitFor(() => expect(checkSkillUpstream).toHaveBeenCalledTimes(1));
    expect(checkSkillUpstream).toHaveBeenCalledWith(skills[0].id);
  });
});
