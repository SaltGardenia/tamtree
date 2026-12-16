import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';

import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { AGENT_SECTION_ANCHORS } from '../../components/attachments/agent-anchors';
import { ToastProvider } from '../../components/ui';

import type { Agent, AgentInsights, AgentUsageFlow } from '../../lib/api/agents';
import { AgentDetailPage } from './AgentDetailPage';
import { DETAIL_GRID } from '../../components/ui';
import { HeaderHarness } from '../../test/header-harness';

const AGENT: Agent = {
  id: 'a1',
  name: 'Support Lead',
  description: null,
  version: 2,
  instructions: 'Help customers.',
  model_profile_id: 'mp1',
  model_profile_name: 'Claude Sonnet',
  persona_id: null,
  persona_name: null,
  policy_ids: [],
  allow_general_subagents: false,
  memory_mode: 'long_term',
  model_tier: null,
  skill_version_ids: ['sv1'],
  tool_ids: ['t1'],
  knowledge_base_ids: [],
  // The summaries: what names the attached rows without a catalog fetch.
  tools: [
    {
      id: 't1',
      name: 'Issue refunds',
      description: 'Refund a charge.',
      side_effecting: true,
      review_status: 'approved',
      mcp_server_id: 'm1',
      mcp_server_name: 'Stripe',
      kind: 'mcp_external',
      allow_autonomous: false,
    },
  ],
  skills: [
    { skill_version_id: 'sv1', skill_id: 's1', name: 'Refunds', version: 1, scan_status: 'clean' },
  ],
  knowledge: [],
  created_at: '2026-07-08T10:00:00',
  updated_at: '2026-07-08T10:00:00',
};

const EMPTY_INSIGHTS: AgentInsights = {
  window_days: 7,
  used_by: [],
  runs: 0,
  avg_run_ms: null,
  avg_cost_per_run_usd: null,
  avg_tokens_in_per_turn: null,
  avg_tokens_out_per_turn: null,
  total_tokens_in: 0,
  total_tokens_out: 0,
  total_cost_usd: '0',
  cost_exact: '0',
  cost_estimated: '0',
  unpriced_calls: 0,
  own_cost_usd: '0',
  unattributed_runs: 0,
  spend_today_usd: '0',
  models: [],
};

const ACTIVE_INSIGHTS: AgentInsights = {
  window_days: 7,
  used_by: [{ flow_id: 'f1', name: 'Support triage', runs: 12, last_run_at: '2026-07-29T00:00:00' }],
  runs: 12,
  avg_run_ms: 912.4,
  avg_cost_per_run_usd: '0.0412',
  avg_tokens_in_per_turn: 2412,
  avg_tokens_out_per_turn: 604,
  total_tokens_in: 2904312,
  total_tokens_out: 731004,
  total_cost_usd: '51.340000',
  cost_exact: '51.340000',
  cost_estimated: '0',
  unpriced_calls: 0,
  own_cost_usd: '38.900000',
  unattributed_runs: 2,
  spend_today_usd: '5.200000',
  models: [{ provider: 'anthropic', model: 'claude-sonnet-4-5', calls: 12 }],
};

function body(payload: unknown, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const skill = (id: string, name: string, version: number) => ({
  id: `s-${id}`,
  name,
  description: '',
  content_md: '',
  version,
  skill_version_id: id,
  scan_status: 'clean',
  scan_findings: [],
  created_at: '',
  updated_at: '',
});

function stubApi(
  insights: AgentInsights = EMPTY_INSIGHTS,
  usage: AgentUsageFlow[] = [],
  agent: Agent = AGENT,
  skills: unknown[] = [skill('sv1', 'Refunds', 1), skill('sv2', 'Escalation etiquette', 2)],
) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === 'PATCH') return Promise.resolve(body(agent));
    if (url.startsWith('/api/agents/a1/insights')) return Promise.resolve(body(insights));
    if (url === '/api/agents/a1/usage') return Promise.resolve(body({ items: usage }));
    if (url === '/api/agents/a1') return Promise.resolve(body(agent));
    if (url === '/api/models')
      return Promise.resolve(
        body({
          items: [
            {
              id: 'mp1',
              name: 'Claude Sonnet',
              provider: 'anthropic',
              model: 'x',
              params: {},
              is_default: true,
              has_credential: true,
              modality: 'chat',
              created_at: '',
              updated_at: '',
            },
          ],
        }),
      );
    if (url === '/api/skills') return Promise.resolve(body({ items: skills }));
    // personas, policies, tools, knowledge-bases -> empty lists
    return Promise.resolve(body({ items: [], total: 0 }));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={['/agents/a1']}>
          <HeaderHarness>
            <Routes>
              <Route path="/agents/:id" element={<AgentDetailPage />} />
              <Route path="/agents" element={<p>Agents list</p>} />
            </Routes>
          </HeaderHarness>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

