/**
 * A whole-flow test case as the case editor edits it.
 *
 * A case is an **input** (the trigger payload), a **configuration** (flow
 * variables and step setting overrides), the **expected** output (checks on
 * the final output, or on one step), and optional **stubs** (steps that don't
 * run and return a fixed output). Values are typed as text and read as JSON
 * when they parse, so `42`, `true` and `{"a": 1}` keep their types and
 * anything else is a string.
 */

import { type NodeInstance, type NodeManifest, isSideEffecting } from '../../editor/types';
import type { CaseIssue, EvalAssertion, FixtureMock, FlowCase, FlowFixture } from '../../lib/api/evals';

/** The check types the editor writes; any other type is kept as it is. */
export const EDITABLE_CHECKS = ['equals', 'contains', 'not_contains', 'regex'] as const;
export type EditableCheck = (typeof EDITABLE_CHECKS)[number];

export const CHECK_LABEL: Record<EditableCheck, string> = {
  equals: 'equals',
  contains: 'contains',
  not_contains: 'does not contain',
  regex: 'matches pattern',
};

export interface CheckRow {
  /** '' = the flow's final output; otherwise a step id. */
  target: string;
  type: EditableCheck;
  /** A dot-path into the output item's json; '' = the whole output. */
  path: string;
  value: string;
}

/** A stub row. A pin saved from a run also carries what the form doesn't
 *  edit as text: its record, whether it replays, and
 *  Keep in Evals — written back as they are, so saving here keeps them. */
export interface StubRow {
  step: string;
  port: string;
  items: string;
  recorded?: NonNullable<FixtureMock['recorded']>;
  replay?: boolean;
  inEvals?: boolean;
}

export interface CaseForm {
  name: string;
  payload: string;
  variables: Array<{ name: string; value: string }>;
  overrides: Array<{ step: string; param: string; value: string }>;
  checks: CheckRow[];
  /** Checks of a type this editor doesn't write (judge, item_count…): kept. */
  otherChecks: EvalAssertion[];
  stubs: StubRow[];
  /** Side-effecting steps allowed to really run (not shown; a fix can drop one). */
  live: string[];
}

/** Text for a value: strings as they are, everything else as JSON. */
export function valueText(value: unknown): string {
  return typeof value === 'string' ? value : JSON.stringify(value);
}

/** A typed value: JSON when it parses, else the text itself. */
export function parseValue(text: string): unknown {
  const trimmed = text.trim();
  if (trimmed === '') return '';
  try {
    return JSON.parse(trimmed) as unknown;
  } catch {
    return text;
  }
}

function pretty(value: unknown): string {
  return JSON.stringify(value, null, 2);
}

function isEditable(assertion: EvalAssertion): boolean {
  return (
    (EDITABLE_CHECKS as readonly string[]).includes(assertion.type) &&
    (assertion.source ?? 'output') === 'output' &&
    (assertion.port ?? 'main') === 'main' &&
    (assertion.items ?? 'first') === 'first'
  );
}

export function emptyForm(): CaseForm {
  return {
    name: '',
    payload: '{}',
    variables: [],
    overrides: [],
    checks: [{ target: '', type: 'equals', path: '', value: '' }],
    otherChecks: [],
    stubs: [],
    live: [],
  };
}

export function formFromCase(testCase: FlowCase): CaseForm {
  const fixture = testCase.fixture;
  const items = (fixture?.trigger?.items ?? []).map(
    (item) => (item as { json?: unknown }).json ?? item,
  );
  return {
    name: testCase.name,
    // A case with no fixture (a crew's turn) keeps its input as it is.
    payload: pretty(fixture ? (items.length === 1 ? items[0] : items) : testCase.input),
    variables: Object.entries(fixture?.variables ?? {}).map(([name, value]) => ({
      name,
      value: valueText(value),
    })),
    overrides: Object.entries(fixture?.overrides ?? {}).flatMap(([step, params]) =>
      Object.entries(params).map(([param, value]) => ({ step, param, value: valueText(value) })),
    ),
    checks: testCase.assertions.filter(isEditable).map((assertion) => ({
      target: typeof assertion.step === 'string' ? assertion.step : '',
      type: assertion.type as EditableCheck,
      path: typeof assertion.path === 'string' ? assertion.path : '',
      value: valueText(assertion.value),
    })),
    otherChecks: testCase.assertions.filter((assertion) => !isEditable(assertion)),
    stubs: Object.entries(fixture?.mocks ?? {}).map(([step, mock]) => ({
      step,
      port: mock.port,
      items: pretty(mock.items.map((item) => (item as { json?: unknown }).json ?? item)),
      ...(mock.recorded ? { recorded: mock.recorded } : {}),
      ...(mock.replay === false ? { replay: false } : {}),
      ...(mock.in_evals ? { inEvals: true } : {}),
    })),
    live: fixture?.live ?? [],
  };
}

