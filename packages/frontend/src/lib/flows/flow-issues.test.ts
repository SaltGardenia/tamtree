import { describe, expect, it } from 'vitest';

import { ApiError } from '../api/api';
import { flowIssuesLead, parseFlowIssues } from './flow-issues';

const refusal = (issues: unknown, status = 422) =>
  new ApiError(status, {
    code: 'validation_error',
    message: 'flow definition is invalid',
    detail: ['node "lead": nope'],
    issues,
  });

const problem = (over: Record<string, unknown> = {}) => ({
  type: 'tamtree:error:workflow.invalid_definition',
  title: 'workflow.invalid_definition',
  detail: 'param "prmpt" is not declared by manifest "tamtree.agent"',
  category: 'workflow',
  node_id: 'lead',
  field: 'prmpt',
  ...over,
});

describe('parseFlowIssues', () => {
  it('reads the RFC 9457 issue list off a refused save', () => {
    expect(parseFlowIssues(refusal([problem()]))).toEqual([
      {
        code: 'workflow.invalid_definition',
        category: 'workflow',
        message: 'param "prmpt" is not declared by manifest "tamtree.agent"',
        nodeId: 'lead',
        field: 'prmpt',
      },
    ]);
  });

  it('reads the same shape off the 409 the reference gate answers', () => {
    // Kept that gate on 409 `conflict` rather than moving it to 422, so a
    // reader that keyed on the status would miss exactly the issues this whole
    // feature is about.
    const issues = parseFlowIssues(
      refusal(
        [
          problem({
            title: 'resource.agent_unresolvable',
            detail: "agent 'x' is not published in this workspace",
            category: 'resource',
            field: 'agent_id',
          }),
        ],
        409,
      ),
    );
    expect(issues).toHaveLength(1);
    expect(issues[0].category).toBe('resource');
    expect(issues[0].nodeId).toBe('lead');
  });

  it('derives blame from the code rather than the category field', () => {
    // Same rule as the run banner: one place decides blame, so a code this
    // build has never seen still classifies, and a server that disagreed with
    // itself cannot make the editor disagree too.
    const issues = parseFlowIssues(
      refusal([problem({ title: 'resource.something_new', category: 'workflow' })]),
    );
    expect(issues[0].category).toBe('resource');
  });

  it('skips an entry with no code or no message rather than guessing', () => {
    // A chip pointing at a node for no stated reason is worse than no chip.
    expect(parseFlowIssues(refusal([problem({ title: undefined })]))).toEqual([]);
    expect(parseFlowIssues(refusal([problem({ detail: '' })]))).toEqual([]);
    expect(parseFlowIssues(refusal(['not an object', null]))).toEqual([]);
  });

  it('returns nothing for a failure that is not a refused definition', () => {
    // An earlier server, a lost connection, a 403 — the caller falls back to
    // the plain message, which is why an empty list must never throw.
    expect(parseFlowIssues(refusal(undefined))).toEqual([]);
    expect(parseFlowIssues(new Error('network down'))).toEqual([]);
    expect(parseFlowIssues(null)).toEqual([]);
  });
});

describe('flowIssuesLead', () => {
  it('sends the author to the canvas for a structural defect', () => {
    expect(flowIssuesLead(parseFlowIssues(refusal([problem()])))).toContain('on the canvas');
  });

  it('does not send them to the canvas for a missing referent', () => {
    // The remedy for a dangling reference lives outside this editor — publish
    // the other thing. "Fix it on the canvas" would be a wrong turn.
    const issues = parseFlowIssues(
      refusal([problem({ title: 'resource.agent_unresolvable' })]),
    );
    const lead = flowIssuesLead(issues);
    expect(lead).toContain('not available');
    expect(lead).not.toContain('on the canvas');
  });

  it('counts the problems so the list has a stated length', () => {
    const issues = parseFlowIssues(refusal([problem(), problem({ node_id: 'other' })]));
    expect(flowIssuesLead(issues)).toContain('2 problems');
  });

  it('says nothing when there is nothing to say', () => {
    expect(flowIssuesLead([])).toBe('');
  });
});
