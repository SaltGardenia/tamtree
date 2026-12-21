/** The step workbench's Input pane: what arrives at this step, as fields,
 *  records or JSON, and the join inputs of a Merge. Moved out of `StepWorkbench.tsx`. */

import { useQueries } from '@tanstack/react-query';
import {
  Braces,
  Check,
  ListTree,
  Loader2,
  MousePointerClick,
  Rows3,
} from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import { ItemRecords } from '../../components/runs/runtree/ItemRecords';
import { getNodeOutput } from '../../lib/api/flows';
import { cn } from '../../lib/ui/utils';
import { type Catalog, fieldDragKey } from '../insertpicker/catalog';
import { buildExpressionCatalog, VARIABLES_GROUP_ID } from '../insertpicker/expression-adapter';
import { InsertPanel } from '../insertpicker/InsertPicker';
import { expressionInsertStrategy } from '../insertpicker/insert-strategy';
import { refKey } from '../params/pill-types';
import { upstreamPorts } from '../params/upstream-ref';
import { useStepContracts } from '../use-step-contract';
import type { VariableSpec } from '../types';
import { useInsertTarget } from './insert-target';
import { dataFields } from '../insertpicker/data-adapter';
import { ORIGIN_LABEL, type StepData } from './flow-data';
import type { PinnedData, PinnedItem } from '../types';
import type { InboundSource } from './MergeInputsCard';
import type { UpstreamRef } from '../params/upstream-ref';
import { type Rail } from './step-rail';
import { inputFieldRef } from './workbench-layout';
import { JsonView, Stepper, Tabs } from './workbench-parts';

const INPUT_TABS = ['fields', 'records', 'json'] as const;

const INPUT_TAB_LABEL = { fields: 'Fields', records: 'Records', json: 'JSON' } as const;

const INPUT_TAB_ICON = { fields: ListTree, records: Rows3, json: Braces } as const;

export function InputPane({
  items: mainItems,
  sourceName,
  loading,
  isFirstStep,
  isTrigger,
  flowId,
  catalog,
  catalogLoading,
  missing = [],
  loadingInput = false,
  onLoadInput,
  pinned,
  ports,
  sourceId,
  sourcePort,
}: {
  items: PinnedItem[];
  sourceName?: string;
  loading: boolean;
  isFirstStep?: boolean;
  isTrigger?: boolean;
  flowId?: string;
  /** Everything this step can read — every step before it, nearest first,
   *  and the flow's variables: the insert picker's own catalogue. */
  catalog: Catalog;
  catalogLoading: boolean;
  /** Earlier steps with no data on this Test with source yet. */
  missing?: string[];
  loadingInput?: boolean;
  onLoadInput?: () => void;
  pinned: boolean;
  /** 3.4: a join's items per input port; one tab each. */
  ports?: Record<string, JoinPort>;
  /** 3.4: the step the items come from, and its port — what a dragged or
   *  copied field references. */
  sourceId?: string;
  sourcePort?: string;
}) {
  const portNames = ports ? Object.keys(ports) : [];
  const [port, setPort] = useState<string | null>(null);
  const activePort = port && portNames.includes(port) ? port : (portNames[0] ?? null);
  const items = activePort && ports ? ports[activePort].items : mainItems;
  const refSource =
    activePort && ports
      ? { id: ports[activePort].from[0], port: ports[activePort].fromPorts[0] }
      : sourceId
        ? { id: sourceId, port: sourcePort }
        : null;
  const [tab, setTab] = useState<(typeof INPUT_TABS)[number]>('fields');
  const target = useInsertTarget();
  const [index, setIndex] = useState(0);
  useEffect(() => setIndex((current) => (current < items.length ? current : 0)), [items.length]);

  if (isFirstStep) {
    return (
      <p className="text-sm text-ink-3" data-testid="input-none">
        {isTrigger
          ? 'A trigger starts the flow — nothing comes in. Its test data is in Settings.'
          : 'Nothing is connected to this step yet.'}
      </p>
    );
  }
  const item = items[index];
  const noItems = (
    <p className="text-sm text-ink-3">
      {loading
        ? 'Loading the input…'
        : 'No data yet. Test the step before this one, or pick a run in Tests.'}
    </p>
  );
  return (
    <div className="flex h-full min-h-0 flex-col gap-2 text-sm">
      {portNames.length > 1 && tab !== 'fields' && (
        <div role="tablist" aria-label="Input ports" className="flex flex-wrap gap-1" data-testid="input-ports">
          {portNames.map((name) => (
            <button
              key={name}
              type="button"
              role="tab"
              aria-selected={name === activePort}
              onClick={() => setPort(name)}
              className={cn(
                'rounded-full border px-2 py-0.5 text-xs',
                name === activePort ? 'border-brand text-brand-ink' : 'border-line-2 text-ink-2',
              )}
            >
              {name} · {ports![name].items.length}
              <span className="text-ink-3"> from {ports![name].from.join(', ')}</span>
            </button>
          ))}
        </div>
      )}
      <Tabs tabs={INPUT_TABS} labels={INPUT_TAB_LABEL} icons={INPUT_TAB_ICON} value={tab} onChange={setTab} />
      {loadingInput ? (
        <p className="flex items-center gap-2 rounded-btn border border-line-2 bg-surface px-2 py-1.5 text-xs text-ink-2" data-testid="input-loading">
          <Loader2 className="size-3.5 animate-spin" aria-hidden /> Running the earlier steps on your test data…
        </p>
      ) : missing.length > 0 && onLoadInput ? (
        <p className="flex flex-wrap items-center gap-x-2 gap-y-1 rounded-btn border border-line-2 bg-surface px-2 py-1.5 text-xs text-ink-2" data-testid="input-missing">
          <span>
            {missing.join(', ')} {missing.length === 1 ? "hasn't" : "haven't"} run on this test data
            {catalog.steps.some((group) => group.kindLabel === 'last run') ? ' (showing the last run)' : ''}.
          </span>
          <button type="button" onClick={onLoadInput} className="font-[650] text-brand-ink underline">
            Run earlier steps
          </button>
        </p>
      ) : null}
      {tab === 'fields' ? (
        <InputFields flowId={flowId} catalog={catalog} loading={catalogLoading} />
      ) : items.length === 0 ? (
        noItems
      ) : (
        <>
          <div className="flex items-center justify-between gap-2 text-xs text-ink-3">
            <span className="min-w-0 truncate">
              {sourceName ? <>from <span className="font-[650] text-ink-2">{sourceName}</span></> : null}
              {pinned ? ' · pinned' : ''}
            </span>
            {items.length > 1 && (
              <Stepper
                testId="input-item-stepper"
                label="item"
                position={index + 1}
                total={items.length}
                onPrevious={index > 0 ? () => setIndex(index - 1) : undefined}
                onNext={index < items.length - 1 ? () => setIndex(index + 1) : undefined}
                previousLabel="Previous item"
                nextLabel="Next item"
              />
            )}
          </div>
          {tab === 'records' && (
            <ItemRecords
              items={[item]}
              startIndex={index + 1}
              label="Input item"
              onInsertField={
                refSource && target
                  ? (name) => {
                      const ref = inputFieldRef(refSource.id, refSource.port, name);
                      if (!target.insertKey?.(ref.key)) target.insertText?.(ref.text);
                    }
                  : undefined
              }
              insertLabel={target ? `Insert into ${target.label}` : undefined}
            />
          )}
          {tab === 'json' && <JsonView value={item.json} />}
        </>
      )}
    </div>
  );
}

