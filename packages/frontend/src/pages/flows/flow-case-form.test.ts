import { describe, expect, it } from 'vitest';

import type { NodeInstance, NodeManifest } from '../../editor/types';
import type { FlowCase } from '../../lib/api/evals';
import {
  caseFromForm,
  crewCaseFromForm,
  effectiveParams,
  emptyForm,
  evalsCoverage,
  fixForm,
  formFromCase,
  issueResolved,
  keepStepNow,
  parseValue,
} from './flow-case-form';

const CASE: FlowCase = {
  id: 'c1',
  suite_id: 's1',
  name: 'Big invoice',
  input: {},
  weight: 1,
  source: 'manual',
  source_run_id: null,
  last: null,
  assertions: [
    { type: 'equals', path: 'subject', value: 'Final notice' },
    { type: 'contains', step: 'draft', value: 'overdue' },
    { type: 'judge', rubric: 'polite', threshold: 3 },
  ],
  fixture: {
    v: 1,
    scope: { kind: 'flow' },
    trigger: { node: 'start', items: [{ json: { amount: 5000 } }] },
    mocks: { draft: { port: 'main', items: [{ json: { text: 'Hi' } }] } },
    variables: { tier: 'gold' },
    overrides: { draft: { model: 'anthropic/claude-haiku', temperature: 0 } },
    live: ['send'],
  },
};

describe('flow case form', () => {
  it('reads values as JSON when they parse, else as text', () => {
    expect(parseValue('42')).toBe(42);
    expect(parseValue('true')).toBe(true);
    expect(parseValue('{"a": 1}')).toEqual({ a: 1 });
    expect(parseValue('Final notice')).toBe('Final notice');
  });

  it('round-trips a case through the form unchanged', () => {
    const result = caseFromForm(formFromCase(CASE), CASE.fixture);
    expect(result).toEqual({
      ok: true,
      name: 'Big invoice',
      fixture: { ...CASE.fixture, trigger: { node: 'start', items: [{ json: { amount: 5000 } }] } },
      assertions: CASE.assertions,
    });
  });

  it('shows the editable checks as rows and keeps the others', () => {
    const form = formFromCase(CASE);
    expect(form.checks).toEqual([
      { target: '', type: 'equals', path: 'subject', value: 'Final notice' },
      { target: 'draft', type: 'contains', path: '', value: 'overdue' },
    ]);
    expect(form.otherChecks).toEqual([{ type: 'judge', rubric: 'polite', threshold: 3 }]);
    expect(form.overrides).toContainEqual({ step: 'draft', param: 'temperature', value: '0' });
  });

  it('builds a whole-flow case from a new form and drops empty rows', () => {
    const form = {
      ...emptyForm(),
      name: '  Small invoice ',
      payload: '[{"amount": 5}, {"amount": 6}]',
      overrides: [{ step: 'draft', param: 'model', value: 'x' }, { step: '', param: '', value: '' }],
      checks: [
        { target: '', type: 'equals' as const, path: 'total', value: '11' },
        { target: '', type: 'equals' as const, path: '', value: '' },
      ],
    };
    const result = caseFromForm(form);
    expect(result).toEqual({
      ok: true,
      name: 'Small invoice',
      fixture: {
        v: 1,
        scope: { kind: 'flow' },
        trigger: { items: [{ json: { amount: 5 } }, { json: { amount: 6 } }] },
        mocks: {},
        variables: {},
        overrides: { draft: { model: 'x' } },
        live: [],
      },
      assertions: [{ type: 'equals', path: 'total', value: 11 }],
    });
  });

  it('says what is wrong instead of saving', () => {
    expect(caseFromForm({ ...emptyForm(), payload: '{oops' })).toEqual({
      ok: false,
      error: 'The input is not valid JSON.',
    });
    expect(
      caseFromForm({ ...emptyForm(), overrides: [{ step: 'draft', param: '', value: '1' }] }),
    ).toEqual({ ok: false, error: 'Each setting override needs a step and a setting.' });
    expect(
      caseFromForm({ ...emptyForm(), stubs: [{ step: 'draft', port: 'main', items: 'nope' }] }),
    ).toEqual({ ok: false, error: 'The stub for draft is not valid JSON.' });
  });

  it('keeps a stubbed step out of the live list', () => {
    const form = { ...formFromCase(CASE), stubs: [{ step: 'send', port: 'main', items: '{}' }] };
    const result = caseFromForm(form, CASE.fixture);
    expect(result.ok && result.fixture.live).toEqual([]);
  });
});

