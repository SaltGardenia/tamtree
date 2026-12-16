import { describe, expect, it } from 'vitest';

import type { ContractField, StepContract } from '../../lib/api/flows';
import { itemLoopSnippet, subscriptPath } from '../steppanel/code-accessors';
import type { UpstreamRef } from '../params/upstream-ref';
import type { CodeDataSources } from '../steppanel/code-data';
import type { NodeManifest } from '../types';
import { buildCodeCatalog } from './code-adapter';

function contractField(partial: Partial<ContractField> & { path: string }): ContractField {
  return {
    name: partial.path.split('.').pop()!,
    expression: subscriptPath(partial.path),
    type: 'string',
    required: false,
    sample: null,
    children: [],
    description: null,
    ...partial,
  };
}

function contract(partial: Partial<StepContract> & { node_id: string }): StepContract {
  return {
    port: 'main',
    provenance: null,
    json_schema: {},
    fields: [],
    drift: [],
    sources: [],
    sample_source: null,
    run_id: null,
    ...partial,
  };
}

const CODE_DATA_EMPTY: CodeDataSources = {
  itemFields: [],
  live: false,
  inputs: [],
  variables: [],
};

const MANIFEST: Pick<NodeManifest, 'category' | 'kind' | 'display_name'> = {
  category: 'data',
  kind: 'action',
  display_name: 'HTTP',
};

describe('buildCodeCatalog', () => {
  it('the direct step takes its fields, and live flag, from useCodeData', () => {
    const codeData: CodeDataSources = {
      itemFields: [
        { path: 'email', chain: '["email"]', type: 'string', sample: 'ada@example.com' },
      ],
      live: true,
      sourceName: 'fetch_user',
      inputs: [],
      variables: [],
    };
    const upstream: UpstreamRef[] = [{ id: 'fetch_user', name: 'fetch_user' }];
    const catalog = buildCodeCatalog('python', codeData, upstream, {}, { fetch_user: MANIFEST });

    expect(catalog.steps).toHaveLength(1);
    expect(catalog.steps[0]).toMatchObject({
      id: 'fetch_user',
      name: 'fetch_user',
      kindLabel: 'HTTP',
      manifest: { category: 'data', kind: 'action' },
      direct: true,
      live: true,
    });
    expect(catalog.steps[0]?.fields).toEqual([
      { id: 'email', label: 'email', path: '["email"]', type: 'string', sample: 'ada@example.com', depth: 0 },
    ]);
  });

  it('an earlier (indirect) step with a contract but no run: declared, not live', () => {
    const upstream: UpstreamRef[] = [
      { id: 'fetch_user', name: 'fetch_user' },
      { id: 'trigger', name: 'trigger', isTrigger: true },
    ];
    const contracts: Record<string, StepContract | undefined> = {
      trigger: contract({
        node_id: 'trigger',
        sample_source: null,
        fields: [contractField({ path: 'body.email', type: 'string', sample: null })],
      }),
    };
    const catalog = buildCodeCatalog(
      'python',
      CODE_DATA_EMPTY,
      upstream,
      contracts,
      { trigger: { ...MANIFEST, display_name: 'Webhook' } },
    );

    const trigger = catalog.steps.find((s) => s.id === 'trigger');
    expect(trigger).toMatchObject({ direct: false, live: false, kindLabel: 'Webhook' });
    expect(trigger?.fields).toEqual([
      {
        id: 'body.email',
        label: 'body.email',
        path: '["body"]["email"]',
        type: 'string',
        sample: null,
        depth: 1,
      },
    ]);
  });

  it('an indirect step whose contract came off a real run: live', () => {
    const upstream: UpstreamRef[] = [
      { id: 'fetch_user', name: 'fetch_user' },
      { id: 'trigger', name: 'trigger' },
    ];
    const contracts: Record<string, StepContract | undefined> = {
      trigger: contract({ node_id: 'trigger', sample_source: 'run', fields: [] }),
    };
    const catalog = buildCodeCatalog('python', CODE_DATA_EMPTY, upstream, contracts, {});
    expect(catalog.steps.find((s) => s.id === 'trigger')).toMatchObject({ live: true });
  });

  it('a step with nothing known — no contract, no manifest — still renders, empty', () => {
    const upstream: UpstreamRef[] = [
      { id: 'fetch_user', name: 'fetch_user' },
      { id: 'mystery', name: 'mystery' },
    ];
    const catalog = buildCodeCatalog('python', CODE_DATA_EMPTY, upstream, {}, {});
    const mystery = catalog.steps.find((s) => s.id === 'mystery');
    expect(mystery).toMatchObject({
      id: 'mystery',
      kindLabel: '',
      manifest: { category: '', kind: 'action' },
      direct: false,
      live: false,
      fields: [],
    });
  });

  it('an upstream list of just the trigger has no indirect steps at all', () => {
    const upstream: UpstreamRef[] = [{ id: 'trigger', name: 'trigger', isTrigger: true }];
    const catalog = buildCodeCatalog('python', CODE_DATA_EMPTY, upstream, {}, {});
    expect(catalog.steps).toHaveLength(1);
    expect(catalog.steps[0]?.direct).toBe(true);
  });

  it('no upstream at all produces no steps, not a throw', () => {
    const catalog = buildCodeCatalog('python', CODE_DATA_EMPTY, [], {}, {});
    expect(catalog.steps).toEqual([]);
  });

  it('carries the loop-over-items footer snippet in the step’s own language', () => {
    const catalog = buildCodeCatalog('javascript', CODE_DATA_EMPTY, [], {}, {});
    expect(catalog.snippets).toEqual([
      {
        id: 'loop-over-items',
        label: 'Loop over every item instead of just the first',
        text: itemLoopSnippet('javascript'),
      },
    ]);
  });

  it('awkward field names — space, quote, backslash, leading digit — spell correctly through a contract', () => {
    const upstream: UpstreamRef[] = [
      { id: 'fetch_user', name: 'fetch_user' },
      { id: 'trigger', name: 'trigger' },
    ];
    const awkward = ['order id', 'say "hi"', 'back\\slash', '2fa'];
    const contracts: Record<string, StepContract | undefined> = {
      trigger: contract({
        node_id: 'trigger',
        sample_source: 'run',
        fields: awkward.map((path) => contractField({ path, sample: 'x' })),
      }),
    };
    const catalog = buildCodeCatalog('python', CODE_DATA_EMPTY, upstream, contracts, {});
    const trigger = catalog.steps.find((s) => s.id === 'trigger')!;
    expect(trigger.fields.map((f) => f.path)).toEqual(awkward.map((p) => subscriptPath(p)));
  });
});