/** The Input header while a Settings field holds the caret — a click
 *  or drop in this pane now edits that field, so the pane says so where its
 *  name is. With nothing focused a click copies, and the header says nothing:
 *  the rows' own titles say "copy". */
export function InsertTargetState() {
  const target = useInsertTarget();
  if (!target) return null;
  return (
    <span
      className="flex min-w-0 items-center gap-1.5 rounded-full bg-brand-soft px-2.5 py-0.5 text-sm text-brand-ink"
      data-testid="input-insert-target"
      title="Click or drag a field here to insert it there"
    >
      <MousePointerClick className="size-4 shrink-0" aria-hidden />
      <span className="min-w-0 truncate">
        Inserting into <span className="font-[650]">{target.label}</span>
      </span>
    </span>
  );
}

/** The Fields tab: the insert picker's list, laid flat in the pane. A click
 *  inserts into the Settings field that last held the caret (named here, so
 *  nothing lands somewhere unseen); with none yet, it copies. Rows drag too. */
function InputFields({
  flowId,
  catalog,
  loading,
}: {
  flowId?: string;
  catalog: Catalog;
  loading: boolean;
}) {
  const target = useInsertTarget();
  const strategy = useMemo(() => expressionInsertStrategy(), []);
  const [copied, setCopied] = useState<string | null>(null);
  useEffect(() => setCopied(null), [target]);
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2">
      {/* Where a click lands is the pane header's state ("Inserting
          into …"), so the standing hint line is gone. What stays here is the
          receipt for a click with no target: the copy. */}
      {!target && copied && (
        <p className="flex items-center gap-1.5 px-1 text-sm text-ink-2" role="status">
          <Check className="size-4 shrink-0 text-good-ink" aria-hidden />
          <span className="min-w-0 truncate">
            Copied <span className="font-mono">{copied}</span>
          </span>
        </p>
      )}
      <div
        className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-md border border-line-2 bg-surface"
        data-testid="input-fields"
      >
        <InsertPanel
          flowId={flowId ?? ''}
          catalog={catalog}
          strategy={strategy}
          loading={loading}
          targetLabel={target?.label}
          onPickField={(step, field) => Boolean(target?.insertKey?.(fieldDragKey(step.id, field.id)))}
          onInsert={(text) => {
            if (target?.insertText) {
              target.insertText(text);
              return;
            }
            void navigator.clipboard?.writeText(text);
            setCopied(text);
          }}
        />
      </div>
    </div>
  );
}

