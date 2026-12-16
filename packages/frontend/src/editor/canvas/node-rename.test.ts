import { describe, expect, it } from 'vitest';

import { nodeIdProblem, renameRefsInParams, renameRefsInText } from './node-rename';

describe('nodeIdProblem', () => {
  const existing = new Set(['start', 'refund', 'gate']);

  it('accepts a free-form name', () => {
    expect(nodeIdProblem('send receipt', existing, 'gate')).toBeNull();
  });

  it('accepts the name a step already has — a no-op rename is not an error', () => {
    expect(nodeIdProblem('gate', existing, 'gate')).toBeNull();
  });

  it('refuses a blank name, a taken one, and one that would break $node("…")', () => {
    expect(nodeIdProblem('   ', existing, 'gate')).toMatch(/needs a name/i);
    expect(nodeIdProblem('refund', existing, 'gate')).toMatch(/already has this name/i);
    expect(nodeIdProblem('say "hi"', existing, 'gate')).toMatch(/quote or a backslash/i);
  });
});

describe('renameRefsInText', () => {
  it('rewrites a pill reference and leaves its path alone', () => {
    expect(renameRefsInText('{{ $node("refund").json["amount"] }}', 'refund', 'payout')).toBe(
      '{{ $node("payout").json["amount"] }}',
    );
  });

  it('rewrites a nested path reference', () => {
    expect(
      renameRefsInText('{{ $node("a").json["customer"]["name"] }}', 'a', 'lookup customer'),
    ).toBe('{{ $node("lookup customer").json["customer"]["name"] }}');
  });

  it('leaves another step’s references untouched', () => {
    const text = 'Hi {{ $node("a").json["x"] }} and {{ $node("b").json["y"] }}';
    expect(renameRefsInText(text, 'a', 'c')).toBe(
      'Hi {{ $node("c").json["x"] }} and {{ $node("b").json["y"] }}',
    );
  });

  it('never rewrites plain text that merely contains the name', () => {
    expect(renameRefsInText('the refund is late', 'refund', 'payout')).toBe(
      'the refund is late',
    );
  });

  it('rewrites a hand-typed expression the pill grammar does not recognize', () => {
    // Single quotes, attribute-free subscript, arithmetic — an `expr` segment.
    expect(
      renameRefsInText("{{ $node('refund').json['amount'] * 2 }}", 'refund', 'payout'),
    ).toBe("{{ $node('payout').json['amount'] * 2 }}");
  });

  it('is a no-op on a string with no reference in it at all', () => {
    expect(renameRefsInText('hello', 'a', 'b')).toBe('hello');
  });

  /* Multi-output step references. Both of these silently lost a branch before
     the grammar learned about ports: the pill path re-emitted the reference
     from `nodeId` alone and dropped `"true"`, and the raw-text regex ran to
     the closing paren, so a reference carrying a port stopped matching and a
     renamed step orphaned it. Neither says anything at edit time. */
  it('keeps the port when it rewrites a branch reference', () => {
    expect(
      renameRefsInText('{{ $node("if_1", "true").json["email"] }}', 'if_1', 'is paid'),
    ).toBe('{{ $node("is paid", "true").json["email"] }}');
  });

  it('keeps the port in a hand-typed expression the pill grammar does not read', () => {
    expect(
      renameRefsInText("{{ $node('if_1', 'false').json['n'] * 2 }}", 'if_1', 'gate'),
    ).toBe("{{ $node('gate', 'false').json['n'] * 2 }}");
  });

  it('rewrites every branch of a step at once, and nothing of another step', () => {
    const text =
      '{{ $node("if_1", "true").json["x"] }} / {{ $node("if_1", "false").json["y"] }} / {{ $node("if_2", "true").json["z"] }}';
    expect(renameRefsInText(text, 'if_1', 'gate')).toBe(
      '{{ $node("gate", "true").json["x"] }} / {{ $node("gate", "false").json["y"] }} / {{ $node("if_2", "true").json["z"] }}',
    );
  });

  it('leaves a reference whose second argument is itself a call alone', () => {
    // `[^()]*` refuses to span a nested paren rather than mis-spanning it: the
    // reference goes unrewritten, exactly as it did before ports existed, and
    // never half-rewritten into something that no longer parses.
    const text = '{{ $node("if_1", pick()).json["x"] }}';
    expect(renameRefsInText(text, 'if_1', 'gate')).toBe(text);
  });
});

describe('renameRefsInParams', () => {
  it('reaches values nested inside a json param — where most references live', () => {
    const params = {
      url: '{{ $node("a").json["url"] }}',
      fields: {
        to: '{{ $node("a").json["email"] }}',
        note: 'no reference here',
      },
      input_data: [{ key: 'who', value: '{{ $node("a").json["name"] }}' }],
      retries: 3,
      nothing: null,
    };
    expect(renameRefsInParams(params, 'a', 'lookup')).toEqual({
      url: '{{ $node("lookup").json["url"] }}',
      fields: {
        to: '{{ $node("lookup").json["email"] }}',
        note: 'no reference here',
      },
      input_data: [{ key: 'who', value: '{{ $node("lookup").json["name"] }}' }],
      retries: 3,
      nothing: null,
    });
  });
});