describe('test case configuration', () => {
  const BASED = {
    ...CASE,
    fixture: { ...CASE.fixture!, basis: { flow_version: 3, definition_hash: 'h', steps: { draft: 'tamtree.ai' } } },
  };

  it('keeps the basis on save, re-stamped with the draft’s step kinds', () => {
    const form = { ...formFromCase(BASED), overrides: keepStepNow([], 'post', { method: 'PUT' }) };
    const result = caseFromForm(form, BASED.fixture, { post: 'tamtree.http_request', draft: 'tamtree.ai' });
    expect(result.ok && result.fixture.basis).toEqual({
      flow_version: 3,
      definition_hash: 'h',
      steps: { draft: 'tamtree.ai', post: 'tamtree.http_request' },
    });
  });

  it('reads a step’s settings over its defaults, and keeps them whole', () => {
    expect(effectiveParams({ url: 'a' }, [{ name: 'method', default: 'GET' }, { name: 'body', default: null }])).toEqual({
      method: 'GET',
      url: 'a',
    });
    const rows = keepStepNow([{ step: 'post', param: 'old', value: '1' }], 'post', { method: 'GET', n: 2 });
    expect(rows).toEqual([
      { step: 'post', param: 'method', value: 'GET' },
      { step: 'post', param: 'n', value: '2' },
    ]);
  });

  it('applies a fix to the form and sees it resolved', () => {
    const form = formFromCase(CASE);
    const forget = { kind: 'step_removed' as const, step: 'draft', message: '', fix: 'forget_step' as const };
    expect(issueResolved(form, forget)).toBe(false);
    const fixed = fixForm(form, forget);
    expect(fixed.stubs).toEqual([]);
    expect(fixed.overrides).toEqual([]);
    expect(issueResolved(fixed, forget)).toBe(true);

    const setting = { kind: 'setting_unknown' as const, step: 'draft', setting: 'temperature', message: '', fix: 'drop_setting' as const };
    expect(fixForm(form, setting).overrides).toEqual([{ step: 'draft', param: 'model', value: 'anthropic/claude-haiku' }]);

    const live = { kind: 'step_removed' as const, step: 'send', message: '', fix: 'forget_step' as const };
    const noLive = fixForm(form, live);
    expect(caseFromForm(noLive, CASE.fixture).ok && (caseFromForm(noLive, CASE.fixture) as { fixture: { live: string[] } }).fixture.live).toEqual([]);

    const variable = { kind: 'variable_undeclared' as const, variable: 'tier', message: '', fix: 'remove_variable' as const };
    expect(issueResolved(fixForm(form, variable), variable)).toBe(true);
  });
});

/* Pins saved from a run on the case page. */
describe('recorded pins on the case page', () => {
  const RECORDED = { params: { code: '1 + 19' }, at_run: 'r1', definition_hash: 'h' };
  const PINNED: FlowCase = {
    ...CASE,
    fixture: {
      ...CASE.fixture!,
      live: ['send'],
      mocks: {
        code: { port: 'main', items: [{ json: { sum: 20 } }], recorded: RECORDED, in_evals: true },
        send: { port: 'main', items: [{ json: { id: 'm1' } }], recorded: RECORDED, replay: false },
      },
    },
  };

  it('keeps a pin’s record, its unpinning and Keep in Evals when saved here', () => {
    const result = caseFromForm(formFromCase(PINNED), PINNED.fixture);
    expect(result.ok).toBe(true);
    if (!result.ok) return;
    expect(result.fixture.mocks).toEqual(PINNED.fixture!.mocks);
    // An unpinned step may run live; it doesn't replay.
    expect(result.fixture.live).toEqual(['send']);
  });

  it('counts the steps an Evals run really runs', () => {
    const manifests = new Map<string, NodeManifest>([
      ['t.trigger', { name: 't.trigger', kind: 'trigger', params: [] } as unknown as NodeManifest],
      ['t.code', { name: 't.code', kind: 'action', params: [] } as unknown as NodeManifest],
      [
        't.send',
        { name: 't.send', kind: 'action', params: [], side_effecting: true } as unknown as NodeManifest,
      ],
    ]);
    const nodes = [
      { id: 'start', type: 't.trigger', params: {} },
      { id: 'code', type: 't.code', params: {} },
      { id: 'send', type: 't.send', params: {} },
    ] as unknown as NodeInstance[];
    const stub = (step: string, extra = {}) => ({ step, port: 'main', items: '{}', recorded: RECORDED, ...extra });
    // Recorded pins: `send` sends, so it replays; `code` runs.
    expect(evalsCoverage([stub('code'), stub('send')], nodes, manifests)).toEqual({ tested: 1, total: 2 });
    expect(evalsCoverage([stub('code', { inEvals: true }), stub('send')], nodes, manifests)).toEqual({
      tested: 0,
      total: 2,
    });
    // A hand-written stub always replays; an unpinned one never does.
    expect(evalsCoverage([{ step: 'code', port: 'main', items: '{}' }], nodes, manifests).tested).toBe(1);
    expect(evalsCoverage([stub('send', { replay: false })], nodes, manifests).tested).toBe(2);
  });
});

describe('a crew’s case is a turn', () => {
  const TURN = {
    message: 'Who wrote it?',
    history: [
      { role: 'user', content: 'Which novel has a white whale?' },
      { role: 'assistant', content: 'Moby-Dick.' },
    ],
  };
  const CREW_CASE: FlowCase = {
    ...CASE,
    input: TURN,
    fixture: null,
    assertions: [{ type: 'contains', value: 'Melville' }, { type: 'judge', rubric: 'names the author' }],
  };

  it('opens a case with no fixture on its own input', () => {
    expect(JSON.parse(formFromCase(CREW_CASE).payload)).toEqual(TURN);
  });

  it('saves the turn as the input, with checks on the reply and no step', () => {
    const form = formFromCase(CREW_CASE);
    form.checks = [...form.checks, { target: 'lead', type: 'equals', path: '', value: 'x' }];
    const result = crewCaseFromForm(form);
    expect(result).toEqual({
      ok: true,
      name: 'Big invoice',
      input: TURN,
      assertions: [
        { type: 'contains', value: 'Melville' },
        { type: 'equals', value: 'x' },
        { type: 'judge', rubric: 'names the author' },
      ],
    });
  });

  it('needs one object with a message', () => {
    expect(crewCaseFromForm({ ...emptyForm(), payload: '[]' })).toMatchObject({ ok: false });
    expect(crewCaseFromForm({ ...emptyForm(), payload: '{"message": " "}' })).toEqual({
      ok: false,
      error: 'The turn needs a message.',
    });
  });
});
