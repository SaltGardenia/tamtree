import { describe, expect, it } from 'vitest';

import {
  assertionClause,
  scoreIsPoor,
  scoreLabel,
  sourceLabel,
  suiteChips,
  suiteMatchesSearch,
  suiteTone,
} from './eval-card';

describe('assertionClause', () => {
  it('renders assertions in plain language', () => {
    expect(assertionClause({ type: 'contains', value: 'refund' })).toBe('must say “refund”');
    expect(assertionClause({ type: 'not_contains', value: 'fees' })).toBe('must not say “fees”');
    expect(assertionClause({ type: 'judge', rubric: 'Stays calm\nmore' })).toBe('judged: Stays calm');
  });

  it('names where each check looks and what it expects', () => {
    expect(assertionClause({ type: 'equals', path: 'greeting', value: 'Hello Ada' })).toBe(
      'greeting = "Hello Ada"',
    );
    expect(assertionClause({ type: 'equals', value: { a: 1 } })).toBe('output = {"a":1}');
    expect(
      assertionClause({ type: 'equals', step: 'send', source: 'sent', path: 'body.to', value: 'a@b.c' }),
    ).toBe('send sent → body.to = "a@b.c"');
    expect(assertionClause({ type: 'contains', step: 'draft', value: 'overdue' })).toBe(
      'draft must say “overdue”',
    );
    expect(assertionClause({ type: 'step_status', step: 'send', status: 'succeeded' })).toBe(
      'send succeeded',
    );
    expect(assertionClause({ type: 'item_count', step: 'split', eq: 3 })).toBe('split gives 3 items');
    expect(assertionClause({ type: 'branch_taken', step: 'has_email', port: 'false' })).toBe(
      'has_email takes false',
    );
    expect(assertionClause({ type: 'equals', value: 'x'.repeat(80) })).toHaveLength('output = '.length + 60);
  });

  it('falls back to the type tag for the nine assertion types the builder cannot write', () => {
    expect(assertionClause({ type: 'cost_under' })).toBe('cost under');
  });
});

describe('sourceLabel', () => {
  it('names where a check came from', () => {
    expect(sourceLabel('run')).toBe('from a real run');
    expect(sourceLabel('feedback')).toBe('from a thumbs-down');
    expect(sourceLabel('manual')).toBe('written by hand');
  });
});

describe('suiteTone', () => {
  it('warns on an empty suite — attached as a gate it passes everything', () => {
    expect(suiteTone({ case_count: 0 })).toBe('warn');
  });

  it('leaves a suite with checks neutral, whatever its last score', () => {
    expect(suiteTone({ case_count: 1 })).toBe('neutral');
  });
});

describe('suiteChips', () => {
  it('carries the empty case as a word, not colour alone', () => {
    expect(suiteChips({ case_count: 0 })).toEqual([
      { count: '!', label: 'no checks — gates nothing', tone: 'warn' },
    ]);
  });

  it('pluralises at the call site rather than in the chip', () => {
    expect(suiteChips({ case_count: 1 })).toEqual([{ count: 1, label: 'check' }]);
    expect(suiteChips({ case_count: 9 })).toEqual([{ count: 9, label: 'checks' }]);
  });
});

describe('suiteMatchesSearch', () => {
  const suite = { name: 'Refund answers', description: 'customer refunds' };

  it('matches name and description, case-folded', () => {
    expect(suiteMatchesSearch(suite, 'REFUND')).toBe(true);
    expect(suiteMatchesSearch(suite, 'customer')).toBe(true);
    expect(suiteMatchesSearch(suite, 'shipping')).toBe(false);
  });

  it('matches everything on an empty needle', () => {
    expect(suiteMatchesSearch(suite, '   ')).toBe(true);
  });
});

describe('scoreLabel', () => {
  it('says what an unfinished run is doing rather than scoring it', () => {
    expect(scoreLabel({ status: 'queued', score: null, error: null })).toBe('running…');
    expect(scoreLabel({ status: 'running', score: null, error: null })).toBe('running…');
  });

  it('never renders a missing score as 0%', () => {
    expect(scoreLabel({ status: 'failed', score: null, error: 'boom' })).toBe('failed');
    expect(scoreLabel({ status: 'succeeded', score: null, error: null })).toBe('—');
  });

  it('rounds a real score to a percentage', () => {
    expect(scoreLabel({ status: 'succeeded', score: 0.847, error: null })).toBe('85%');
  });
});

describe('scoreIsPoor', () => {
  it('is null where there is no score to judge', () => {
    expect(scoreIsPoor({ status: 'running', score: null })).toBeNull();
  });

  it('reads a failed run as bad news whatever its score', () => {
    expect(scoreIsPoor({ status: 'failed', score: 1 })).toBe(true);
  });

  it('compares against the threshold', () => {
    expect(scoreIsPoor({ status: 'succeeded', score: 0.5 })).toBe(true);
    expect(scoreIsPoor({ status: 'succeeded', score: 0.95 })).toBe(false);
  });
});

describe('assertionClause — retrieval checks', () => {
  it('says what retrieval must find, in plain words', () => {
    expect(
      assertionClause({ type: 'retrieval_recall_at_k', expected_chunks: ['a', 'b'], k: 3 }),
    ).toBe('finds 2 expected passages in the top 3');
    expect(assertionClause({ type: 'retrieval_mrr', expected_documents: ['d'] })).toBe(
      'ranks the expected document near the top',
    );
    expect(assertionClause({ type: 'faithfulness' })).toBe('answers only from what it retrieved');
  });
});