async function patchBody(fetchMock: ReturnType<typeof stubApi>) {
  const call = await vi.waitFor(() => {
    const found = fetchMock.mock.calls.find(([, init]) => (init as RequestInit)?.method === 'PATCH');
    expect(found).toBeTruthy();
    return found!;
  });
  expect(String(call[0])).toBe('/api/agents/a1');
  return JSON.parse(String((call[1] as RequestInit).body));
}

afterEach(() => vi.unstubAllGlobals());

/** Instructions are a WYSIWYG since. Its raw-markdown toggle is the
 *  user-facing way to set the stored string exactly, and the only one a
 *  `fireEvent.change` can drive — a contenteditable has no value setter. Both
 *  editors answer to the same accessible name, so `instructionsField()` finds
 *  whichever is showing. */
async function editInstructions(value: string) {
  fireEvent.click(await screen.findByRole('button', { name: 'Raw markdown' }));
  fireEvent.change(instructionsField(), { target: { value } });
}

const instructionsField = () => screen.getByRole('textbox', { name: 'Instructions' });
/** The breadcrumb's parent crumb — the only link in the bar, and the leave
 *  guard's exit. */
const backLink = () => screen.getByRole('link', { name: 'Agents' });

describe('AgentDetailPage', () => {
  it('loads the agent into the edit form', async () => {
    stubApi();
    mount();
    expect(await screen.findByRole('heading', { name: 'Support Lead' })).toBeTruthy();
    expect(screen.getByText('v2')).toBeTruthy();
    expect(instructionsField()).toHaveTextContent('Help customers.');
  });

  /* The shell bar is a breadcrumb, and its last crumb is the record — not the
     generic "Agent Details" it used to read, which only repeated the crumb
     before it. It is the *saved* name: the hero's name field edits a draft,
     and a trail that rewrote itself as you typed would be reporting a place
     you have not gone yet. */
  it('names the last crumb after the agent, not the draft', async () => {
    stubApi();
    mount();

    // The crumb starts generic and is renamed when the query lands, so wait on
    // the record rather than on the nav, which is there from the first render.
    await screen.findByRole('heading', { level: 1, name: /Support Lead/ });
    const crumb = screen.getByLabelText('Breadcrumb');
    expect(crumb).toHaveTextContent('Support Lead');
    expect(within(crumb).queryByText('Agent Details')).toBeNull();
    // Home leads every trail, then the listing; both are links, the record is not.
    expect(within(crumb).getByRole('link', { name: 'Home' })).toHaveAttribute('href', '/dashboard');
    expect(within(crumb).getByRole('link', { name: 'Agents' })).toHaveAttribute('href', '/agents');
    expect(within(crumb).getByText('Support Lead').closest('a')).toBeNull();
  });

  it('scans as "Instructions (System Prompt)" with a leading icon, aria-hidden', async () => {
    stubApi();
    mount();
    const heading = await screen.findByRole('heading', { name: 'Instructions (System Prompt)' });
    expect(heading.querySelector('svg')).toHaveAttribute('aria-hidden', 'true');
    // Tools/Skills/Knowledge get the same heading-icon treatment.
    const tools = screen.getByRole('heading', { name: /^Tools/ });
    expect(tools.querySelector('svg')).toHaveAttribute('aria-hidden', 'true');
  });

  it('resolves every AGENT_SECTION_ANCHORS id in the page variant', async () => {
    // `memory` sits inside the collapsed Advanced-settings `<details>` — closed
    // details still keep their content in the DOM, so a plain `getElementById`
    // finds it without needing `revealAgentAnchor`.
    stubApi();
    const { container } = mount();
    await screen.findByRole('heading', { name: 'Support Lead' });
    for (const id of Object.values(AGENT_SECTION_ANCHORS)) {
      expect(container.ownerDocument.getElementById(id)).not.toBeNull();
    }
  });

  /* Phase E, the ask: "if the user selects a collection then no need to ask for
     model selection". One control, and it is the first thing on the page —
     which model an agent thinks with decides what it can afford and how well it
     follows a long brief, and it had been buried in a collapsed disclosure
     below the fold. */
  describe('the Model section', () => {
    it('leads the configuration, above Instructions', async () => {
      stubApi();
      mount();
      await screen.findByRole('heading', { name: 'Support Lead' });
      const headings = screen
        .getAllByRole('heading', { level: 2 })
        .map((heading) => heading.textContent);
      expect(headings[0]).toBe('Model');
      expect(headings.indexOf('Model')).toBeLessThan(
        headings.indexOf('Instructions (System Prompt)'),
      );
    });

    it('is one control, not a profile select beside a collection select', async () => {
      stubApi();
      mount();
      await screen.findByRole('heading', { name: 'Support Lead' });
      expect(screen.queryByRole('combobox', { name: 'Model collection' })).toBeNull();
      expect(screen.getAllByRole('combobox', { name: 'Model' })).toHaveLength(1);
    });

    /* The picker's value string carries a profile's name, and the agent form
       stores its id: a pick that dropped the id saved as "none", so every
       model chosen here snapped back to Workspace default. */
    it('saves the picked model’s id, not the workspace default', async () => {
      const fetchMock = stubApi(EMPTY_INSIGHTS, [], { ...AGENT, model_profile_id: null, model_profile_name: null });
      mount();
      const trigger = await screen.findByRole('combobox', { name: 'Model' });
      await waitFor(() => expect(trigger).toBeEnabled());
      fireEvent.keyDown(trigger, { key: 'ArrowDown' });
      fireEvent.click(await screen.findByRole('option', { name: /^Claude Sonnet/ }));
      fireEvent.click(screen.getByRole('button', { name: 'Save' }));

      const sent = await patchBody(fetchMock);
      expect(sent.model_profile_id).toBe('mp1');
      expect(sent.model_tier).toBeNull();
    });

    /* An agent runs on its own schedule — there is no step data to read a model
       name out of, so the expression escape must not be offered. */
    it('offers no ƒx escape', async () => {
      stubApi();
      mount();
      await screen.findByRole('heading', { name: 'Support Lead' });
      const trigger = await screen.findByRole('combobox', { name: 'Model' });
      await waitFor(() => expect(trigger).toBeEnabled());
      fireEvent.keyDown(trigger, { key: 'ArrowDown' });
      expect(await screen.findByText('Your models')).toBeInTheDocument();
      expect(screen.queryByText(/Choose model from step data/)).toBeNull();
    });
  });

  it('renders what is attached as rows, from the payload’s own summaries', async () => {
    stubApi();
    mount();
    // Tool rows sit under their MCP server's own collapsed-by-default group
    // header (issue 8 follow-up) — expand it before reading row content.
    fireEvent.click(await screen.findByRole('button', { name: /^Stripe/ }));
    // Named, sourced and risk-badged without fetching the tools catalog.
    expect(await screen.findByText('Issue refunds')).toBeTruthy();
    expect(screen.getByText(/via Stripe/)).toBeTruthy();
    expect(screen.getByText('✋ Approval required')).toBeTruthy();
    expect(screen.getByText('Refunds')).toBeTruthy();
    expect(screen.getByText(/v1 · ✓ safety-checked/)).toBeTruthy();
    // The catalog is behind "+ Add", not spread across the page.
    expect(screen.getByRole('button', { name: /Add tool/ })).toBeTruthy();
    expect(
      screen.getByText('No knowledge bases yet — it answers from instructions and skills only.'),
    ).toBeTruthy();
  });

  it('sizes the config/rail grid with a zero minimum, so a long row cannot push the rail off', async () => {
    // jsdom does not lay out grids, so this guards the declaration rather than
    // the pixels: a bare length track takes its minimum from the item's
    // min-content, and an attachment row's `nowrap` description made a track
    // thousands of pixels wide once already. A later change widened
    // the page cap and capped the editor column instead of the rail, so the
    // extra width goes to the rail's now-flexible track — the editor track
    // keeps `minmax(0, …)`, the fix this test guards.
    //
    // The declaration is a class now, not an inline `gridTemplateColumns`: the
    // page used to carry a private fork of the string precisely because an
    // inline style is unreachable by any breakpoint. Asserting the shared
    // constant is on the element is the stronger check — `detail-layout.test.ts`
    // owns what that constant says, so the two cannot drift.
    stubApi();
    const { container } = mount();
    await screen.findByRole('heading', { name: 'Support Lead' });
    // Not just the first `div.grid` on the page — the sticky hero folds its
    // eyebrow and lede through grid rows, and those come first in the DOM.
    const grid = container.querySelector<HTMLElement>('div.grid.grid-cols-1');
    expect(grid?.className).toBe(DETAIL_GRID);
    expect(DETAIL_GRID).toContain('minmax(0,760px)');
  });

  it('shows the save bar only once something changed, with no version chrome', async () => {
    stubApi();
    mount();
    await screen.findByRole('textbox', { name: 'Instructions' });
    expect(screen.queryByRole('region', { name: 'Unsaved changes' })).toBeNull();

    await editInstructions('Be brief.');
    expect(screen.getByRole('region', { name: 'Unsaved changes' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Save' })).toBeTruthy();
  });

  it('discards edits back to the loaded agent', async () => {
    stubApi();
    mount();
    await editInstructions('Be brief.');
    fireEvent.click(screen.getByRole('button', { name: 'Discard' }));

    expect(instructionsField()).toHaveValue('Help customers.');
    expect(screen.queryByRole('region', { name: 'Unsaved changes' })).toBeNull();
  });

  it('saves changes as a PATCH with the current selection, and toasts', async () => {
    const fetchMock = stubApi();
    mount();
    await editInstructions('Be brief.');
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    const sent = await patchBody(fetchMock);
    expect(sent.instructions).toBe('Be brief.');
    expect(sent.model_profile_id).toBe('mp1');
    expect(sent.persona_id).toBe(''); // none selected -> detach sentinel
    expect(sent.model_tier).toBeNull(); // no tier selected -> routing off
    expect(sent.skill_version_ids).toEqual(['sv1']);
    expect(sent.tool_ids).toEqual(['t1']);
    expect(await screen.findByText('Saved.')).toBeTruthy();
  });

  it('flags a skill whose repository has moved, in the picker where you pin it', async () => {
    stubApi(EMPTY_INSIGHTS, [], AGENT, [
      skill('sv1', 'Refunds', 1),
      {
        ...skill('sv2', 'Escalation etiquette', 2),
        source: {
          kind: 'git',
          repo_url: 'https://github.com/acme/skills',
          repo_ref: '',
          repo_path: '',
          upstream_state: 'update_available',
          last_checked_at: '2026-08-05T10:00:00Z',
        },
      },
    ]);
    mount();
    fireEvent.click(await screen.findByRole('button', { name: /Add skill/ }));
    const picker = within(screen.getByRole('dialog'));

    expect(await picker.findByText(/update available/)).toBeTruthy();
    // The alert is information, not a gate: a clean scan still attaches.
    expect((picker.getByLabelText(/Escalation etiquette/) as HTMLInputElement).disabled).toBe(false);
  });

  it('attaches through the picker and shows the new row before saving', async () => {
    stubApi();
    mount();
    fireEvent.click(await screen.findByRole('button', { name: /Add skill/ }));
    // Scoped to the dialog: the page behind it has a "Remove Refunds" control
    // whose accessible name would otherwise collide with the option's.
    const picker = within(screen.getByRole('dialog'));
    // Already-attached skills are locked, not offered twice.
    const attached = (await picker.findByLabelText(/Refunds/)) as HTMLInputElement;
    expect(attached.disabled).toBe(true);

    fireEvent.click(picker.getByLabelText(/Escalation etiquette/));
    fireEvent.click(picker.getByRole('button', { name: 'Add 1 skill' }));

    // The row is named from the pick itself — no reload needed.
    expect(await screen.findByText('Escalation etiquette')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Save' })).toBeTruthy();
  });

  it('removes an attachment locally, taking effect on save', async () => {
    const fetchMock = stubApi();
    mount();
    fireEvent.click(await screen.findByRole('button', { name: /^Stripe/ }));
    fireEvent.click(await screen.findByRole('button', { name: 'Remove Issue refunds' }));
    expect(screen.queryByText('Issue refunds')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect((await patchBody(fetchMock)).tool_ids).toEqual([]);
  });

  describe('per-tool autonomy switch (hil-gate-triage phase 3)', () => {
    // Same Stripe-grouped tool set as AGENT, plus a read-only tool on the
    // same server — the switch only ever appears on the side-effecting one.
    const GATED_AGENT: Agent = {
      ...AGENT,
      tool_ids: ['t1', 't2'],
      tools: [
        AGENT.tools[0],
        {
          id: 't2',
          name: 'Look up order',
          description: 'Read order details.',
          side_effecting: false,
          review_status: 'approved',
          mcp_server_id: 'm1',
          mcp_server_name: 'Stripe',
          kind: 'mcp_external',
          allow_autonomous: false,
        },
      ],
    };

    it('renders the switch for a gated tool and none at all for a read-only one', async () => {
      stubApi(EMPTY_INSIGHTS, [], GATED_AGENT);
      mount();
      fireEvent.click(await screen.findByRole('button', { name: /^Stripe/ }));
      expect(
        await screen.findByRole('switch', {
          name: 'Let this agent use Issue refunds without asking',
        }),
      ).toBeTruthy();
      expect(
        screen.queryByRole('switch', {
          name: 'Let this agent use Look up order without asking',
        }),
      ).toBeNull();
    });

    it('PATCHes tool_options with the toggled tool granted, on save', async () => {
      const fetchMock = stubApi(EMPTY_INSIGHTS, [], GATED_AGENT);
      mount();
      fireEvent.click(await screen.findByRole('button', { name: /^Stripe/ }));
      fireEvent.click(
        await screen.findByRole('switch', {
          name: 'Let this agent use Issue refunds without asking',
        }),
      );
      fireEvent.click(screen.getByRole('button', { name: 'Save' }));

      const sent = await patchBody(fetchMock);
      expect(sent.tool_options).toEqual({
        t1: { allow_autonomous: true },
        t2: { allow_autonomous: false },
      });
    });
  });

  it('confirms before leaving with unsaved changes', async () => {
    stubApi();
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    mount();
    await editInstructions('Be brief.');

    fireEvent.click(backLink());
    expect(confirm).toHaveBeenCalled();
    expect(screen.queryByText('Agents list')).toBeNull(); // stayed put

    confirm.mockReturnValue(true);
    fireEvent.click(backLink());
    await waitFor(() => expect(screen.getByText('Agents list')).toBeTruthy());
    confirm.mockRestore();
  });

  it('leaves without a prompt when nothing has changed', async () => {
    stubApi();
    const confirm = vi.spyOn(window, 'confirm');
    mount();
    await screen.findByRole('heading', { name: 'Support Lead' });
    fireEvent.click(backLink());
    await waitFor(() => expect(screen.getByText('Agents list')).toBeTruthy());
    expect(confirm).not.toHaveBeenCalled();
    confirm.mockRestore();
  });

  describe('description', () => {
    it('edits the hero description inline, never a modal', async () => {
      const fetchMock = stubApi();
      mount();
      await screen.findByRole('heading', { name: 'Support Lead' });

      fireEvent.click(screen.getByRole('button', { name: /Add a description/ }));
      const field = screen.getByRole('textbox', { name: 'Description' });
      fireEvent.change(field, { target: { value: 'Handles refund requests.' } });
      fireEvent.blur(field);

      expect(screen.getByRole('button', { name: 'Handles refund requests.' })).toBeTruthy();
      fireEvent.click(screen.getByRole('button', { name: 'Save' }));
      expect((await patchBody(fetchMock)).description).toBe('Handles refund requests.');
    });
  });

  describe('insights rail', () => {
    it('shows an empty state rather than zeroes when there are no runs in the window', async () => {
      stubApi(EMPTY_INSIGHTS);
      mount();
      // Both the Activity and Tokens-per-turn widgets are empty.
      expect(await screen.findAllByText('No runs in the last 7 days')).toHaveLength(2);
      expect(screen.getByText('Not used by any workflow yet')).toBeTruthy();
    });

    it('renders measured activity, tokens, model and used-by from the one insights call', async () => {
      stubApi(ACTIVE_INSIGHTS);
      mount();
      // The rail's own "Used by" widget is run-attributed — its
      // count comes from `insights.used_by`, independent of the header's
      // reference-based usage popover (tested separately below).
      expect(await screen.findByText('1 workflow')).toBeTruthy();
      expect(screen.getByText('0.9s')).toBeTruthy(); // avg run time
      expect(screen.getByText('$0.04')).toBeTruthy(); // avg / run
      expect(screen.getByText('2.4k')).toBeTruthy(); // avg tokens in
      expect(screen.getByText('$5.20')).toBeTruthy(); // spend today
      expect(screen.getByText('Support triage')).toBeTruthy();
      expect(screen.getByText('claude-sonnet-4-5')).toBeTruthy();
    });

    it('separates the agent\u2019s own spend from the whole-run figure, and says what it cannot split', async () => {
      stubApi(ACTIVE_INSIGHTS);
      mount();
      // The two figures are different questions, and only the second may be
      // added up across agents — the labels have to keep them apart.
      expect(await screen.findByText('Avg / run (whole run)')).toBeTruthy();
      expect(screen.getByText('Own spend')).toBeTruthy();
      expect(screen.getByText('$38.90')).toBeTruthy();
      // And the runs whose spend predates per-member metering are counted, not
      // quietly folded into the zero side of "own".
      expect(screen.getByText('Not attributable')).toBeTruthy();
      expect(screen.getByText('2 runs')).toBeTruthy();
    });

    it('says nothing about attribution when every run could be split', async () => {
      stubApi({ ...ACTIVE_INSIGHTS, unattributed_runs: 0 });
      mount();
      expect(await screen.findByText('Own spend')).toBeTruthy();
      expect(screen.queryByText('Not attributable')).toBeNull();
    });
  });

  describe('usage popover', () => {
    it('shows the zero-usage copy when no workflow references this agent', async () => {
      stubApi(EMPTY_INSIGHTS, []);
      mount();
      expect(await screen.findByText('Not used by any workflow yet.')).toBeTruthy();
    });

    it('lists referencing workflows in a popover, independent of the insights used-by count', async () => {
      // Deliberately EMPTY_INSIGHTS (zero runs) with non-empty usage: the
      // popover is reference-based, not run-attributed — a crew
      // that references this agent but has never run must still show here.
      stubApi(EMPTY_INSIGHTS, [
        { flow_id: 'f1', name: 'Support triage', flow_type: 'crew', updated_at: '2026-07-29T00:00:00' },
      ]);
      mount();
      const trigger = await screen.findByText(
        'Used by 1 workflow · edits apply everywhere after you save',
      );
      fireEvent.click(trigger);
      expect(await screen.findByRole('link', { name: /Support triage/ })).toHaveAttribute(
        'href',
        '/flows/f1/edit',
      );
    });
  });

  describe('catalog error handling', () => {
    it('surfaces a failed catalog fetch with Retry, without blanking the rest of the page', async () => {
      let skillsCalls = 0;
      const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (init?.method === 'PATCH') return Promise.resolve(body(AGENT));
        if (url.startsWith('/api/agents/a1/insights')) return Promise.resolve(body(EMPTY_INSIGHTS));
        if (url === '/api/agents/a1/usage') return Promise.resolve(body({ items: [] }));
        if (url === '/api/agents/a1') return Promise.resolve(body(AGENT));
        if (url === '/api/skills') {
          skillsCalls += 1;
          if (skillsCalls === 1) return Promise.resolve(body({ code: 'internal', message: 'x' }, 500));
          return Promise.resolve(body({ items: [skill('sv1', 'Refunds', 1)] }));
        }
        return Promise.resolve(body({ items: [], total: 0 }));
      });
      vi.stubGlobal('fetch', fetchMock);
      mount();

      // A down skills catalog must not blank the page — the agent's own
      // name/instructions still render.
      expect(await screen.findByRole('heading', { name: 'Support Lead' })).toBeTruthy();
      expect(await screen.findByText(/Couldn.t load skills/)).toBeTruthy();

      fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
      await waitFor(() => expect(skillsCalls).toBe(2));
      expect(screen.queryByText(/Couldn.t load skills/)).toBeNull();
    });
  });

  /**
   * `AgentConfigSections`' own new wiring from tasks 2.3/2.4 — the two Select
   * "＋ New …" branches, the two picker `footerLeft` create-in-place buttons,
   * and the policy picker's integration. None of the suites above exercise
   * these paths (no fixture attaches a policy or opens a drawer) —
   * evidence gap this closes.
   */
  describe('create-in-place wiring (tasks 2.3/2.4)', () => {
    beforeEach(() => {
      // Radix Select drives itself with pointer capture + scrollIntoView,
      // neither of which jsdom implements — stub them so the dropdown can
      // open (ModelsPage test precedent).
      Element.prototype.hasPointerCapture = () => false;
      Element.prototype.releasePointerCapture = () => {};
      Element.prototype.scrollIntoView = vi.fn();
    });

    /* By role, not by label: phase E gave the Model *section* an
       `aria-labelledby` heading of the same name as its combobox, so a
       label-only lookup now matches two elements. */
    /* Waits for enabled first: the shared model picker disables its trigger
       while the profile list is in flight, so opening it the instant the
       heading renders is a race. */
    const openSelect = async (label: string) => {
      const trigger = await screen.findByRole('combobox', { name: label });
      await waitFor(() => expect(trigger).toBeEnabled());
      fireEvent.pointerDown(trigger, { button: 0, pointerType: 'mouse' });
    };

    /** Every catalog is mutable and reread on GET, so a create's cache
     *  invalidation (`onCreated`'s `invalidateQueries`) has something new to
     *  refetch — the same shape `AgentConfigDrawer.test.tsx`'s `current`
     *  variable uses for the agent itself. */
    function stubCreateInPlaceApi() {
      let personas: Array<Record<string, unknown>> = [];
      let models: Array<Record<string, unknown>> = [
        {
          id: 'mp1',
          name: 'Claude Sonnet',
          provider: 'anthropic',
          model: 'x',
          params: {},
          is_default: true,
          has_credential: true,
          modality: 'chat',
          created_at: '',
          updated_at: '',
        },
      ];
      let knowledgeBases: Array<Record<string, unknown>> = [];
      let mcpServers: Array<Record<string, unknown>> = [];
      const policies = [
        {
          id: 'pol-mandatory',
          name: 'No PII',
          content_md: '',
          enforcement: 'mandatory',
          version: 1,
          created_at: '',
          updated_at: '',
        },
        {
          id: 'pol-advisory',
          name: 'Friendly tone',
          content_md: '',
          enforcement: 'advisory',
          version: 1,
          created_at: '',
          updated_at: '',
        },
      ];

      const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method;

        if (method === 'PATCH') return Promise.resolve(body(AGENT));
        if (url.startsWith('/api/agents/a1/insights')) return Promise.resolve(body(EMPTY_INSIGHTS));
        if (url === '/api/agents/a1') return Promise.resolve(body(AGENT));

        if (method === 'POST' && url === '/api/personas') {
          const created = {
            id: 'persona-new',
            name: 'Warm & concise',
            content_md: 'Be warm.',
            version: 1,
            created_at: '',
            updated_at: '',
          };
          personas = [...personas, created];
          return Promise.resolve(body(created));
        }
        if (url === '/api/personas') return Promise.resolve(body({ items: personas }));

        if (method === 'POST' && url === '/api/models') {
          const created = {
            id: 'mp-new',
            name: 'Fast drafts',
            provider: 'anthropic',
            model: 'claude-sonnet-5',
            params: {},
            is_default: false,
            has_credential: true,
            modality: 'chat',
            created_at: '',
            updated_at: '',
          };
          models = [...models, created];
          return Promise.resolve(body(created));
        }
        if (url === '/api/models') return Promise.resolve(body({ items: models }));

        if (method === 'POST' && url === '/api/knowledge-bases') {
          const created = {
            id: 'kb-new',
            name: 'Handbook',
            description: '',
            embed_profile: '',
            embed_dim: 1536,
            chunk_target_tokens: 400,
            chunk_overlap_pct: 10,
            retriever_mode: 'hybrid',
            retriever_top_k: 5,
            retriever_min_score: null,
            retriever_filters: {},
            vector_store: 'memory',
            backing: 'vector_store',
            document_count: 0,
            chunk_count: 0,
            created_at: '',
            updated_at: '',
          };
          knowledgeBases = [...knowledgeBases, created];
          return Promise.resolve(body(created));
        }
        // One store and one connection, so the drawer's Create can enable.
        if (url.includes('family=vector_stores'))
          return Promise.resolve(
            body({
              items: [
                {
                  name: 'memory',
                  family: 'vector_stores',
                  tier: 'code',
                  declared: true,
                  capabilities: null,
                  plugin: 'test',
                  enabled: true,
                  manifest: {
                    name: 'memory',
                    display_name: 'Team store',
                    description: '',
                    group_label: 'Bring your own',
                    icon: '',
                    badges: [],
                    params: [],
                    credentials: [],
                  },
                },
              ],
            }),
          );
        if (url.includes('/api/vector-store-connections'))
          return Promise.resolve(
            body({ items: [{ id: 'conn-1', name: 'Team connection', provider: 'memory' }] }),
          );
        if (url === '/api/knowledge-bases') return Promise.resolve(body({ items: knowledgeBases }));

        if (method === 'POST' && url === '/api/mcp-servers') {
          const created = {
            id: 'srv-new',
            name: 'CRM tools',
            url: 'https://mcp.example.com/mcp',
            status: 'healthy',
            last_sync_at: null,
            last_error: null,
            tool_count: 1,
            auth_type: 'none',
            credential_id: null,
            created_at: '',
            updated_at: '',
          };
          mcpServers = [...mcpServers, created];
          return Promise.resolve(body(created));
        }
        if (method === 'POST' && url.endsWith('/sync')) {
          return Promise.resolve(body({ created: 1, updated: 0, pending_review: 0, total: 1 }));
        }
        if (url === '/api/mcp-servers') return Promise.resolve(body({ items: mcpServers }));
        if (url.startsWith('/api/tools')) {
          const params = new URLSearchParams(url.split('?')[1] ?? '');
          if (params.get('mcp_server_id') === 'srv-new') {
            return Promise.resolve(
              body({
                items: [
                  {
                    id: 't-new',
                    name: 'Look up orders',
                    description: '',
                    side_effecting: false,
                    review_status: 'approved',
                    mcp_server_id: 'srv-new',
                    mcp_server_name: 'CRM tools',
                    kind: 'mcp_external',
                  },
                ],
                total: 1,
              }),
            );
          }
          return Promise.resolve(body({ items: [], total: 0 }));
        }

        if (url === '/api/policies') return Promise.resolve(body({ items: policies }));
        if (url === '/api/skills') return Promise.resolve(body({ items: [] }));

        return Promise.resolve(body({ items: [], total: 0 }));
      });
      vi.stubGlobal('fetch', fetchMock);
      return fetchMock;
    }

    it('creates a persona from the Voice & rules Select’s "＋ New persona…" item and selects it', async () => {
      stubCreateInPlaceApi();
      mount();
      await screen.findByRole('heading', { name: 'Support Lead' });

      await openSelect('Persona — how it sounds');
      fireEvent.click(await screen.findByRole('option', { name: '＋ New persona…' }));

      const drawer = within(await screen.findByRole('dialog', { name: 'New persona' }));
      fireEvent.change(drawer.getByLabelText('Name'), { target: { value: 'Warm & concise' } });
      fireEvent.change(drawer.getByLabelText('Persona text'), { target: { value: 'Be warm.' } });
      fireEvent.click(drawer.getByRole('button', { name: 'Create persona' }));

      // The drawer closes and the new persona is selected — no navigation,
      // no re-finding it in the dropdown.
      await waitFor(() => expect(screen.queryByRole('dialog', { name: 'New persona' })).toBeNull());
      expect(screen.getByLabelText('Persona — how it sounds')).toHaveTextContent('Warm & concise');
    });

    it('creates a model profile from the Model section’s "＋ New model profile…" item, selects it, and fixes the query-key mismatch', async () => {
      const fetchMock = stubCreateInPlaceApi();
      mount();
      await screen.findByRole('heading', { name: 'Support Lead' });

      await openSelect('Model');
      fireEvent.click(await screen.findByRole('option', { name: '＋ New model profile…' }));

      const drawer = within(await screen.findByRole('dialog', { name: 'New model profile' }));
      fireEvent.change(drawer.getByLabelText('Name'), { target: { value: 'Fast drafts' } });
      fireEvent.change(drawer.getByLabelText('Model'), { target: { value: 'claude-sonnet-5' } });
      fireEvent.click(drawer.getByRole('button', { name: 'Create' }));

      await waitFor(() =>
        expect(screen.queryByRole('dialog', { name: 'New model profile' })).toBeNull(),
      );
      // Selected in the Select the agent page actually reads (['models']),
      // not just created — proves the drawer's dual-invalidation actually
      // reaches this consumer, not only `ModelsPage`'s own key.
      expect(screen.getByRole('combobox', { name: 'Model' })).toHaveTextContent('Fast drafts');

      const post = fetchMock.mock.calls.find(
        ([reqUrl, init]) => String(reqUrl) === '/api/models' && (init as RequestInit)?.method === 'POST',
      );
      expect(post).toBeTruthy();
    });

    it('creates a knowledge base from the picker’s footer link, auto-stages it (never auto-commits), then attaches on Add', async () => {
      stubCreateInPlaceApi();
      mount();
      fireEvent.click(await screen.findByRole('button', { name: /Add knowledge/ }));

      const picker = within(screen.getByRole('dialog', { name: 'Add knowledge bases' }));
      fireEvent.click(picker.getByRole('button', { name: 'Create a new knowledge base' }));

      const drawer = within(await screen.findByRole('dialog', { name: 'New knowledge base' }));
      fireEvent.change(drawer.getByLabelText('Name'), { target: { value: 'Handbook' } });
      fireEvent.click(await drawer.findByRole('button', { name: 'Team connection' }));
      fireEvent.click(drawer.getByRole('button', { name: 'Create' }));

      // Drawer closes on its own; the picker (still open) now stages the new
      // item rather than committing it outright.
      await waitFor(() =>
        expect(screen.queryByRole('dialog', { name: 'New knowledge base' })).toBeNull(),
      );
      expect(await picker.findByRole('button', { name: 'Add 1 knowledge base' })).toBeTruthy();
      expect((await picker.findByLabelText(/Handbook/)) as HTMLInputElement).toBeChecked();

      fireEvent.click(picker.getByRole('button', { name: 'Add 1 knowledge base' }));
      expect(await screen.findByText('Handbook')).toBeTruthy();
      expect(screen.getByRole('button', { name: 'Save' })).toBeTruthy();
    });

    it('connects an MCP server from the tools picker’s footer link and auto-expands its group, without auto-staging a tool', async () => {
      stubCreateInPlaceApi();
      mount();
      fireEvent.click(await screen.findByRole('button', { name: /Add tool/ }));

      const picker = within(screen.getByRole('dialog', { name: 'Add tools' }));
      fireEvent.click(picker.getByRole('button', { name: 'Connect an MCP server' }));

      const drawer = within(await screen.findByRole('dialog', { name: 'Connect an MCP server' }));
      fireEvent.change(drawer.getByLabelText('Name'), { target: { value: 'CRM tools' } });
      fireEvent.change(drawer.getByLabelText('Server URL'), {
        target: { value: 'https://mcp.example.com/mcp' },
      });
      fireEvent.click(drawer.getByRole('button', { name: 'Connect & sync' }));

      // The drawer auto-closes once sync succeeds (no OAuth here) — back at
      // the still-open picker, the new server's group is auto-expanded.
      await waitFor(() =>
        expect(screen.queryByRole('dialog', { name: 'Connect an MCP server' })).toBeNull(),
      );
      expect(await picker.findByRole('button', { name: /CRM tools/, expanded: true })).toBeTruthy();
      const tool = (await picker.findByLabelText(/Look up orders/)) as HTMLInputElement;
      // Connecting a server offers no single obvious tool to pre-check —
      // unlike the KB case above, nothing is staged automatically.
      expect(tool.checked).toBe(false);
      expect(picker.getByRole('button', { name: 'Add tools' })).toBeDisabled();
    });

    it('attaches an advisory policy through the picker, leaving the mandatory list untouched', async () => {
      stubCreateInPlaceApi();
      mount();
      await screen.findByText('No PII'); // mandatory policy, always shown
      expect(screen.getByText('No optional policies attached.')).toBeTruthy();

      fireEvent.click(screen.getByRole('button', { name: /Add policy/ }));
      const picker = within(screen.getByRole('dialog', { name: 'Add policies' }));
      fireEvent.click(await picker.findByLabelText(/Friendly tone/));
      // Mandatory policies are never offered in the advisory picker.
      expect(picker.queryByText('No PII')).toBeNull();
      fireEvent.click(picker.getByRole('button', { name: 'Add 1 policy' }));

      expect(await screen.findByText('Friendly tone')).toBeTruthy();
      expect(screen.getByText('No PII')).toBeTruthy(); // still applied, unaffected
      expect(screen.getByRole('button', { name: 'Save' })).toBeTruthy();
    });

    // "Add policy — 0 available" was an unexplained dead
    // end when the workspace has no optional policies at all yet.
    it('explains where optional policies come from when none exist yet', async () => {
      stubApi();
      mount();
      await screen.findByText('No optional policies attached.');
      expect(screen.getByText(/Optional \(advisory\) policies are written in/)).toBeTruthy();
      expect(screen.getByRole('link', { name: 'Trust' })).toHaveAttribute('href', '/trust');
    });
  });
});
