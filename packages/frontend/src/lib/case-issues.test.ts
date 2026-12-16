import { describe, expect, it } from 'vitest';

import { fixAll, fixFixture, issuesBadge } from './case-issues';
import type { CaseIssue, FlowFixture } from './api/evals';

const FIXTURE: FlowFixture = {
  v: 1,
  scope: { kind: 'flow' },
  trigger: { node: 'gone', items: [{ json: { a: 1 } }] },
  mocks: { gone: { port: 'main', items: [] }, route: { port: 'maybe', items: [] } },
  overrides: { gone: { url: 'x' }, post: { method: 'FETCH', url: 'y' } },
  live: ['gone', 'post'],
  variables: { tier: 'gold', region: 'eu' },
};

const issue = (fields: Partial<CaseIssue>): CaseIssue => ({ kind: 'step_removed', message: '', ...fields });

describe('fixFixture', () => {
  it('forgets a step everywhere the case names it', () => {
    const fixed = fixFixture(FIXTURE, issue({ step: 'gone', fix: 'forget_step' }));
    expect(fixed.mocks).toEqual({ route: { port: 'maybe', items: [] } });
    expect(fixed.overrides).toEqual({ post: { method: 'FETCH', url: 'y' } });
    expect(fixed.live).toEqual(['post']);
    expect(fixed.trigger).toEqual({ items: [{ json: { a: 1 } }] });
  });

  it('hands one setting back to the workflow, and a step with none left with it', () => {
    const one = fixFixture(FIXTURE, issue({ kind: 'setting_invalid', step: 'post', setting: 'method', fix: 'use_workflow_value' }));
    expect(one.overrides?.post).toEqual({ url: 'y' });
    const last = fixFixture(one, issue({ kind: 'setting_unknown', step: 'post', setting: 'url', fix: 'drop_setting' }));
    expect(last.overrides).toEqual({ gone: { url: 'x' } });
  });

  it('moves or removes a stub, and removes a variable', () => {
    expect(fixFixture(FIXTURE, issue({ step: 'route', fix: 'stub_main_port' })).mocks?.route.port).toBe('main');
    expect(fixFixture(FIXTURE, issue({ step: 'route', fix: 'remove_stub' })).mocks).not.toHaveProperty('route');
    expect(fixFixture(FIXTURE, issue({ variable: 'region', fix: 'remove_variable' })).variables).toEqual({ tier: 'gold' });
  });

  it('applies every fix in order, and leaves an issue without one alone', () => {
    const fixed = fixAll(FIXTURE, [
      issue({ step: 'gone', fix: 'forget_step' }),
      issue({ variable: 'region', fix: 'remove_variable' }),
      issue({ step: 'post', fix: null }),
    ]);
    expect(Object.keys(fixed.mocks ?? {})).toEqual(['route']);
    expect(fixed.variables).toEqual({ tier: 'gold' });
    expect(fixed.overrides?.post).toEqual({ method: 'FETCH', url: 'y' });
  });

  it('counts the issues on its badge', () => {
    expect(issuesBadge([issue({})])).toBe('Doesn’t fit the workflow');
    expect(issuesBadge([issue({}), issue({})])).toBe('Doesn’t fit the workflow (2)');
  });
});
