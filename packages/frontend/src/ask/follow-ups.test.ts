import { describe, expect, it } from 'vitest';

import { splitFollowUps } from './follow-ups';

describe('splitFollowUps', () => {
  it('takes the questions off the end of the answer', () => {
    const answer = 'Two runs failed:\n- Billing sync\n- Invoice sync';
    expect(
      splitFollowUps(`${answer}\n<follow-ups>["Why did Billing fail?", "Retry it?"]</follow-ups>`),
    ).toEqual({ text: answer, followUps: ['Why did Billing fail?', 'Retry it?'] });
  });

  it('offers no chips after a short one-line reply', () => {
    expect(splitFollowUps("You're welcome!\n<follow-ups>[\"What failed?\"]</follow-ups>")).toEqual({
      text: "You're welcome!",
      followUps: [],
    });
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
    expect(splitFollowUps(`Ok.\nMore.<follow-ups>${tail}</follow-ups>`).followUps).toEqual([
      'a',
      'b',
      'c',
    ]);
  });
});
