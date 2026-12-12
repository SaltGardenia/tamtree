import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { describe, expect, it } from 'vitest';

import type { ChatItem } from '../run';
import { ApprovalCard, AssistantBubble, AwaitingBanner, ChatMessageList } from './ChatBubbles';

const ITEMS: ChatItem[] = [
  { id: 'u1', seq: 1, type: 'user', content: 'Ship the order' },
  { id: 't1', seq: 2, type: 'think', iteration: 1, summary: 'Checking the order status' },
  { id: 'a1', seq: 3, type: 'act', iteration: 1, actType: 'tool', target: 'todo_write' },
  {
    id: 'o1',
    seq: 4,
    type: 'observe',
    iteration: 1,
    // R2-F-010: this is what `_observe_summary` produces for a non-string
    // tool result — the exact shape that used to render raw in the panel.
    summary: '{"todos":[{"id":1,"text":"Check inventory","done":false}]}',
  },
  {
    id: 'g1',
    seq: 5,
    type: 'guardrail',
    rule: 'Refund promises',
    action: 'flag',
    detail: null,
    iteration: 1,
  },
  { id: 'a2', seq: 6, type: 'assistant', content: 'Your order has shipped.' },
];

describe('ChatMessageList trace collapse (R2-F-010)', () => {
  it('hides think/act/observe bubbles by default, behind a Show trace toggle', () => {
    render(<ChatMessageList items={ITEMS} />);

    expect(screen.getByText('Ship the order')).toBeInTheDocument();
    expect(screen.getByText('Your order has shipped.')).toBeInTheDocument();
    // Guardrail findings are not "raw internals" — always visible.
    expect(screen.getByText(/Refund promises/)).toBeInTheDocument();

    expect(screen.queryByText(/Checking the order status/)).not.toBeInTheDocument();
    expect(screen.queryByText('todo_write')).not.toBeInTheDocument();
    expect(screen.queryByText(/"todos":/)).not.toBeInTheDocument();

    expect(screen.getByRole('button', { name: 'Show trace (3 steps)' })).toBeInTheDocument();
  });

  it('reveals the trace on click, including the raw JSON summary, and can hide it again', () => {
    render(<ChatMessageList items={ITEMS} />);

    fireEvent.click(screen.getByRole('button', { name: 'Show trace (3 steps)' }));
    expect(screen.getByText(/Checking the order status/)).toBeInTheDocument();
    expect(screen.getByText('todo_write')).toBeInTheDocument();
    expect(screen.getByText(/"todos":/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Hide trace' }));
    expect(screen.queryByText(/Checking the order status/)).not.toBeInTheDocument();
  });

  it('shows no toggle at all when the transcript has no trace steps', () => {
    render(<ChatMessageList items={[{ id: 'u1', seq: 1, type: 'user', content: 'Hi' }]} />);
    expect(screen.queryByRole('button', { name: /Show trace/ })).not.toBeInTheDocument();
  });

  it('uses singular copy for exactly one hidden step', () => {
    render(
      <ChatMessageList
        items={[{ id: 't1', seq: 1, type: 'think', iteration: 1, summary: 'Thinking' }]}
      />,
    );
    expect(screen.getByRole('button', { name: 'Show trace (1 step)' })).toBeInTheDocument();
  });
});

describe('ChatMessageList — what a chat turn leaves behind', () => {
  const skipped = (id: string, seq: number, rule: string): ChatItem => ({
    id,
    seq,
    type: 'guardrail',
    rule,
    action: 'allow',
    detail:
      'detector error (RuntimeError): no guardrail judge model configured (guardrail_model_profile)',
    iteration: 0,
  });

  it('shows checks that could not run once, not a row per check per turn', () => {
    render(
      <ChatMessageList
        items={[
          { id: 'u1', seq: 1, type: 'user', content: 'Hello' },
          skipped('g1', 2, 'moderation'),
          skipped('g2', 3, 'policy_compliance'),
          { id: 'u2', seq: 4, type: 'user', content: 'how things' },
          skipped('g3', 5, 'moderation'),
          skipped('g4', 6, 'policy_compliance'),
        ]}
      />,
    );
    expect(screen.getAllByText(/Not running/)).toHaveLength(1);
    expect(
      screen.getByText(
        'Not running: moderation, policy_compliance — no guardrail judge model configured (guardrail_model_profile)',
      ),
    ).toBeInTheDocument();
    // The individual rows are still there, with the trace.
    fireEvent.click(screen.getByRole('button', { name: 'Show trace (4 steps)' }));
    expect(screen.getAllByText(/moderation — allow/)).toHaveLength(2);
  });

  it('puts a plain allow with the trace and keeps a check that acted', () => {
    render(
      <ChatMessageList
        items={[
          { id: 'g1', seq: 1, type: 'guardrail', rule: 'pii', action: 'allow', detail: null, iteration: 0 },
          { id: 'g2', seq: 2, type: 'guardrail', rule: 'pii', action: 'redacted', detail: null, iteration: 0 },
        ]}
      />,
    );
    expect(screen.queryByText(/pii — allow/)).not.toBeInTheDocument();
    expect(screen.getByText(/pii — redacted/)).toBeInTheDocument();
  });

  it('shows a run of the same finding once, with a count', () => {
    const redact = (id: string, seq: number, detail: string | null): ChatItem => ({
      id,
      seq,
      type: 'guardrail',
      rule: 'pii',
      action: 'redact',
      detail,
      iteration: 0,
    });
    render(
      <ChatMessageList
        items={[
          { id: 'u1', seq: 1, type: 'user', content: 'Plan the launch' },
          redact('g1', 2, 'email'),
          // A member's trace between them is hidden, so they read as one run.
          { id: 'o1', seq: 3, type: 'observe', iteration: 1, summary: 'fetched' },
          redact('g2', 4, 'email'),
          redact('g3', 5, 'email'),
          { id: 'a1', seq: 6, type: 'assistant', content: 'Here is the brief.' },
          redact('g4', 7, 'email'),
          redact('g5', 8, 'phone'),
        ]}
      />,
    );
    expect(screen.getByText('pii — redact (email) ×3')).toBeInTheDocument();
    // After the reply: a new run, and differing details are not named.
    expect(screen.getByText('pii — redact ×2')).toBeInTheDocument();
    expect(screen.getAllByText(/pii — redact/)).toHaveLength(2);
  });

  it('drops the success banner after a reply but keeps a failed or stopped turn', () => {
    render(
      <ChatMessageList
        items={[
          { id: 'b1', seq: 1, type: 'banner', status: 'succeeded' },
          { id: 'b2', seq: 2, type: 'banner', status: 'failed' },
          { id: 'b3', seq: 3, type: 'banner', status: 'cancelled' },
        ]}
      />,
    );
    expect(screen.queryByText('Run finished successfully')).not.toBeInTheDocument();
    expect(screen.getByText('Run failed')).toBeInTheDocument();
    expect(screen.getByText('Run stopped')).toBeInTheDocument();
  });
});

describe('ApprovalCard', () => {
  it('shows code_run’s program as code, not a JSON string', () => {
    const { container } = render(
      <ApprovalCard
        pendingTool={{ name: 'code_run', args: { code: 'import json\nresult = 1', data: null } }}
        onApprove={() => {}}
        onReject={() => {}}
        onEdit={() => {}}
      />,
    );
    const shown = container.querySelector('.cm-content');
    expect(shown?.textContent).toContain('import json');
    // The JSON preview is replaced; the edit box below still holds the args.
    expect(container.querySelector('pre')).toBeNull();
  });

  it('shows any other tool’s arguments as JSON', () => {
    render(
      <ApprovalCard
        pendingTool={{ name: 'http_request', args: { method: 'POST' } }}
        onApprove={() => {}}
        onReject={() => {}}
        onEdit={() => {}}
      />,
    );
    expect(screen.getAllByText(/"method": "POST"/).length).toBeGreaterThan(0);
  });
});

describe('ChatMessageList questions', () => {
  it('shows an answered question with the chosen option, and hides one still open', () => {
    render(
      <ChatMessageList
        items={[
          {
            id: 'q1',
            seq: 1,
            type: 'question',
            prompt: 'Who is the primary customer?',
            choices: ['Enterprise', 'Mid-market'],
            answer: 'Mid-market',
          },
          { id: 'u1', seq: 2, type: 'user', content: 'Mid-market' },
          { id: 'q2', seq: 3, type: 'question', prompt: 'Which region?', choices: ['EU'] },
        ]}
      />,
    );
    expect(screen.getByText('Who is the primary customer?')).toBeInTheDocument();
    expect(screen.getByText('· Answered')).toBeInTheDocument();
    expect(screen.getByText('(your answer)').closest('li')).toHaveTextContent('Mid-market');
    // No buttons: an answered question offers nothing to click.
    expect(screen.queryByRole('button', { name: 'Enterprise' })).toBeNull();
    // The open one is asked by the live banner, not the list.
    expect(screen.queryByText('Which region?')).toBeNull();
    // The card shows the reply, so it is not printed again as a bubble.
    expect(screen.getAllByText('Mid-market')).toHaveLength(1);
  });

  it('quotes a reply in the person\'s own words inside the card, once', () => {
    render(
      <ChatMessageList
        items={[
          {
            id: 'q1',
            seq: 1,
            type: 'question',
            prompt: 'Which region?',
            choices: ['EU', 'APAC'],
            answer: 'Latin America, Brazil first',
          },
          { id: 'u1', seq: 2, type: 'user', content: 'Latin America, Brazil first' },
        ]}
      />,
    );
    expect(screen.getAllByText('Latin America, Brazil first')).toHaveLength(1);
    expect(screen.getByText('Your answer:')).toBeInTheDocument();
  });

  it('keeps a later message that differs from the answer', () => {
    render(
      <ChatMessageList
        items={[
          {
            id: 'q1',
            seq: 1,
            type: 'question',
            prompt: 'Which region?',
            choices: ['EU'],
            answer: 'EU',
          },
          { id: 'u1', seq: 2, type: 'user', content: 'EU' },
          { id: 'a1', seq: 3, type: 'assistant', content: 'Done.' },
          { id: 'u2', seq: 4, type: 'user', content: 'EU' },
        ]}
      />,
    );
    // Only the reply right after the question is folded in; a later, separate
    // message with the same text is still the person's own turn.
    expect(screen.getAllByText('EU')).toHaveLength(2);
  });
});

describe('AssistantBubble markdown', () => {
  it('renders a markdown answer as elements, and markup as text', () => {
    const { container } = render(
      <ChatMessageList
        items={[
          {
            id: 'a1',
            seq: 1,
            type: 'assistant',
            content: [
              '# Executive Brief',
              '',
              '**Go**, with conditions.',
              '',
              '| Metric | Base |',
              '|---|--:|',
              '| Revenue | 1.2m |',
              '',
              '<script>alert(1)</script>',
            ].join('\n'),
          },
        ]}
      />,
    );
    expect(screen.getByRole('heading', { name: 'Executive Brief' })).toBeInTheDocument();
    expect(screen.getByText('Go').tagName).toBe('STRONG');
    expect(screen.getByRole('columnheader', { name: 'Base' })).toHaveClass('text-right');
    expect(screen.getByRole('cell', { name: 'Revenue' })).toBeInTheDocument();
    expect(container.querySelector('script')).toBeNull();
    expect(screen.getByText('<script>alert(1)</script>')).toBeInTheDocument();
  });
});

describe('AwaitingBanner markdown', () => {
  it('renders a question written in markdown as elements, not one run-on block', () => {
    render(
      <AwaitingBanner
        state={{
          kind: 'input',
          prompt: [
            'To scope this I need a bit more detail.',
            '',
            'Tell me:',
            '1. **AI service mix** - which matches you?',
            '2. **Target market** - which region?',
          ].join('\n'),
          pendingTool: null,
          nodeId: null,
        }}
      />,
    );
    expect(screen.getAllByRole('listitem')).toHaveLength(2);
    expect(screen.getByText('AI service mix').tagName).toBe('STRONG');
    expect(screen.queryByText(/\*\*/)).not.toBeInTheDocument();
  });
});

describe('AssistantBubble citations (knowledge-plugins E2)', () => {
  it('marks cited [n] with its source and lists the sources, linking only http(s)', () => {
    const { container } = render(
      <AssistantBubble
        content="Five business days [1]. Not [4]."
        citations={[
          {
            n: 1,
            title: 'Refund policy',
            page: 2,
            uri: 'https://help.example.com/refunds',
            image_ref: 'javascript:alert(1)',
            snippet: 'Refunds are paid within five business days.',
          },
        ]}
      />,
    );
    const marker = screen.getByRole('button', { name: 'Source 1: Refund policy, p. 2' });
    expect(marker.textContent).toBe('[1]');
    expect(container.textContent).toContain('Not [4].');
    expect(screen.getByText('1 source')).toBeTruthy();
    const hrefs = Array.from(container.querySelectorAll('a')).map((a) => a.getAttribute('href'));
    expect(hrefs).toEqual(['https://help.example.com/refunds']);
  });

  it('opens a cited source on a click, with its snippet and passage (5.7)', async () => {
    render(
      <MemoryRouter>
        <AssistantBubble
          content="Five business days [1]."
          citations={[
            {
              n: 1,
              title: 'Refund policy',
              snippet: 'Refunds are paid within five business days.',
              kb_id: 'kb-1',
              document_id: 'doc-1',
              chunk_id: 'c-9',
            },
          ]}
        />
      </MemoryRouter>,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Source 1: Refund policy' }));
    const link = await screen.findByRole('link', { name: 'Open the passage' });
    expect(link.getAttribute('href')).toBe('/knowledge/kb-1?document=doc-1&passage=c-9');
    expect(screen.getAllByText('Refunds are paid within five business days.').length).toBeGreaterThan(0);
  });
});
