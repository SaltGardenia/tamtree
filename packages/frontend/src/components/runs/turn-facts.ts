/**
 * What one chat turn came to, as the short facts a reader scans a
 * conversation for: who the lead asked, how much work it was, what it cost in
 * tokens and time, and what the guardrails did. The turn's row carries the
 * counts; who was asked and the checks are read off its trace with the same
 * `turnStrip` the run page's crew tile uses, so the two cannot disagree.
 */

import type { StudioRun } from '../../lib/api/flows';
import { formatDuration, runDurationMs } from '../../lib/ui/format';
import type { TurnStrip } from './step-tree';

export interface TurnFact {
  /** Stable, for React keys and tests. */
  key: 'asked' | 'steps' | 'tokens' | 'time' | 'checks';
  text: string;
}

const MOVING = new Set(['queued', 'running']);

const plural = (n: number, one: string, many = `${one}s`) =>
  `${n.toLocaleString()} ${n === 1 ? one : many}`;

/** The facts, in reading order. A fact the turn has nothing to say about is
 *  left out rather than shown as zero: a turn that asked no member says
 *  nothing about members. `strip` is null until the turn's trace is read. */
export function turnFacts(run: StudioRun, strip: TurnStrip | null): TurnFact[] {
  const facts: TurnFact[] = [];
  const moving = MOVING.has(run.status);
  if (strip && strip.members.length > 0) {
    facts.push({ key: 'asked', text: `Asked ${strip.members.join(', ')}` });
  }
  if (run.step_count > 0) facts.push({ key: 'steps', text: plural(run.step_count, 'step') });
  // Rolled up when the run ends, so a moving turn's zero is not yet a count.
  const tokens = run.tokens_in + run.tokens_out;
  if (!moving && tokens > 0) facts.push({ key: 'tokens', text: plural(tokens, 'token') });
  if (!moving) facts.push({ key: 'time', text: formatDuration(runDurationMs(run)) });
  if (strip) {
    const ran = strip.checksActed + strip.checksErrored;
    if (ran > 0) {
      facts.push({
        key: 'checks',
        text:
          plural(ran, 'check') +
          (strip.checksErrored > 0 ? ` · ${strip.checksErrored} couldn’t run` : ''),
      });
    }
  }
  return facts;
}
