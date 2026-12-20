import { useEffect, useState } from 'react';

import { importSnippet, listFlowPackages, type PackageSet } from '../../lib/api/packages';
import { cn } from '../../lib/ui/utils';
import type { ParamField } from '../types';
import { CONTROL_CLASS } from './controls';
import { PanelField } from './PanelField';

/** Read a stored `packages` param into editable rows. Accepts the object rows we
 *  write and bare strings, so a hand-written flow shows what it declared. */
function normalizePackageRows(value: unknown): { name: string; version: string }[] {
  if (!Array.isArray(value)) return [];
  return value.map((entry) =>
    typeof entry === 'string'
      ? { name: entry, version: '' }
      : {
          name: String((entry as { name?: unknown })?.name ?? ''),
          version: String((entry as { version?: unknown })?.version ?? ''),
        },
  );
}

/** Packages panel: the rows a Code node declares, each with the
 *  status of the workspace's resolution and a copy-import affordance.
 *
 *  Status is polled rather than pushed because resolution is a save-time job:
 *  the row goes `resolving` when the flow is saved and flips later without the
 *  user doing anything, so a panel that only re-rendered on edit would sit on a
 *  stale "still working" forever. */
export function PackagesControl({
  field,
  value,
  language,
  flowId,
  nodeId,
  onChange,
}: {
  field: ParamField;
  value: unknown;
  language: string;
  flowId: string | undefined;
  nodeId: string;
  onChange: (value: unknown) => void;
}) {
  const rows = normalizePackageRows(value);
  const [status, setStatus] = useState<PackageSet | null>(null);
  const [copied, setCopied] = useState<string | null>(null);

  useEffect(() => {
    if (!flowId || rows.length === 0) {
      setStatus(null);
      return;
    }
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      try {
        const { items } = await listFlowPackages(flowId);
        if (cancelled) return;
        const mine = items.find((item) => item.node_id === nodeId) ?? null;
        setStatus(mine);
        // Stop as soon as there is nothing left to wait for.
        if (mine?.status === 'resolving') timer = setTimeout(poll, 2000);
      } catch {
        // A status read failing is not worth an error state in the panel; the
        // declared rows are still correct and the next save re-checks.
      }
    };
    void poll();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
    // Re-poll when the declared set changes, not on every keystroke.
  }, [flowId, nodeId, JSON.stringify(rows.map((r) => [r.name, r.version]))]);

  const commit = (next: { name: string; version: string }[]) =>
    onChange(next.map((row) => ({ name: row.name.trim(), version: row.version.trim() || null })));

  const resolvedFor = (name: string) =>
    status?.packages.find((p) => p.name === name)?.resolved_version ?? null;

  return (
    <PanelField
      label={field.label}
      accessory={rows.length > 0 && status && <PackageStatusChip status={status.status} />}
    >

      {rows.length === 0 && (
        <p className="text-sm text-ink-3">
          No packages yet — add one to import a public PyPI or npm library.
        </p>
      )}

      {rows.map((row, index) => {
        const resolved = resolvedFor(row.name);
        const snippet = importSnippet(row.name, language);
        return (
          <div key={index} className="flex flex-col gap-1">
            <div className="flex items-start gap-1.5">
              <input
                aria-label={`Package name ${index + 1}`}
                placeholder="package name"
                className={cn(CONTROL_CLASS, 'font-mono text-sm', 'flex-1')}
                value={row.name}
                spellCheck={false}
                onChange={(event) =>
                  commit(rows.map((r, i) => (i === index ? { ...r, name: event.target.value } : r)))
                }
              />
              <input
                aria-label={`Package version ${index + 1}`}
                placeholder="latest"
                className={cn(CONTROL_CLASS, 'font-mono text-sm', 'w-24')}
                value={row.version}
                spellCheck={false}
                onChange={(event) =>
                  commit(
                    rows.map((r, i) => (i === index ? { ...r, version: event.target.value } : r)),
                  )
                }
              />
              <button
                type="button"
                aria-label={`Remove package ${index + 1}`}
                className="touch-target shrink-0 rounded-sm border border-line-2 px-2 py-[7px] text-sm text-ink-3 hover:bg-surface-2"
                onClick={() => commit(rows.filter((_, i) => i !== index))}
              >
                ✕
              </button>
            </div>
            {row.name && (
              <div className="flex items-center gap-2 pl-0.5">
                {resolved && !row.version && (
                  <span className="text-xs text-ink-3">locked to {resolved}</span>
                )}
                <button
                  type="button"
                  className="touch-target text-xs font-semibold text-brand-ink hover:underline"
                  onClick={() => {
                    void navigator.clipboard?.writeText(snippet);
                    setCopied(row.name);
                    setTimeout(() => setCopied(null), 1500);
                  }}
                >
                  {copied === row.name ? 'Copied' : 'Copy import'}
                </button>
                <code className="truncate font-mono text-xs text-ink-3">{snippet}</code>
              </div>
            )}
          </div>
        );
      })}

      <button
        type="button"
        className="touch-target self-start rounded-btn border border-line-2 px-2.5 py-1 text-sm font-semibold text-ink-2 hover:bg-surface-2"
        onClick={() => commit([...rows, { name: '', version: '' }])}
      >
        + Add package
      </button>

      {status?.status === 'failed' && status.error && (
        <p className="text-sm text-danger-ink">{status.error}</p>
      )}
      {field.description && <p className="text-sm text-ink-3">{field.description}</p>}
    </PanelField>
  );
}

function PackageStatusChip({ status }: { status: PackageSet['status'] }) {
  const label =
    status === 'ready' ? 'Ready' : status === 'failed' ? "Couldn't install" : 'Setting up…';
  return (
    <span
      className={cn(
        'rounded-sm px-1.5 py-[2px] text-xs font-semibold',
        status === 'ready' && 'bg-good-soft text-good-ink',
        status === 'failed' && 'bg-danger-soft text-danger-ink',
        status === 'resolving' && 'bg-surface-2 text-ink-3',
      )}
    >
      {label}
    </span>
  );
}
