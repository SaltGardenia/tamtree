import { describe, expect, it } from 'vitest';

import { splitFollowUps } from './follow-ups';

describe('splitFollowUps', () => {
  it('takes the questions off the end of the answer', () => {
    expect(
      splitFollowUps('Two runs failed.\n<follow-ups>["Why did Billing fail?", "Retry it?"]</follow-ups>'),
    ).toEqual({ text: 'Two runs failed.', followUps: ['Why did Billing fail?', 'Retry it?'] });
  });

  it('leaves an answer without a tail alone', () => {
    expect(splitFollowUps('All good.')).toEqual({ text: 'All good.', followUps: [] });
  });

  it('hides a tail that is still streaming, or broken, without chips', () => {
    expect(splitFollowUps('Done.\n<follow-ups>["Wh')).toEqual({ text: 'Done.', followUps: [] });
    expect(splitFollowUps('Done.\n<follow-ups>not json</follow-ups>')).toEqual({
      text: 'Done.',
      followUps: [],
    });
  });

  it('keeps at most three short questions', () => {
    const tail = JSON.stringify(['a', '', 'b', 7, 'c', 'd', 'x'.repeat(200)]);
    expect(splitFollowUps(`Ok.<follow-ups>${tail}</follow-ups>`).followUps).toEqual(['a', 'b', 'c']);
  });
});