export type FormResult =
  | { ok: true; name: string; fixture: FlowFixture; assertions: EvalAssertion[] }
  | { ok: false; error: string };

function parseJson(text: string, what: string): { ok: true; value: unknown } | { ok: false; error: string } {
  try {
    return { ok: true, value: JSON.parse(text) as unknown };
  } catch {
    return { ok: false, error: `${what} is not valid JSON.` };
  }
}

const asItems = (value: unknown) =>
  (Array.isArray(value) ? value : [value]).map((json) => ({ json }) as Record<string, unknown>);

/** The case to save, or the first thing wrong with the form. `base` keeps
 *  what the editor doesn't show (the trigger's node, the basis). `stepTypes`,
 *  the draft's step kinds, re-stamps the basis for the steps the case names,
 *  so a step kept from the draft now is checked
 *  as the kind of step it is now. */
export function caseFromForm(
  form: CaseForm,
  base?: FlowFixture | null,
  stepTypes?: Record<string, string>,
): FormResult {
  const payload = parseJson(form.payload, 'The input');
  if (!payload.ok) return payload;

  const variables: Record<string, unknown> = {};
  for (const row of form.variables) {
    if (row.name.trim()) variables[row.name.trim()] = parseValue(row.value);
  }

  const overrides: Record<string, Record<string, unknown>> = {};
  for (const row of form.overrides) {
    if (!row.step && !row.param.trim()) continue;
    if (!row.step || !row.param.trim()) {
      return { ok: false, error: 'Each setting override needs a step and a setting.' };
    }
    overrides[row.step] = { ...(overrides[row.step] ?? {}), [row.param.trim()]: parseValue(row.value) };
  }

  const mocks: FlowFixture['mocks'] = {};
  for (const stub of form.stubs) {
    if (!stub.step) continue;
    const items = parseJson(stub.items, `The stub for ${stub.step}`);
    if (!items.ok) return items;
    mocks[stub.step] = {
      port: stub.port || 'main',
      items: asItems(items.value),
      ...(stub.recorded ? { recorded: stub.recorded } : {}),
      ...(stub.replay === false ? { replay: false } : {}),
      ...(stub.inEvals ? { in_evals: true } : {}),
    };
  }

  const checks: EvalAssertion[] = [];
  for (const row of form.checks) {
    if (row.value.trim() === '' && row.path.trim() === '') continue;
    const value = row.type === 'equals' ? parseValue(row.value) : row.value;
    checks.push({
      type: row.type,
      value: value as string,
      ...(row.path.trim() ? { path: row.path.trim() } : {}),
      ...(row.target ? { step: row.target } : {}),
    });
  }

  return {
    ok: true,
    name: form.name.trim() || 'New test case',
    fixture: {
      v: 1,
      scope: { kind: 'flow' },
      trigger: { ...(base?.trigger?.node ? { node: base.trigger.node } : {}), items: asItems(payload.value) },
      mocks,
      variables,
      overrides,
      // A step may be live only while it doesn't replay (an unpinned one may).
      live: form.live.filter((step) => !(step in mocks) || mocks[step].replay === false),
      ...(base?.basis ? { basis: restamp(base.basis, [...Object.keys(mocks), ...Object.keys(overrides)], stepTypes) } : {}),
    },
    assertions: [...checks, ...form.otherChecks],
  };
}

/** conversation-debugging: a crew's case is a turn — the input as it is
 *  (`{message, history}`) and checks on the reply; no fixture, since a crew
 *  has no steps to scope, stub or configure. */
export function crewCaseFromForm(
  form: CaseForm,
): { ok: true; name: string; input: Record<string, unknown>; assertions: EvalAssertion[] } | { ok: false; error: string } {
  const payload = parseJson(form.payload, 'The turn');
  if (!payload.ok) return payload;
  const input = payload.value;
  if (typeof input !== 'object' || input === null || Array.isArray(input)) {
    return { ok: false, error: 'The turn is one object: { "message": …, "history": […] }.' };
  }
  const message = (input as { message?: unknown }).message;
  if (typeof message !== 'string' || message.trim() === '') {
    return { ok: false, error: 'The turn needs a message.' };
  }
  const checks: EvalAssertion[] = [];
  for (const row of form.checks) {
    if (row.value.trim() === '' && row.path.trim() === '') continue;
    const value = row.type === 'equals' ? parseValue(row.value) : row.value;
    checks.push({ type: row.type, value: value as string, ...(row.path.trim() ? { path: row.path.trim() } : {}) });
  }
  return {
    ok: true,
    name: form.name.trim() || 'New test case',
    input: input as Record<string, unknown>,
    assertions: [...checks, ...form.otherChecks],
  };
}

