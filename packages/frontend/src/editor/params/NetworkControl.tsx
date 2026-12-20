import { useQuery } from '@tanstack/react-query';

import { SelectControl } from '../../components/fields/param-fields';
import { getAppRuntime } from '../../lib/api/app-runtime';
import { cn } from '../../lib/ui/utils';
import type { ParamField } from '../types';
import { CONTROL_CLASS } from './controls';
import { PanelField } from './PanelField';

/** Read a stored `network_hosts` param into editable strings. Accepts the plain
 *  list we write and the `{key, value}` row shape a hand-written flow might use,
 *  so neither form silently drops the hosts someone configured. */
function normalizeHostRows(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.map((entry) =>
    typeof entry === 'string'
      ? entry
      : entry && typeof entry === 'object' && 'value' in entry
        ? String((entry as { value: unknown }).value ?? '')
        : '',
  );
}

/** Egress for the Code and App nodes: the level, the host rows that only matter at
 *  `allowlist`, and the warning that full access carries. Rendered as one section
 *  because the three only make sense together — a level select on its own leaves
 *  people wondering where to type the websites.
 *
 *  What this control offers is not the same for both. An App step runs in
 *  the App Runtime, where the pod's one route out is an HTTP proxy holding
 *  the workspace's allowlist — so 'Full internet access' does not exist, a raw
 *  socket does not connect, and a workspace whose admin has allowed nothing
 *  reaches nothing where the sandbox reached everything. All three are silent
 *  failures from here: the step just cannot connect, on a website this panel
 *  lists as allowed. The tier's own sentences come from `/api/app-runtime`, so
 *  the description of the boundary lives with the boundary. */
export function NetworkControl({
  field,
  level,
  hosts,
  onChange,
  isAppNode,
}: {
  field: ParamField;
  level: string;
  hosts: unknown;
  onChange: (name: string, value: unknown) => void;
  /** Only an App step runs in the App Runtime. A Code step is built-in code
   *  execution and always runs in this app's own sandbox. */
  isAppNode: boolean;
}) {
  const rows = normalizeHostRows(hosts);
  const commit = (next: string[]) => onChange('network_hosts', next);
  // Every editor session asks once; the answer changes when an admin provisions
  // a runtime, not while a step is being edited.
  const runtime = useQuery({
    queryKey: ['app-runtime'],
    queryFn: getAppRuntime,
    enabled: isAppNode,
  });
  const inAppRuntime = isAppNode && runtime.data?.tier === 'app_runtime';
  const note = inAppRuntime ? runtime.data?.egress_note : null;
  return (
    <PanelField label={field.label}>
      <SelectControl
        field={field}
        value={level || 'off'}
        onChange={(value) => onChange('network', value)}
      />
      {level === 'allowlist' && (
        <div className="flex flex-col gap-2 pt-1">
          {rows.length === 0 && (
            <p className="text-sm text-ink-3">
              No websites yet — your code can’t reach anything until you add one.
            </p>
          )}
          {rows.map((host, index) => (
            <div key={index} className="flex items-start gap-1.5">
              <input
                aria-label={`Allowed website ${index + 1}`}
                placeholder="api.example.com"
                className={cn(CONTROL_CLASS, 'font-mono text-sm', 'flex-1')}
                value={host}
                spellCheck={false}
                onChange={(event) =>
                  commit(rows.map((row, i) => (i === index ? event.target.value : row)))
                }
              />
              <button
                type="button"
                aria-label={`Remove website ${index + 1}`}
                className="touch-target shrink-0 rounded-sm border border-line-2 px-2 py-[7px] text-sm text-ink-3 hover:bg-surface-2"
                onClick={() => commit(rows.filter((_, i) => i !== index))}
              >
                ✕
              </button>
            </div>
          ))}
          <button
            type="button"
            className="touch-target self-start rounded-btn border border-line-2 px-2.5 py-1 text-sm font-semibold text-ink-2 hover:bg-surface-2"
            onClick={() => commit([...rows, ''])}
          >
            + Add website
          </button>
          <p className="text-sm text-ink-3">
            Subdomains are included. In Python this is a best-effort check; in JavaScript the
            runtime enforces it.
          </p>
        </div>
      )}
      {level === 'full' && !inAppRuntime && (
        <p className="text-sm text-warn-ink">
          Your code can reach any address this server can, including internal ones. Prefer listing
          just the websites you need.
        </p>
      )}
      {/* Not a warning about what this step may reach — a statement that this
          setting has no effect here. The old copy would be actively wrong: full
          access is not a risk this workspace is taking, it is an option the
          runtime does not have. */}
      {level === 'full' && inAppRuntime && (
        <p className="text-sm text-warn-ink">
          This workspace runs code in the App Runtime, where full internet access isn’t available —
          this step will be refused. List the websites it needs instead.
        </p>
      )}
      {note && level !== 'off' && <p className="text-sm text-ink-3">{note}</p>}
      {level !== 'full' && field.description && (
        <p className="text-sm text-ink-3">{field.description}</p>
      )}
    </PanelField>
  );
}
