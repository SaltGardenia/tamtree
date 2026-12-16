/**
 * What a test case that no longer fits its
 * workflow shows, and its one-click fixes applied to the case's fixture (the
 * case editor applies the same fixes to its form, `fixForm`).
 */

import type { CaseIssue, FlowFixture } from './api/evals';

type Fix = NonNullable<CaseIssue['fix']>;

export const FIX_LABEL: Record<Fix, string> = {
  forget_step: 'Remove this step from the test case',
  drop_setting: 'Drop this setting',
  use_workflow_value: 'Use the workflow’s value',
  stub_main_port: 'Move the stub to its main output',
  remove_stub: 'Remove the stub',
  remove_variable: 'Remove the variable',
};

/** The badge for a case with issues. */
export const issuesBadge = (issues: CaseIssue[]) =>
  issues.length === 1 ? 'Doesn’t fit the workflow' : `Doesn’t fit the workflow (${issues.length})`;

function without<T>(record: Record<string, T> | undefined, key: string): Record<string, T> {
  return Object.fromEntries(Object.entries(record ?? {}).filter(([name]) => name !== key));
}

/** The fixture with one issue's fix applied (unchanged for an issue without one). */
export function fixFixture(fixture: FlowFixture, issue: CaseIssue): FlowFixture {
  const step = issue.step ?? '';
  switch (issue.fix) {
    case 'forget_step':
      return {
        ...fixture,
        mocks: without(fixture.mocks, step),
        overrides: without(fixture.overrides, step),
        live: (fixture.live ?? []).filter((id) => id !== step),
        ...(fixture.trigger?.node === step
          ? { trigger: { items: fixture.trigger.items } }
          : {}),
      };
    case 'drop_setting':
    case 'use_workflow_value': {
      const kept = without(fixture.overrides?.[step], issue.setting ?? '');
      const overrides = without(fixture.overrides, step);
      return {
        ...fixture,
        overrides: Object.keys(kept).length > 0 ? { ...overrides, [step]: kept } : overrides,
      };
    }
    case 'stub_main_port': {
      const mock = fixture.mocks?.[step];
      return mock ? { ...fixture, mocks: { ...fixture.mocks, [step]: { ...mock, port: 'main' } } } : fixture;
    }
    case 'remove_stub':
      return { ...fixture, mocks: without(fixture.mocks, step) };
    case 'remove_variable':
      return { ...fixture, variables: without(fixture.variables, issue.variable ?? '') };
    default:
      return fixture;
  }
}

/** Every issue's fix, in order. */
export const fixAll = (fixture: FlowFixture, issues: CaseIssue[]) =>
  issues.reduce(fixFixture, fixture);
