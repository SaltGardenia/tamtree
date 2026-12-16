import { describe, expect, it } from 'vitest';

import { parseSegments } from './expression-pills';
import { fieldLookup, mismatchHint, refKey, segmentFor, stepSource } from './pill-types';
import type { ContractField, StepContract } from '../../lib/api/flows';

function field(
  name: string,
  type: string,
  children: ContractField[] = [],
  expression = `["${name}"]`,
): ContractField {
  return { name, path: name, expression, type, required: false, sample: null, children };
}

function contract(fields: ContractField[]): StepContract {
  return {
    node_id: 'n1',
    port: 'main',
    provenance: 'declared',
    json_schema: {},
    fields,
    drift: [],
    sources: ['declared'],
    sample_source: 'run',
    run_id: null,
  };
}

const CONTRACTS: Record<string, StepContract | undefined> = {
  n1: contract([
    field('total', 'number'),
    field('email', 'string'),
    field('tag', 'any'),
    field('flexible', 'integer | string'),
    field('customer', 'object', [
      { ...field('name', 'string'), path: 'customer.name', expression: '["customer"]["name"]' },
    ]),
  ]),
};

const NAMES = { n1: 'Webhook' };

function hint(
  value: string,
  paramType?: string,
  contracts: Record<string, StepContract | undefined> = CONTRACTS,
) {
  return mismatchHint(parseSegments(value), fieldLookup(contracts), paramType, NAMES);
}

describe('fieldLookup', () => {
  it('finds nested paths by their expression', () => {
    const lookup = fieldLookup(CONTRACTS);
    expect(lookup(stepSource('n1'), '["customer"]["name"]')).toEqual({
      known: true,
      type: 'string',
      path: 'customer.name',
    });
  });

  it('says nothing at all about a step with no contract', () => {
    // Distinct from "the field is not there": before a contract arrives, an
    // editor that flagged every pill as wrong would be lying with confidence.
    expect(fieldLookup({})(stepSource('n1'), '["total"]')).toBeUndefined();
    expect(fieldLookup({ n1: undefined })(stepSource('n1'), '["total"]')).toBeUndefined();
  });

  it('reports a field the contract does not mention', () => {
    expect(fieldLookup(CONTRACTS)(stepSource('n1'), '["nope"]')).toEqual({ known: false, path: '["nope"]' });
  });

  /* The lookup is source-shaped, and contracts describe step outputs and
     only those (`step_contract.py` stays about steps). A source the
     caller has told it nothing about gets the same answer as an unloaded
     contract: nothing, rather than a guess dressed as a fact. */
  it.each([{ kind: 'vars' }, { kind: 'trigger-payload' }] as const)(
    'says nothing about a $kind source it was given no data for',
    (source) => {
      expect(fieldLookup(CONTRACTS)(source, "['retries']")).toBeUndefined();
    },
  );

  /* Variables come from the draft, not from a contract. */
  it('types a declared variable, and flags one the flow does not declare', () => {
    const lookup = fieldLookup(CONTRACTS, {
      variables: [{ name: 'retries', type: 'number' }],
    });
    expect(lookup({ kind: 'vars' }, 'retries')).toEqual({
      known: true,
      type: 'number',
      path: 'retries',
    });
    expect(lookup({ kind: 'vars' }, 'typo')).toEqual({ known: false, path: 'typo' });
  });

  it('says nothing about variables while none have been threaded in', () => {
    // Distinct from "the flow declares none": a pill must not turn red because
    // the draft has not reached this layer yet.
    expect(fieldLookup(CONTRACTS)({ kind: 'vars' }, 'retries')).toBeUndefined();
  });

  /* The trigger's payload has a contract like any other source; it just
     is not reached by a node id, because a trigger has no upstream. */
  it('does not call a field missing on a contract inferred from settings alone', () => {
    // A Set step's declared contract lists what it sets, not what it passes on.
    const inferred = { ...contract([field('score', 'integer')]), sample_source: null };
    expect(fieldLookup({ n1: inferred })(stepSource('n1'), '["full_name"]')).toBeUndefined();
  });

  it('resolves the trigger payload against its own contract', () => {
    const lookup = fieldLookup({}, { payload: CONTRACTS.n1 });
    expect(lookup({ kind: 'trigger-payload' }, '["customer"]["name"]')).toEqual({
      known: true,
      type: 'string',
      path: 'customer.name',
    });
    expect(lookup({ kind: 'trigger-payload' }, '["nope"]')).toEqual({
      known: false,
      path: '["nope"]',
    });
  });
});