/** What the Input pane's Fields tab lists: the same catalogue every
 *  `{ } Insert data` chip in Settings opens — each step before this one,
 *  per output port, then the flow's variables. Fetched as soon as the drawer
 *  opens: the pane is on screen, so the data is wanted. */
export function useInputCatalog({
  flowId,
  runId,
  upstreamSteps,
  variables,
  onEditVariables,
  data,
  onLoadInput,
  loadingInput = false,
}: {
  flowId?: string;
  runId?: string;
  upstreamSteps: UpstreamRef[];
  variables?: readonly VariableSpec[];
  onEditVariables?: () => void;
  /** Real items by step: a group with data lists its values. */
  data: Record<string, StepData>;
  /** Offered on a group with no data yet. */
  onLoadInput?: () => void;
  loadingInput?: boolean;
}): { catalog: Catalog; loading: boolean } {
  const reads = useMemo(() => upstreamPorts(upstreamSteps), [upstreamSteps]);
  const queries = useStepContracts(
    reads.map((step) => ({ flowId, nodeId: step.id, port: step.port, runId, enabled: Boolean(flowId) })),
  );
  const contractData = queries.map((query) => query.data);
  const contracts = useMemo(() => {
    const byRead: Record<string, (typeof contractData)[number]> = {};
    reads.forEach((step, i) => {
      byRead[refKey(step.id, step.port)] = contractData[i];
    });
    return byRead;
  }, [reads, ...contractData]);
  const catalog = useMemo(() => {
    const declared = buildExpressionCatalog({ upstreamSteps: reads, contracts, variables });
    const built: Catalog = {
      ...declared,
      steps: declared.steps.map((group, index) => {
        const ref = reads[index];
        if (!ref || group.id !== refKey(ref.id, ref.port)) return group;
        const known = data[ref.id];
        const items = known?.ports[ref.port ?? 'main'];
        if (known && items && items.length > 0) {
          return {
            ...group,
            kindLabel: ORIGIN_LABEL[known.origin],
            live: true,
            fields: dataFields(items),
          };
        }
        if (loadingInput) {
          return { ...group, fields: [], emptyState: { text: `Running ${ref.name} on your test data…` } };
        }
        const sampled = contracts[refKey(ref.id, ref.port)]?.sample_source;
        if (sampled && group.fields.length > 0) {
          return { ...group, kindLabel: sampled === 'run' ? 'last run' : 'pinned' };
        }
        return {
          ...group,
          emptyState: {
            text: group.fields.length
              ? `${ref.name} hasn't run with this test data yet; these are the fields it declares.`
              : `${ref.name} hasn't run with this test data yet.`,
            action: onLoadInput ? { label: 'Run earlier steps to load their data', onSelect: onLoadInput } : undefined,
          },
        };
      }),
    };
    const varsEmpty = built.steps.some(
      (step) => step.id === VARIABLES_GROUP_ID && step.fields.length === 0,
    );
    if (!onEditVariables || !varsEmpty) return built;
    // The empty Variables group is one dashed card with its way out in
    // it — "Add a variable" — rather than a sentence here and a link at the
    // foot of the pane.
    return {
      ...built,
      steps: built.steps.map((step) =>
        step.id === VARIABLES_GROUP_ID
          ? {
              ...step,
              emptyState: {
                text: 'No variables in this flow yet.',
                action: { label: 'Add a variable', onSelect: onEditVariables },
                card: true,
              },
            }
          : step,
      ),
    };
  }, [reads, contracts, variables, onEditVariables, data, onLoadInput, loadingInput]);
  return { catalog, loading: queries.some((query) => query.isFetching && !query.isError) };
}

/** 3.4: one input port of a join — its source steps (and the port each sends
 *  on) and the items they send. */
interface JoinPort {
  from: string[];
  fromPorts: string[];
  items: PinnedItem[];
}

/** 3.4: a join's inputs by port — each source's items on the port they land
 *  on, from the open run's outputs, else the source's pin. Only for a step
 *  with more than one input port wired; one port reads as before. */
export function useJoinInputs(
  inbound: InboundSource[],
  rail: Rail | undefined,
  runId: string | undefined,
  pinnedData: PinnedData | undefined,
): Record<string, JoinPort> | undefined {
  const ports = new Set(inbound.map((source) => source.port));
  const isJoin = ports.size > 1;
  const outputs = useQueries({
    queries: (isJoin ? inbound : []).map((source) => ({
      queryKey: ['node-output', runId, source.from],
      queryFn: () => getNodeOutput(runId!, source.from),
      enabled: Boolean(runId),
      retry: false,
    })),
  });
  if (!isJoin) return undefined;
  const result: Record<string, JoinPort> = {};
  inbound.forEach((source, index) => {
    const fromPort = rail?.previous.find((step) => step.id === source.from)?.port ?? 'main';
    const recorded = outputs[index]?.data?.ports[fromPort] as PinnedItem[] | undefined;
    const items = recorded ?? pinnedData?.[source.from] ?? [];
    const entry = (result[source.port] ??= { from: [], fromPorts: [], items: [] });
    entry.from.push(source.from);
    entry.fromPorts.push(fromPort);
    entry.items.push(...items);
  });
  return result;
}
