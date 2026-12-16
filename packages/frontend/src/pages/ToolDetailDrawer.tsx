/**
 * Tool detail drawer — makes a tool *legible* (what it is, where it comes from,
 * what arguments it takes) and *actionable*: an admin can flip its risk level
 * ("mark read-only"), and any editor can test-run it through the same
 * ToolRuntime the worker uses (the Inspector, `POST /api/tools/{id}/test`).
 */

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useState } from 'react';

import { Button, Input, ParamTable, SlidePanel, Switch } from '../components/ui';
import { comesFrom } from '../lib/mcp/tool-display';
import { readSchemaProps } from '../lib/tool-schema';
import { setToolRisk, testTool, type Tool, type ToolTestResult } from '../lib/api/tools';

function Pill({ tone, children }: { tone: 'good' | 'warn' | 'danger' | 'neutral'; children: React.ReactNode }) {
  const cls = {
    good: 'bg-good-soft text-good-ink',
    warn: 'bg-warn-soft text-warn-ink',
    danger: 'bg-danger-soft text-danger-ink',
    neutral: 'bg-neutral-soft text-ink-2',
  }[tone];
  return (
    <span className={`rounded-full px-2 py-0.5 text-sm font-semibold ${cls}`}>{children}</span>
  );
}

export function ToolDetailDrawer({
  tool,
  open,
  onClose,
  canGovern,
}: {
  tool: Tool | null;
  open: boolean;
  onClose: () => void;
  canGovern: boolean;
}) {
  const queryClient = useQueryClient();
  const props = useMemo(
    () => (tool ? readSchemaProps(tool.input_schema) : []),
    [tool],
  );

  // Inspector state — reset whenever the drawer targets a different tool.
  const [values, setValues] = useState<Record<string, string>>({});
  const [rawJson, setRawJson] = useState('{}');
  const [jsonMode, setJsonMode] = useState(false);
  const [confirmed, setConfirmed] = useState(false);
  const [result, setResult] = useState<ToolTestResult | null>(null);

  useEffect(() => {
    setValues({});
    setRawJson('{}');
    setJsonMode(props.length === 0);
    setConfirmed(false);
    setResult(null);
  }, [tool?.id, props.length]);

  const risk = useMutation({
    mutationFn: (sideEffecting: boolean) => setToolRisk(tool!.id, sideEffecting),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['tools'] }),
  });

  const run = useMutation({
    mutationFn: (input: Record<string, unknown>) =>
      testTool(tool!.id, input, tool!.side_effecting),
    onSuccess: setResult,
  });

  if (!tool)
    return (
      <SlidePanel isOpen={open} onClose={onClose} title="" width={810}>
        {null}
      </SlidePanel>
    );

  const approved = tool.review_status === 'approved';

  function buildInput(): Record<string, unknown> | null {
    if (jsonMode) {
      try {
        const parsed = JSON.parse(rawJson || '{}');
        return typeof parsed === 'object' && parsed !== null ? parsed : {};
      } catch {
        return null; // signals a parse error to the caller
      }
    }
    const input: Record<string, unknown> = {};
    for (const prop of props) {
      const raw = values[prop.name];
      if (raw === undefined || raw === '') continue;
      if (prop.type === 'number' || prop.type === 'integer') {
        const n = Number(raw);
        input[prop.name] = Number.isNaN(n) ? raw : n;
      } else if (prop.type === 'boolean') {
        input[prop.name] = raw === 'true';
      } else if (prop.type === 'object' || prop.type === 'array') {
        try {
          input[prop.name] = JSON.parse(raw);
        } catch {
          input[prop.name] = raw;
        }
      } else {
        input[prop.name] = raw;
      }
    }
    return input;
  }

  const parseError = jsonMode && buildInput() === null;
  const runDisabled =
    !approved || run.isPending || parseError || (tool.side_effecting && !confirmed);

  return (
    <SlidePanel isOpen={open} onClose={onClose} title={tool.name} width={810}>
      {/* Overview */}
      <div className="flex flex-wrap items-center gap-2">
        <Pill tone="neutral">{comesFrom(tool)}</Pill>
        {tool.side_effecting ? (
          <Pill tone="warn">Needs approval</Pill>
        ) : (
          <Pill tone="neutral">Read-only</Pill>
        )}
        {!approved && (
          <Pill tone={tool.review_status === 'suspended' ? 'danger' : 'warn'}>
            {tool.review_status === 'suspended' ? 'Suspended' : 'Review changes'}
          </Pill>
        )}
      </div>
      <p className="mt-3 text-sm text-ink-2">{tool.description || 'No description provided.'}</p>

      <dl className="mt-4 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-sm">
        <dt className="text-ink-3">Kind</dt>
        <dd className="font-mono text-ink-2">{tool.kind}</dd>
        {tool.endpoint && (
          <>
            <dt className="text-ink-3">Endpoint</dt>
            <dd className="truncate font-mono text-sm text-ink-2">{tool.endpoint}</dd>
          </>
        )}
        {tool.entrypoint && (
          <>
            <dt className="text-ink-3">Entrypoint</dt>
            <dd className="font-mono text-sm text-ink-2">{tool.entrypoint}</dd>
          </>
        )}
        {tool.egress_allowlist.length > 0 && (
          <>
            <dt className="text-ink-3">Egress</dt>
            <dd className="font-mono text-sm text-ink-2">
              {tool.egress_allowlist.join(', ')}
            </dd>
          </>
        )}
      </dl>

      {/* Parameters */}
      <section className="mt-6">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-ink-3">Parameters</h3>
        <div className="mt-2">
          <ParamTable schema={tool.input_schema} />
        </div>
      </section>

      {/* Governance (admins only) */}
      {canGovern && (
        <section className="mt-6 rounded border border-line bg-surface-2 p-4">
          <div className="flex items-start justify-between gap-3">
            <div>
              <h3 className="text-sm font-semibold text-ink">Risk level</h3>
              <p className="mt-0.5 text-sm text-ink-3">
                Anything that sends, spends or deletes should need approval — agents pause in the
                Inbox before running it.
              </p>
            </div>
            <label className="flex shrink-0 items-center gap-2 text-sm text-ink-2">
              {tool.side_effecting ? 'Needs approval' : 'Read-only'}
              <Switch
                checked={tool.side_effecting}
                disabled={risk.isPending}
                onCheckedChange={(next) => risk.mutate(next)}
              />
            </label>
          </div>
          {risk.isError && (
            <p className="mt-2 text-sm text-danger-ink">
              Couldn’t change the risk level — you may not have permission.
            </p>
          )}
        </section>
      )}

      {/* Inspector */}
      <section className="mt-6">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-ink-3">
          Test this tool
        </h3>
        {!approved ? (
          <p className="mt-2 text-sm text-ink-3">
            This tool is waiting for review. Approve it before testing.
          </p>
        ) : (
          <>
            <div className="mt-2 flex items-center justify-between">
              <p className="text-sm text-ink-3">
                Runs once, right now, as you — results aren’t saved.
              </p>
              {props.length > 0 && (
                <button
                  type="button"
                  className="text-sm font-medium text-ink-3 hover:text-ink-2"
                  onClick={() => setJsonMode((m) => !m)}
                >
                  {jsonMode ? 'Use form' : 'Edit as JSON'}
                </button>
              )}
            </div>

            {jsonMode ? (
              <textarea
                className="mt-2 h-28 w-full rounded border border-line bg-surface px-3 py-2 font-mono text-sm text-ink outline-none focus:border-brand"
                value={rawJson}
                onChange={(event) => setRawJson(event.target.value)}
                spellCheck={false}
              />
            ) : (
              <div className="mt-2 flex flex-col gap-2.5">
                {props.map((prop) => (
                  <div key={prop.name} className="flex flex-col gap-1">
                    <label className="text-sm text-ink-2" htmlFor={`arg-${prop.name}`}>
                      <code className="font-mono">{prop.name}</code>
                      {prop.required && <span className="text-danger-ink"> *</span>}
                    </label>
                    {prop.type === 'boolean' ? (
                      <Switch
                        checked={values[prop.name] === 'true'}
                        onCheckedChange={(next) =>
                          setValues((v) => ({ ...v, [prop.name]: String(next) }))
                        }
                      />
                    ) : (
                      <Input
                        id={`arg-${prop.name}`}
                        type={prop.type === 'number' || prop.type === 'integer' ? 'number' : 'text'}
                        value={values[prop.name] ?? ''}
                        onChange={(event) =>
                          setValues((v) => ({ ...v, [prop.name]: event.target.value }))
                        }
                      />
                    )}
                  </div>
                ))}
              </div>
            )}

            {parseError && (
              <p className="mt-2 text-sm text-danger-ink">That isn’t valid JSON.</p>
            )}

            {tool.side_effecting && (
              <label className="mt-3 flex items-start gap-2 rounded border border-warn-soft bg-warn-soft/40 px-3 py-2 text-sm text-warn-ink">
                <input
                  type="checkbox"
                  className="mt-0.5"
                  checked={confirmed}
                  onChange={(event) => setConfirmed(event.target.checked)}
                />
                <span>
                  This tool performs a real action (it may send, spend or change data). Run it for
                  real.
                </span>
              </label>
            )}

            <Button
              className="mt-3"
              variant="secondary"
              disabled={runDisabled}
              onClick={() => {
                const input = buildInput();
                if (input === null) return;
                setResult(null);
                run.mutate(input);
              }}
            >
              {run.isPending ? 'Running…' : 'Run'}
            </Button>

            {run.isError && (
              <p className="mt-2 text-sm text-danger-ink">
                Couldn’t run the tool — {run.error instanceof Error ? run.error.message : 'try again.'}
              </p>
            )}

            {result && (
              <div className="mt-3 rounded border border-line bg-surface-2">
                <div className="flex items-center gap-2 border-b border-line px-3 py-2">
                  {result.ok ? <Pill tone="good">Success</Pill> : <Pill tone="danger">Error</Pill>}
                  <span className="text-sm text-ink-3">{result.duration_ms} ms</span>
                  {result.deduplicated && <Pill tone="neutral">deduplicated</Pill>}
                </div>
                <pre className="max-h-64 overflow-auto px-3 py-2 font-mono text-sm text-ink-2">
                  {result.ok
                    ? JSON.stringify(result.output, null, 2)
                    : (result.error ?? 'Unknown error')}
                </pre>
              </div>
            )}
          </>
        )}
      </section>
    </SlidePanel>
  );
}
