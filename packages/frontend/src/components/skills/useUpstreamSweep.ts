/**
 * The page-load update check — one pass, never a poller.
 *
 * For each git-imported skill on the page, one `check-upstream` without
 * `force`. The server throttles a stored answer for 24 h, so this is usually
 * zero network calls; when it isn't, it is one cheap `git ls-remote` per
 * repository. Failures are swallowed on purpose: a repository that is private,
 * renamed or simply down should leave the badge exactly as it was, not put an
 * error on a listing the user opened to do something else.
 *
 * **Deliberately not a background poller** (scope guard, and the reason is
 * security, not effort): Datadog's supply-chain work names automatic upstream
 * fetching as a vector, so every fetch in this product happens on a page the
 * user opened or a button they pressed. This hook runs once per mount and
 * stops.
 */

import { useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef } from 'react';

import { checkSkillUpstream, type Skill } from '../../lib/api/skills';

/**
 * How many checks are in flight at once. The 24 h throttle makes the steady
 * state nearly free, but it is exactly the *first* load after a bulk import
 * that it cannot cover — and one import can create 200 skills, each check
 * spawning a server-side `git ls-remote` with a 30 s timeout. The whole sweep
 * still completes; it just stops arriving as one burst.
 */
const SWEEP_CONCURRENCY = 4;

/** `Promise.allSettled` over a bounded number of workers, results in order. */
async function settleWithLimit<T>(
  tasks: readonly (() => Promise<T>)[],
  limit: number,
): Promise<PromiseSettledResult<T>[]> {
  const results = new Array<PromiseSettledResult<T>>(tasks.length);
  let next = 0;
  const worker = async (): Promise<void> => {
    for (let index = next++; index < tasks.length; index = next++) {
      try {
        results[index] = { status: 'fulfilled', value: await tasks[index]() };
      } catch (reason) {
        results[index] = { status: 'rejected', reason };
      }
    }
  };
  await Promise.all(Array.from({ length: Math.min(limit, tasks.length) }, worker));
  return results;
}

export function useUpstreamSweep(skills: Skill[] | undefined): void {
  const queryClient = useQueryClient();
  const swept = useRef(false);

  useEffect(() => {
    if (swept.current || !skills) return;
    swept.current = true;
    const git = skills.filter((skill) => skill.source?.kind === 'git');
    if (git.length === 0) return;

    let cancelled = false;
    void settleWithLimit(
      git.map((skill) => () => checkSkillUpstream(skill.id)),
      SWEEP_CONCURRENCY,
    ).then((results) => {
      // Re-read the list only when a check actually went to the network — a
      // page where every answer came from the throttle changed nothing.
      const moved = results.some(
        (result) => result.status === 'fulfilled' && !result.value.throttled,
      );
      if (!cancelled && moved) void queryClient.invalidateQueries({ queryKey: ['skills'] });
    });
    return () => {
      cancelled = true;
    };
  }, [skills, queryClient]);
}
