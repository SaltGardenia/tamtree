import { describe, expect, it } from 'vitest';

import type { ContractField, StepContract } from '../../lib/api/flows';
import { refKey, segmentFor, stepSource } from '../params/pill-types';
import type { VariableSpec } from '../types';
import { upstreamPorts, type UpstreamRef } from '../params/upstream-ref';
import {
  buildExpressionCatalog,
  PAYLOAD_GROUP_ID,
  VARIABLES_GROUP_ID,
} from './expression-adapter';
import { commitField, expressionInsertStrategy } from './insert-strategy';

function contractField(partial: Partial<ContractField> & { path: string }): ContractField {
  const name = partial.path.split('.').pop()!;
  return {
    name,
    expression: partial.path
      .split('.')
      .map((part) => `[${JSON.stringify(part)}]`)
      .join(''),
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

const MAIN_ONLY = [{ name: 'main', type: 'main' as const, required: false }];

const HTTP_MANIFEST: UpstreamRef['manifest'] = {
  category: 'Connectors',
  kind: 'action',
  display_name: 'HTTP',
  outputs: MAIN_ONLY,
};

const STEPS: UpstreamRef[] = [
  { id: 'fetch_user', name: 'fetch_user', manifest: HTTP_MANIFEST },
  { id: 'trigger_1', name: 'trigger_1', isTrigger: true },
];

const CONTRACTS = {
  fetch_user: contract({
    node_id: 'fetch_user',
    sample_source: 'run',
    fields: [
      contractField({ path: 'email', sample: '"ada@acme.io"' }),
      contractField({
        path: 'metadata',
        type: 'object',
        children: [contractField({ path: 'metadata.login_count', type: 'integer', sample: '37' })],
      }),
    ],
  }),
};

const IF_STEP: UpstreamRef = {
  id: 'if_1',
  name: 'if_1',
  manifest: {
    category: 'Flow',
    kind: 'action',
    display_name: 'If',
    outputs: [
      { name: 'true', type: 'main', required: false },
      { name: 'false', type: 'main', required: false },
    ],
  },
};

describe('buildExpressionCatalog — a step with several outputs', () => {
  // `upstreamPorts` has already split the step in two by the time the
  // catalogue sees it; these are the two rows it produces.
  const branches = upstreamPorts([IF_STEP]);

  it('makes one group per branch, each with an id of its own', () => {
    const catalog = buildExpressionCatalog({ upstreamSteps: branches, contracts: {} });
    expect(catalog.steps.map((step) => step.id)).toEqual(['if_1"true', 'if_1"false']);
  });

  it('names a branch the way BranchesCard does, so one word means one thing', () => {
    const catalog = buildExpressionCatalog({ upstreamSteps: branches, contracts: {} });
    expect(catalog.steps.map((step) => step.name)).toEqual(['if_1 · true', 'if_1 · false']);
  });

  it('spells a pick from each branch as that branch, not as main', () => {
    const catalog = buildExpressionCatalog({ upstreamSteps: branches, contracts: {} });
    expect(segmentFor(catalog.steps[0].source!, '["email"]').raw).toBe(
      '{{ $node("if_1", "true").json["email"] }}',
    );
    expect(segmentFor(catalog.steps[1].source!, '["email"]').raw).toBe(
      '{{ $node("if_1", "false").json["email"] }}',
    );
  });

  it('reads each branch its own contract', () => {
    const catalog = buildExpressionCatalog({
      upstreamSteps: branches,
      contracts: {
        [refKey('if_1', 'true')]: contract({
          node_id: 'if_1',
          sample_source: 'run',
          fields: [contractField({ path: 'paid' })],
        }),
      },
    });
    expect(catalog.steps[0].fields.map((f) => f.label)).toEqual(['paid']);
    expect(catalog.steps[0].live).toBe(true);
    // Warn, don't hide: the branch whose contract has not arrived is still a
    // group, it just has no rows yet.
    expect(catalog.steps[1].fields).toEqual([]);
    expect(catalog.steps[1].live).toBe(false);
  });

  it('takes the colour and kind pill from the step, since both branches are one step', () => {
    const catalog = buildExpressionCatalog({ upstreamSteps: branches, contracts: {} });
    expect(catalog.steps.map((step) => step.kindLabel)).toEqual(['If', 'If']);
  });

  it('leaves a single-main step keyed on its bare node id', () => {
    const catalog = buildExpressionCatalog({
      upstreamSteps: upstreamPorts(STEPS),
      contracts: CONTRACTS,
    });
    expect(catalog.steps.map((step) => step.id)).toEqual(['fetch_user', 'trigger_1']);
    expect(catalog.steps[0].fields.map((f) => f.label)).toEqual([
      'email',
      'metadata',
      'metadata.login_count',
    ]);
  });
});

describe('buildExpressionCatalog', () => {
  it('makes one group per upstream step, nearest first', () => {
    const catalog = buildExpressionCatalog({ upstreamSteps: STEPS, contracts: CONTRACTS });
    expect(catalog.steps.map((step) => step.id)).toEqual(['fetch_user', 'trigger_1']);
  });

  it('marks every group direct — an expression reaches any upstream step', () => {
    const catalog = buildExpressionCatalog({ upstreamSteps: STEPS, contracts: CONTRACTS });
    expect(catalog.steps.every((step) => step.direct)).toBe(true);
  });

  it('keeps a step whose contract has not arrived, rather than hiding it', () => {
    const catalog = buildExpressionCatalog({ upstreamSteps: STEPS, contracts: {} });
    expect(catalog.steps.map((step) => step.name)).toContain('trigger_1');
    expect(catalog.steps[1].fields).toEqual([]);
  });

  it('flattens nested contract fields depth-first, carrying the subscript path', () => {
    const catalog = buildExpressionCatalog({ upstreamSteps: STEPS, contracts: CONTRACTS });
    const fields = catalog.steps[0].fields;
    expect(fields.map((field) => [field.label, field.depth])).toEqual([
      ['email', 0],
      ['metadata', 0],
      ['metadata.login_count', 1],
    ]);
    expect(fields[2].path).toBe('["metadata"]["login_count"]');
  });

  it('survives a contract response that is not shaped like one', () => {
    const broken = { fetch_user: { node_id: 'fetch_user' } as unknown as StepContract };
    expect(() =>
      buildExpressionCatalog({ upstreamSteps: STEPS, contracts: broken }),
    ).not.toThrow();
  });

  it('says a step is live only when its fields came off real data', () => {
    const catalog = buildExpressionCatalog({ upstreamSteps: STEPS, contracts: CONTRACTS });
    expect(catalog.steps[0].live).toBe(true);
    expect(catalog.steps[1].live).toBe(false);
  });

  describe('the two non-step sources', () => {
    const variables: VariableSpec[] = [
      { name: 'API_KEY', type: 'string', default: 'sk-1' },
      { name: 'RETRIES', type: 'number' },
    ];

    it('offers no variables group when the caller has no draft to read', () => {
      const catalog = buildExpressionCatalog({ upstreamSteps: STEPS, contracts: CONTRACTS });
      expect(catalog.steps.find((step) => step.id === VARIABLES_GROUP_ID)).toBeUndefined();
    });

    it('offers an empty variables group when the flow declares none', () => {
      const catalog = buildExpressionCatalog({
        upstreamSteps: STEPS,
        contracts: CONTRACTS,
        variables: [],
      });
      const group = catalog.steps.find((step) => step.id === VARIABLES_GROUP_ID);
      expect(group).toBeDefined();
      expect(group!.fields).toEqual([]);
    });

    it('gives a variable its own name as its path — a variable is whole', () => {
      const catalog = buildExpressionCatalog({
        upstreamSteps: [],
        contracts: {},
        variables,
      });
      const group = catalog.steps[0];
      expect(group.source).toEqual({ kind: 'vars' });
      expect(group.fields.map((field) => field.path)).toEqual(['API_KEY', 'RETRIES']);
      expect(group.fields[0].sample).toBe('sk-1');
      expect(group.fields[1].sample).toBeNull();
    });

    it('offers the trigger payload as its own group', () => {
      const catalog = buildExpressionCatalog({
        upstreamSteps: [],
        contracts: {},
        payload: contract({
          node_id: 'trigger_1',
          fields: [contractField({ path: 'body.email' })],
        }),
      });
      expect(catalog.steps[0].id).toBe(PAYLOAD_GROUP_ID);
      expect(catalog.steps[0].source).toEqual({ kind: 'trigger-payload' });
    });

    it('orders steps, then payload, then variables', () => {
      const catalog = buildExpressionCatalog({
        upstreamSteps: STEPS,
        contracts: CONTRACTS,
        variables,
        payload: contract({ node_id: 'trigger_1' }),
      });
      expect(catalog.steps.map((step) => step.id)).toEqual([
        'fetch_user',
        'trigger_1',
        PAYLOAD_GROUP_ID,
        VARIABLES_GROUP_ID,
      ]);
    });
  });
});

describe('expressionInsertStrategy', () => {
  const strategy = expressionInsertStrategy();

  /** The rule `codeInsertStrategy` follows against `code-accessors.ts`, applied
   *  to the other speller: every string this can produce must be one
   *  `segmentFor` itself produced. A second place that writes `{{ $node(…) }}`
   *  is the exact bug `segmentFor`'s own header says it exists to prevent. */
  it('never spells a reference itself — every output is segmentFor’s', () => {
    const catalog = buildExpressionCatalog({
      upstreamSteps: STEPS,
      contracts: CONTRACTS,
      variables: [{ name: 'API_KEY', type: 'string' }],
      payload: contract({ node_id: 'trigger_1', fields: [contractField({ path: 'body.email' })] }),
    });
    for (const step of catalog.steps) {
      for (const field of step.fields) {
        expect(strategy.spell(field, step)).toBe(
          segmentFor(step.source ?? stepSource(step.id), field.path).raw,
        );
      }
    }
  });

  it('spells a step field as a $node reference', () => {
    const catalog = buildExpressionCatalog({ upstreamSteps: STEPS, contracts: CONTRACTS });
    const step = catalog.steps[0];
    expect(strategy.spell(step.fields[0], step)).toBe('{{ $node("fetch_user").json["email"] }}');
  });

  it('spells a variable as $vars and the payload as $json', () => {
    const catalog = buildExpressionCatalog({
      upstreamSteps: [],
      contracts: {},
      variables: [{ name: 'API_KEY', type: 'string' }],
      payload: contract({ node_id: 'trigger_1', fields: [contractField({ path: 'email' })] }),
    });
    const [payload, vars] = catalog.steps;
    // Bracket form, not `$vars.API_KEY` — `segmentFor` decides that, and this
    // asserts what it actually writes rather than what reads nicer here.
    expect(strategy.spell(vars.fields[0], vars)).toBe("{{ $vars['API_KEY'] }}");
    expect(strategy.spell(payload.fields[0], payload)).toBe('{{ $json["email"] }}');
  });

  /** No `spellIndirect`: the flow engine resolves an expression and can see
   *  every step that ran, so there is nothing for an Input Data row to bridge
   *  and no pick carries a side effect. */
  it('commits every pick directly, with no side effect', () => {
    const catalog = buildExpressionCatalog({ upstreamSteps: STEPS, contracts: CONTRACTS });
    const step = catalog.steps[0];
    const result = commitField(step, step.fields[0], strategy);
    expect(result).toEqual({ text: '{{ $node("fetch_user").json["email"] }}' });
  });
});