/** A new crew case's starting turn. */
export const CREW_TURN_TEMPLATE = pretty({ message: '', history: [] });

function restamp(
  basis: NonNullable<FlowFixture['basis']>,
  named: string[],
  stepTypes?: Record<string, string>,
): NonNullable<FlowFixture['basis']> {
  if (!stepTypes) return basis;
  const steps: Record<string, string> = {};
  for (const step of named) {
    const type = stepTypes[step] ?? basis.steps?.[step];
    if (type) steps[step] = type;
  }
  return { ...basis, steps };
}

/**
 * The form with one issue's fix applied — the
 * case editor's twin of `fixFixture`, so a fix shows at once and is saved
 * with the rest of the form.
 */
export function fixForm(form: CaseForm, issue: CaseIssue): CaseForm {
  const step = issue.step ?? '';
  switch (issue.fix) {
    case 'forget_step':
      return {
        ...form,
        stubs: form.stubs.filter((row) => row.step !== step),
        overrides: form.overrides.filter((row) => row.step !== step),
        live: form.live.filter((id) => id !== step),
      };
    case 'drop_setting':
    case 'use_workflow_value':
      return {
        ...form,
        overrides: form.overrides.filter((row) => !(row.step === step && row.param === issue.setting)),
      };
    case 'stub_main_port':
      return { ...form, stubs: form.stubs.map((row) => (row.step === step ? { ...row, port: 'main' } : row)) };
    case 'remove_stub':
      return { ...form, stubs: form.stubs.filter((row) => row.step !== step) };
    case 'remove_variable':
      return { ...form, variables: form.variables.filter((row) => row.name !== issue.variable) };
    default:
      return form;
  }
}

/** Whether the form no longer has what the issue is about (fixed, by its fix
 *  or by hand). A changed setting value is judged again only on save. */
export function issueResolved(form: CaseForm, issue: CaseIssue): boolean {
  const step = issue.step ?? '';
  switch (issue.kind) {
    case 'step_removed':
    case 'step_type_changed':
      return (
        !form.stubs.some((row) => row.step === step) &&
        !form.overrides.some((row) => row.step === step) &&
        !form.live.includes(step)
      );
    case 'setting_unknown':
    case 'setting_invalid':
      return !form.overrides.some((row) => row.step === step && row.param === issue.setting);
    case 'stub_port_unknown': {
      const stub = form.stubs.find((row) => row.step === step);
      return !stub || (issue.fix === 'stub_main_port' && stub.port === 'main');
    }
    case 'variable_undeclared':
      return !form.variables.some((row) => row.name === issue.variable);
    default:
      return false;
  }
}

/** A step's settings as they run: its stored params over its manifest's
 *  non-null defaults (the server's `_effective_params`). */
export function effectiveParams(
  params: Record<string, unknown>,
  declared?: Array<{ name: string; default?: unknown }>,
): Record<string, unknown> {
  const defaults = Object.fromEntries(
    (declared ?? []).filter((p) => p.default !== undefined && p.default !== null).map((p) => [p.name, p.default]),
  );
  return { ...defaults, ...params };
}

/** Rows keeping a step's every setting as the
 *  workflow has it now, replacing what the case kept for it before. */
export function keepStepNow(
  overrides: CaseForm['overrides'],
  step: string,
  params: Record<string, unknown>,
): CaseForm['overrides'] {
  return [
    ...overrides.filter((row) => row.step !== step),
    ...Object.entries(params).map(([param, value]) => ({ step, param, value: valueText(value) })),
  ];
}

/** Whether an Evals run replays a stub. A pin saved from a run
 *  (it has a record) replays there only on a step that sends something, or
 *  when kept in Evals; a stub with no record always does. Mirrors the
 *  server's `replayed_in_evals`. */
export function replaysInEvals(
  stub: StubRow,
  node: NodeInstance | undefined,
  manifest: NodeManifest | undefined,
): boolean {
  if (!stub.step || stub.replay === false) return false;
  if (!stub.recorded || stub.inEvals || !node || !manifest) return true;
  return isSideEffecting(manifest, node.params ?? {});
}

/** How many of the draft's steps an Evals run of the case really runs: every
 *  step but the trigger and the stubs it replays ("tests 4 of 6 steps"). */
export function evalsCoverage(
  stubs: StubRow[],
  nodes: NodeInstance[],
  manifests: ReadonlyMap<string, NodeManifest>,
): { tested: number; total: number } {
  const steps = nodes.filter((node) => manifests.get(node.type)?.kind !== 'trigger');
  const replayed = new Set(
    stubs
      .filter((stub) => {
        const node = steps.find((candidate) => candidate.id === stub.step);
        return node !== undefined && replaysInEvals(stub, node, manifests.get(node.type));
      })
      .map((stub) => stub.step),
  );
  return { tested: steps.length - replayed.size, total: steps.length };
}
