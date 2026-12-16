/**
 * The inspector's "Test request" affordance for a declarative node.
 *
 * The same probe the extension config form uses, pointed at the node
 * family — a declarative node's implementation *is* an `HttpOperationSpec`, so
 * "does this request work, and does `record_path` find the right thing" is the
 * identical question, and answering it twice in two ways would be the drift
 * BC-F warns about.
 *
 * Offered only for `tier: "declarative"`. A code node's request is Python and
 * there is nothing generic to run; the button's absence there is the honest
 * answer rather than a tick nobody earned.
 */

import { useState } from 'react';

import { probeExtension, type ProbeResult } from '../../lib/api/extensions';
import { cn } from '../../lib/ui/utils';
import { CONTROL_CLASS } from '../params/controls';

export interface DeclarativeNodeTestProps {
  /** The node type — the declarative extension's name in the `nodes` family. */
  nodeType: string;
  /** The step's current params, sent as the probe's config. */
  params: Record<string, unknown>;
  /** The credential bound on this step, if any. */
  credentialId: string | null;
}

export function DeclarativeNodeTest({ nodeType, params, credentialId }: DeclarativeNodeTestProps) {
  const [result, setResult] = useState<ProbeResult | null>(null);
  const [running, setRunning] = useState(false);

  async function run() {
    setRunning(true);
    try {
      setResult(
        await probeExtension('nodes', nodeType, {
          config: params,
          credential_id: credentialId,
        }),
      );
    } catch (cause) {
      setResult({
        ok: false,
        detail: cause instanceof Error ? cause.message : 'Could not reach it.',
        capabilities: null,
        status: null,
        sample_records: null,
        record_count_on_page: null,
      });
    } finally {
      setRunning(false);
    }
  }

  return (
    <div className="flex flex-col gap-2">
      <hr className="border-line" />
      <button
        type="button"
        disabled={running}
        onClick={() => void run()}
        title="Run this step's request once and show what came back"
        className={cn(
          CONTROL_CLASS,
          'w-auto self-start px-3 font-semibold text-brand hover:bg-surface-2 disabled:opacity-60',
        )}
      >
        {running ? 'Testing…' : 'Test request'}
      </button>
      {result && (
        <p
          role="status"
          className={cn('text-sm', result.ok ? 'text-good-ink' : 'text-danger-ink')}
        >
          {result.ok ? 'Request succeeded.' : 'Request failed.'} {result.detail}
        </p>
      )}
      {result?.sample_records && result.sample_records.length > 0 && (
        // The records, not just a tick: `record_path` is the thing a declarative
        // author gets wrong first, and it is invisible from a status code.
        <details className="text-sm">
          <summary className="cursor-pointer font-semibold text-ink-2">
            {result.record_count_on_page} record
            {result.record_count_on_page === 1 ? '' : 's'} on the first page
          </summary>
          <pre className="mt-1.5 max-h-64 overflow-auto rounded bg-surface-2 p-2 text-xs">
            {JSON.stringify(result.sample_records, null, 2)}
          </pre>
        </details>
      )}
    </div>
  );
}
