/**
 * What a row spent — `claude-opus-5 · 1,020 tokens · $0.0042`.
 *
 * One of the run-detail gaps, and the smallest of the twelve: the fields
 * have been on the wire for a long time, `/runs/:id` has always printed them, and
 * the editor's drawer fetched the identical rows and dropped them in the tree
 * builder. What was missing was never data.
 *
 * Two things about it are deliberate.
 *
 * **It takes a `RunNode`, not a `StepOut`.** The page has the raw row and the
 * drawer does not — the drawer's model is the tree — so a component over
 * `StepOut` could only ever have served one of the two surfaces, which is how
 * the central finding (two renderings of one run drift, and
 * the one nobody is looking at is the wrong one) reproduces itself one gap at a
 * time. Over `RunNode` it serves both, and it inherits the rollup for free: on
 * a sub-flow's row it prints what the sub-flow cost, and on the run's own row
 * it prints the whole run's bill.
 *
 * **It renders nothing rather than zeros.** A step that called no model has no
 * cost story, and `$0.00 · 0 tokens` under every `set_fields` row in a
 * forty-row run is a column of noise to look past. Absence here means *this row
 * spent nothing*, which is exactly what the reader would conclude anyway.
 *
 * **A row that spent tokens always shows a cost**. The old `cost > 0`
 * guard was the same silence applied to a different fact: a step whose model
 * nothing could price spent real money and printed nothing at all, which is
 * indistinguishable from a `set_fields` row. It now prints `—`, and the title
 * says why.
 */

import { costSourceNote, formatTokens, formatUsd } from '../../lib/ui/format';
import { cn } from '../../lib/ui/utils';
import type { RunNode } from './runtree/run-tree';

export interface StepUsageProps {
  node: Pick<RunNode, 'tokensIn' | 'tokensOut' | 'costUsd' | 'costSource' | 'model' | 'pinned' | 'reuse'>;
  className?: string;
}

export function StepUsage({ node, className }: StepUsageProps) {
  const tokens = (node.tokensIn ?? 0) + (node.tokensOut ?? 0);
  const cost = node.costUsd ?? 0;
  const source = node.costSource ?? null;
  if (node.pinned) {
    /* A pinned step never ran. Its zero is "not re-run in this run", and the
       cost of the data it replays was paid by the run it was pinned from.
       A resumed run says which stand-in it was, and owns up
       to reusing an output its step or input no longer matches. */
    return (
      <span
        data-testid="step-usage"
        className={cn('text-xs text-ink-3', className)}
        title={
          node.reuse?.stale
            ? 'Reused although this step or its input had changed since that run.'
            : undefined
        }
      >
        {reuseLabel(node.reuse)}
        {node.reuse?.stale && <span className="text-warn-ink"> (changed since)</span>}
      </span>
    );
  }
  /* `source` counts as usage on its own: a speech or video call nobody could
     price reports no tokens and no cost, and hiding it here was the step-level
     half of reading `free` over real spend. */
  if (tokens === 0 && cost === 0 && !node.model && source === null) return null;
  return (
    <span
      data-testid="step-usage"
      className={cn('flex flex-wrap items-center gap-1.5 text-xs text-ink-3', className)}
    >
      {node.model && (
        <span className="rounded bg-surface-2 px-1.5 py-0.5 font-mono">{node.model}</span>
      )}
      {tokens > 0 && <span className="tabular-nums">{formatTokens(tokens)} tokens</span>}
      {(cost > 0 || tokens > 0 || source !== null) && (
        <span className="tabular-nums" title={costSourceNote(source)}>
          {formatUsd(node.costUsd ?? null, source)}
        </span>
      )}
    </span>
  );
}

/** "reused from run #x", "from the test case, not re-run", or a pin's line. */
export function reuseLabel(reuse: RunNode['reuse']): string {
  if (reuse?.source === 'recorded') {
    return reuse.fromRunId ? `reused from run #${reuse.fromRunId.slice(-6)}` : 'reused, not re-run';
  }
  if (reuse?.source === 'case') return 'from the test case, not re-run';
  return 'pinned, not re-run';
}