describe('mismatchHint', () => {
  it('warns when the step does not produce the field', () => {
    expect(hint('{{ $node("n1").json["nope"] }}')).toMatch(/Webhook doesn’t produce nope/);
  });

  it('warns when a string feeds a number', () => {
    expect(hint('{{ $node("n1").json["email"] }}', 'number')).toBe(
      'email is string, and this field takes a number.',
    );
  });

  it('says nothing when the types line up', () => {
    expect(hint('{{ $node("n1").json["total"] }}', 'number')).toBeNull();
    expect(hint('{{ $node("n1").json["email"] }}', 'string')).toBeNull();
  });

  it('lets an unknown type through', () => {
    // `any` is what a null in the last run produces; refusing it would punish
    // the author for a payload that happened to be empty.
    expect(hint('{{ $node("n1").json["tag"] }}', 'number')).toBeNull();
  });

  it('lets a union through if any arm fits', () => {
    expect(hint('{{ $node("n1").json["flexible"] }}', 'number')).toBeNull();
  });

  it('says nothing about a value that is not exactly one reference', () => {
    // `Total: {{ … }}` is a string being built; the parts are stringified.
    expect(hint('Total: {{ $node("n1").json["email"] }}', 'number')).toBeNull();
    expect(hint('{{ $json["email"] }}', 'number')).toBeNull();
  });

  it('says nothing when no contract has arrived', () => {
    expect(hint('{{ $node("n1").json["email"] }}', 'number', {})).toBeNull();
  });
});

describe('stepSource — a port is a narrower address, not a new kind', () => {
  it('carries the port when one is named', () => {
    expect(stepSource('if_1', 'true')).toEqual({ kind: 'step', nodeId: 'if_1', port: 'true' });
  });

  it('normalizes main away, so one output never has two spellings', () => {
    expect(stepSource('a', 'main').port).toBeUndefined();
    expect(stepSource('a').port).toBeUndefined();
  });

  it('segmentFor writes the port through to the reference', () => {
    expect(segmentFor(stepSource('if_1', 'false'), '["email"]').raw).toBe(
      '{{ $node("if_1", "false").json["email"] }}',
    );
    expect(segmentFor(stepSource('a'), '["email"]').raw).toBe('{{ $node("a").json["email"] }}');
  });
});

describe('refKey — one string for a (step, port) pair', () => {
  it('is the bare node id for a main read, so nothing an ordinary step keyed moves', () => {
    expect(refKey('fetch_user')).toBe('fetch_user');
    expect(refKey('fetch_user', 'main')).toBe('fetch_user');
  });

  it('separates on a quote, which neither half can contain', () => {
    // `nodeIdProblem` refuses a quote in a step name so `$node("…")` stays
    // parseable; that same refusal is what makes this collision-free.
    expect(refKey('if_1', 'true')).toBe('if_1"true');
    expect(refKey('if_1', 'true')).not.toBe(refKey('if_1', 'false'));
  });
});

describe('fieldLookup across ports', () => {
  const lookup = fieldLookup({
    [refKey('if_1', 'true')]: contract([field('paid', 'string')]),
    [refKey('if_1', 'false')]: contract([field('unpaid', 'string')]),
  });

  it('answers each branch from its own contract, not from whichever arrived last', () => {
    expect(lookup(stepSource('if_1', 'true'), '["paid"]')).toEqual({
      known: true,
      type: 'string',
      path: 'paid',
    });
    expect(lookup(stepSource('if_1', 'false'), '["paid"]')).toEqual({
      known: false,
      path: '["paid"]',
    });
  });

  it('says nothing about a port no contract was fetched for', () => {
    expect(lookup(stepSource('if_1'), '["paid"]')).toBeUndefined();
  });
});
