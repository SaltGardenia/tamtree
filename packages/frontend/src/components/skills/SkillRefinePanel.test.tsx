import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { SkillRefinePanel } from './SkillRefinePanel';
import { MAX_TRANSCRIPT_ENTRIES, type RefineTurn } from '../../lib/api/skills';

const CURRENT = ['---', 'name: refunds', 'description: x', '---', '', 'Say no politely.'].join('\n');
const REVISED = ['---', 'name: refunds', 'description: x', '---', '', 'Say no kindly.'].join('\n');

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function mount({
  onApply = vi.fn<(markdown: string) => void>(),
  fetchMock = vi.fn().mockResolvedValue(json({ skill_markdown: REVISED, reply: 'Softened it.' })),
  currentMarkdown = CURRENT,
}: {
  onApply?: ReturnType<typeof vi.fn<(markdown: string) => void>>;
  fetchMock?: ReturnType<typeof vi.fn>;
  currentMarkdown?: string;
} = {}) {
  vi.stubGlobal('fetch', fetchMock);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <SkillRefinePanel
        isOpen
        onClose={() => {}}
        currentMarkdown={currentMarkdown}
        onApply={onApply}
        resetKey="skill-1"
        skillName="refunds"
      />
    </QueryClientProvider>,
  );
  return { onApply, fetchMock };
}

function ask(text: string) {
  const input = screen.getByPlaceholderText('What should change?');
  fireEvent.change(input, { target: { value: text } });
  fireEvent.keyDown(input, { key: 'Enter' });
}

afterEach(() => vi.unstubAllGlobals());

describe('SkillRefinePanel', () => {
  it('shows the reply and holds the revision behind a diff until Apply', async () => {
    const { onApply, fetchMock } = mount();
    ask('be kinder');

    expect(await screen.findByText('Softened it.')).toBeInTheDocument();
    expect(onApply).not.toHaveBeenCalled();

    // The diff is open on arrival; it names what changed rather than just tinting it.
    expect(screen.getByText(/1 line added, 1 line removed/)).toBeInTheDocument();
    expect(screen.getByText('Say no kindly.')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
    expect(onApply).toHaveBeenCalledWith(REVISED);
    expect(screen.getByText(/Applied to your draft/)).toBeInTheDocument();

    // The panel talks to /refine and nothing else — no create, no update.
    expect(fetchMock.mock.calls.every(([path]) => path === '/api/skills/refine')).toBe(true);
  });

  it('dismisses a suggestion without touching the draft', async () => {
    const { onApply } = mount();
    ask('be kinder');
    await screen.findByText('Softened it.');

    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
    expect(onApply).not.toHaveBeenCalled();
    expect(screen.getByText('Dismissed.')).toBeInTheDocument();
  });

  it('carries the transcript itself — the server keeps nothing', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(json({ skill_markdown: REVISED, reply: 'Softened it.' }))
      .mockResolvedValueOnce(json({ skill_markdown: REVISED, reply: 'Shortened it.' }));
    mount({ fetchMock });

    ask('be kinder');
    await screen.findByText('Softened it.');
    ask('now shorter');
    await screen.findByText('Shortened it.');

    const first = JSON.parse(String((fetchMock.mock.calls[0][1] as RequestInit).body));
    const second = JSON.parse(String((fetchMock.mock.calls[1][1] as RequestInit).body));
    expect(first.transcript).toEqual([]);
    expect(first.current_markdown).toBe(CURRENT);
    expect(second.transcript).toEqual([
      { role: 'user', content: 'be kinder' },
      { role: 'assistant', content: 'Softened it.' },
    ]);
  });

  it('trims the transcript to the server’s cap instead of 422ing on the 11th turn', async () => {
    // The cap is 20 *entries* and a turn is two of them, so an untrimmed
    // eleventh request is rejected outright — and every one after it.
    const fetchMock = vi.fn().mockImplementation((_path: string, init: RequestInit) => {
      const n = JSON.parse(String(init.body)).instruction.replace('ask ', '');
      return Promise.resolve(json({ skill_markdown: REVISED, reply: `reply ${n}` }));
    });
    mount({ fetchMock });

    for (let i = 0; i < 13; i += 1) {
      ask(`ask ${i}`);
      await screen.findByText(`reply ${i}`);
    }

    const sent = fetchMock.mock.calls.map(
      ([, init]) => JSON.parse(String((init as RequestInit).body)).transcript as RefineTurn[],
    );
    expect(sent).toHaveLength(13);
    expect(Math.max(...sent.map((t) => t.length))).toBeLessThanOrEqual(MAX_TRANSCRIPT_ENTRIES);

    // Trimmed from the oldest end: the last request still carries the turns
    // just before it, and never starts mid-turn.
    const last = sent[12];
    expect(last).toHaveLength(MAX_TRANSCRIPT_ENTRIES);
    expect(last[0]).toEqual({ role: 'user', content: 'ask 2' });
    expect(last[MAX_TRANSCRIPT_ENTRIES - 1]).toEqual({ role: 'assistant', content: 'reply 11' });
  });

  it('says so when a revision comes back identical', async () => {
    mount({
      fetchMock: vi.fn().mockResolvedValue(json({ skill_markdown: CURRENT, reply: 'No change.' })),
    });
    ask('do nothing');

    expect(await screen.findByText(/came back identical to your draft/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Apply' })).toBeNull();
  });

  it('surfaces a refine failure in the server’s words', async () => {
    mount({
      fetchMock: vi
        .fn()
        .mockResolvedValue(
          json({ error: { code: 'refine_failed', message: 'The model didn’t return a revision.' } }, 502),
        ),
    });
    ask('be kinder');

    expect(await screen.findByText('The model didn’t return a revision.')).toBeInTheDocument();
  });
});
