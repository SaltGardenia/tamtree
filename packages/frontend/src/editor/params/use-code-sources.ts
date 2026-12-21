import { useCallback, useContext, useMemo } from 'react';

import type { StepContract } from '../../lib/api/flows';
import { buildCodeCatalog } from '../insertpicker/code-adapter';
import type { InsertPickerProps } from '../insertpicker/InsertPicker';
import { useCodeData } from '../steppanel/code-data';
import { directReadHint } from '../steppanel/direct-read';
import { FlowDataContext, pinsWithFlowData } from '../steppanel/flow-data';
import type { NodeInstance, PinnedData, VariableSpec } from '../types';
import { refKey } from './pill-types';
import type { UpstreamRef } from './upstream-ref';

/** What the Code step's code can see (`codeData`), the insert picker's
 *  catalogue of it, and the Input Data row an indirect pick creates.
 *  Moved out of `ParamPanel` unchanged; inert for every other node. */
export function useCodeSources({
  instance,
  upstreamSteps,
  upstreamReads,
  contracts,
  runId,
  pinnedData,
  variables,
  onChange,
}: {
  instance: NodeInstance | null;
  upstreamSteps: UpstreamRef[];
  upstreamReads: readonly { id: string; port?: string }[];
  contracts: Record<string, StepContract | undefined>;
  runId?: string;
  pinnedData?: PinnedData;
  variables?: readonly VariableSpec[];
  onChange: (name: string, value: unknown) => void;
}) {
  /* What this step's code can see, as one answer for three consumers: the
     `@` popup, the editor's data picker, and the workspace's panes. Computed
     here rather than inside each surface for the reason `useStepInput` was
     extracted in the first place — two components asking "what arrives here"
     two ways are two answers, disagreeing exactly when it matters.

     Declared before the early return so hook order stays unconditional, and
     inert for every node but the Code node: `useStepInput`'s query is the one
     the Input card already issues, and the rest is memoized arithmetic over
     props the panel is holding anyway. */
  /* In the drawer, what each upstream step handed on (a trigger's test
     data is a test case's, not a pin), so Code's catalogue knows its fields. */
  const flowData = useContext(FlowDataContext);
  const codePins = useMemo(() => pinsWithFlowData(pinnedData, flowData), [pinnedData, flowData]);
  const codeData = useCodeData({
    upstreamSteps,
    runId,
    pinnedData: codePins,
    // The nearest ancestor's contract — the same step `useStepInput` reads
    // items from, so the declared shape and the observed one describe the one
    // thing that actually arrives. Lazy: `undefined` until the picker asks.
    // Its *first* declared port, which matters only when the nearest ancestor
    // is a routing step: it has no `main` to ask for, and a branch's contract
    // is the right answer because an If routes items rather than reshaping
    // them — every branch of one carries the same fields.
    contract: contracts[refKey(upstreamReads[0]?.id ?? '', upstreamReads[0]?.port)],
    inputData: instance?.params?.input_data,
    variables,
  });
  /* Design spec: the insert picker's own catalogue — every upstream step,
     direct and indirect, built from the same `codeData`/`upstreamSteps`
     /`contracts` the panel already holds. It was first called with an empty
     manifests record, since `FlowCanvas`'s `upstreamSteps` carried only
     `id`/`name`/`isTrigger`; it was later widened to also carry `manifest`
     (`upstream-ref.ts`'s `UpstreamRef`) and this reads it straight through
     — a step whose manifest is still unfetched keeps `undefined`, and
     `toCatalogStep` (`code-adapter.ts`) already renders that with `tileFor`'s
     own fallback tile rather than dropping the step. Computed unconditionally,
     like `codeData` above, so the hook order stays stable across the early
     return below. */
  const upstreamManifests = useMemo(
    () => Object.fromEntries(upstreamSteps.map((step) => [step.id, step.manifest])),
    [upstreamSteps],
  );
  const codeCatalog = useMemo(
    () =>
      buildCodeCatalog(
        instance?.params?.language === 'javascript' ? 'javascript' : 'python',
        codeData,
        upstreamSteps,
        contracts,
        upstreamManifests,
      ),
    [instance?.params?.language, codeData, upstreamSteps, contracts, upstreamManifests],
  );
  /* The step whose items arrive here, from the catalogue that already
     answers this for the editor's reference chips — one derivation of "which
     step is direct", not two that could disagree. Bound into the row-level
     question `KeyValueEditor` asks per row. */
  const directRead = useMemo(() => {
    const directStep = codeCatalog.steps.find((step) => step.direct);
    return (value: string) => directReadHint(value, directStep);
  }, [codeCatalog]);
  /* Option 2: an indirect pick creates the Input Data row that makes the
     read real — visibly, through the ordinary param `onChange`, so it is one
     undo entry (⌘Z) and the row appears where every other Input row does,
     under the editor. */
  const handleIndirectInsert = useCallback<NonNullable<InsertPickerProps['onIndirectInsert']>>(
    ({ sideEffect }) => {
      const rows = Array.isArray(instance?.params?.input_data)
        ? (instance.params.input_data as { key?: unknown }[])
        : [];
      // `resolveInputName` (`code-input-rows.ts`) has already decided this name
      // against these same rows, so a fresh one cannot collide. The guard is
      // for the one case that resolution cannot see: two picks committing
      // inside a single render, before `data.args` has caught up. Appending a
      // name that is already present is the failure this whole change exists to
      // end, so it is refused here too rather than trusted upstream.
      if (rows.some((row) => row?.key === sideEffect.name)) return;
      onChange('input_data', [...rows, { key: sideEffect.name, value: sideEffect.expression }]);
      // The row is created — still holds — but the section stays shut.
      // Opening it would steal the caret the insert just put in the editor,
      // which is the surface the author is looking at. The closed summary
      // (count + `inputs["name"]`) is the visible consent.
    },
    [instance?.params?.input_data, onChange],
  );
  return { codePins, codeData, codeCatalog, directRead, handleIndirectInsert };
}
