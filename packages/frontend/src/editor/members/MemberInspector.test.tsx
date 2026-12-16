import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';
import { FACET_FLASH_CLASS, MEMBER_FACET_ANCHORS } from '../steppanel/inspector-focus';
import type { MemberFacet } from './member-readthrough';
import { MemberInspector } from './MemberInspector';
import type { MemberRecord, SyntheticMemberNode } from './members-projection';

// Shaped like the real payload: an attached row reads `kind` / `review_status` /
// `description`, not just the name, so a thinner fixture would be testing a row
// the server can never send.
const TOOLS = [
  {
    id: 't-alpha',
    name: 'Order lookup',
    description: 'Look up an order by id.',
    kind: 'native',
    review_status: 'approved',
    side_effecting: false,
  },
  {
    id: 't-beta',
    name: 'Issue refund',
    description: 'Refund a customer.',
    kind: 'native',
    review_status: 'approved',
    side_effecting: true,
  },
];
const SKILLS = [
  { skill_version_id: 'sv-1', name: 'Tone', version: 2, scan_status: 'clean' },
  { skill_version_id: 'sv-2', name: 'Risky', version: 1, scan_status: 'quarantined' },
];
const PERSONAS = [{ id: 'pe-1', name: 'Friendly' }];
const POLICIES = [
  { id: 'po-1', name: 'Refund limits', enforcement: 'advisory' },
  { id: 'po-2', name: 'PII handling', enforcement: 'mandatory' },
];
const AGENTS = [{ id: 'ag-1', name: 'Billing Specialist' }];
/* The base agent itself (`GET /api/agents/ag-1`), so inherited cards can show
   what they inherit rather than describe it. */
const BASE_AGENT = {
  id: 'ag-1',
  name: 'Billing Specialist',
  description: null,
  version: 3,
  instructions: 'You handle billing.',
  model_profile_id: 'mp-1',
  model_profile_name: 'prod sonnet',
  persona_id: null,
  persona_name: null,
  policy_ids: [],
  allow_general_subagents: false,
  memory_mode: 'none',
  model_tier: null,
  skill_version_ids: [],
  tool_ids: ['t-alpha'],
  knowledge_base_ids: [],
  builtin_tools: [{ id: 'web_fetch', allow_autonomous: false }],
  tools: [TOOLS[0]],
  skills: [],
  knowledge: [],
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
};

/** The card titled `title` — `StepCard` titles are spans, not headings. */
/** A card, or one of the agent card's section rows (a `<details>`). */
function card(title: string): HTMLElement {
  const label = screen
    .getAllByText(title)
    .find((element) => element.tagName === 'SPAN' && element.closest('section, details'));
  if (!label) throw new Error(`no card titled ${title}`);
  return label.closest<HTMLElement>('section, details')!;
}

function memberNode(member: MemberRecord): SyntheticMemberNode {
  return {
    id: 'member:agent_1:0',
    agentNodeId: 'agent_1',
    index: 0,
    position: { x: 0, y: 0 },
    name: String(member.name ?? ''),
    description: '',
    toolCount: 0,
    skillCount: 0,
    member,
  };
}

function setup(
  member: MemberRecord,
  focusFacet?: { facet: MemberFacet; nonce: number },
  extra: { onTest?: () => void; onClose?: () => void } = {},
) {
  // Every member is based on an agent; the inspector edits nothing else.
  if (!('agent_id' in member)) member = { agent_id: 'ag-1', ...member };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const json = (body: unknown) =>
    Promise.resolve(
      new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      // Save as new agent.
      if (url.includes('/api/agents/ag-1/derive') && init?.method === 'POST') {
        const sent = JSON.parse(String(init.body)) as { name: string };
        return json({ ...BASE_AGENT, id: 'ag-new', name: sent.name, version: 1 });
      }
      if (url.includes('/api/tools')) {
        // Honour `?ids=` the way the server does — a bulk-get that returned the
        // whole catalog would hide exactly the bug this refactor was fixing.
        const ids = new URL(url, 'http://x').searchParams.getAll('ids');
        const items = ids.length ? TOOLS.filter((tool) => ids.includes(tool.id)) : TOOLS;
        return json({ items, total: items.length });
      }
      if (url.includes('/api/skills')) return json({ items: SKILLS });
      if (url.includes('/api/personas')) return json({ items: PERSONAS });
      if (url.includes('/api/policies')) return json({ items: POLICIES });
      /* v1's brief differs from today's (v3); v2's does not. */
      if (url.includes('/api/agents/ag-1/versions/1'))
        return json({ ...BASE_AGENT, agent_id: 'ag-1', version: 1, instructions: 'Old brief.' });
      if (url.includes('/api/agents/ag-1/versions/2'))
        return json({ ...BASE_AGENT, agent_id: 'ag-1', version: 2 });
      if (url.includes('/api/agents/ag-1')) return json(BASE_AGENT);
      if (url.includes('/api/agents')) return json({ items: AGENTS });
      return json({ items: [] });
  });
  vi.stubGlobal('fetch', fetchMock);
  const onCommitPatch = vi.fn();
  const { rerender } = render(
    <QueryClientProvider client={client}>
      <ToastProvider>
      <MemoryRouter>
      <MemberInspector
        member={memberNode(member)}
        onInput={vi.fn()}
        onChange={vi.fn()}
        onCommit={vi.fn()}
        onCommitPatch={onCommitPatch}
        onRemove={vi.fn()}
        onTest={extra.onTest}
        onClose={extra.onClose}
        focusFacet={focusFacet}
      />
      </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
  return { onCommitPatch, fetchMock, rerender: (next: { facet: MemberFacet; nonce: number }) =>
    rerender(
      <QueryClientProvider client={client}>
        <ToastProvider>
        <MemoryRouter>
        <MemberInspector
          member={memberNode(member)}
          onInput={vi.fn()}
          onChange={vi.fn()}
          onCommit={vi.fn()}
          onCommitPatch={onCommitPatch}
          onRemove={vi.fn()}
          focusFacet={next}
        />
        </MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>,
    ) };
}

describe('MemberInspector capability pickers (CW-MC 1.3)', () => {
  it('lists only the tools the member has, and the whole skills catalog', async () => {
    setup({ name: 'Researcher', tool_ids: ['t-alpha'], skills: ['sv-1'] });

    // The tools section shows what this member HAS. The catalog is
    // behind "Add tool" and lives on the server — the browser never holds it.
    expect(await screen.findByRole('button', { name: 'Remove Order lookup' })).toBeInTheDocument();
    expect(screen.queryByText('Issue refund')).not.toBeInTheDocument();
    /* Skills read the same way. They were a checkbox column of the whole
       catalog — the defect, still standing in the one section nobody had
       come back to — and are now attached rows with the catalog behind
       "Add skill", exactly like tools and exactly like the agent editor. */
    expect(await screen.findByRole('button', { name: 'Remove Tone' })).toBeInTheDocument();
    expect(screen.queryByText('Risky')).not.toBeInTheDocument();
  });

  it('badges an attached side-effecting tool as needing approval', async () => {
    setup({ name: 'Researcher', tool_ids: ['t-beta'] });
    expect(await screen.findByText('✋ Approval required')).toBeInTheDocument();
  });

  it('does not fetch the tool catalog for a picker-managed member', async () => {
    const { fetchMock } = setup({ name: 'Researcher', tool_ids: ['t-alpha'] });
    await screen.findByRole('button', { name: 'Remove Order lookup' });

    // The regression guard for the whole point of this hook: every /api/tools
    // call must name the ids it wants. An unqualified one is the 618-row fetch.
    const toolCalls = fetchMock.mock.calls
      .map(([input]) => String(input))
      .filter((url) => url.includes('/api/tools'));
    expect(toolCalls.length).toBeGreaterThan(0);
    for (const url of toolCalls) expect(url).toContain('ids=');
  });

  it('commits every staged pick in one patch — one undo step', async () => {
    const { onCommitPatch } = setup({ name: 'Researcher', tool_ids: ['t-alpha'] });

    fireEvent.click(await screen.findByRole('button', { name: 'Add tool' }));
    const picker = await screen.findByRole('dialog', { name: 'Add tools' });
    fireEvent.click(await within(picker).findByRole('button', { name: /Built-in/ }));
    fireEvent.click(await within(picker).findByRole('checkbox', { name: /Issue refund/ }));
    fireEvent.click(within(picker).getByRole('button', { name: 'Add 1 tool' }));

    expect(onCommitPatch).toHaveBeenCalledTimes(1);
    expect(onCommitPatch).toHaveBeenCalledWith({ tool_ids: ['t-alpha', 't-beta'] });
  });

  /* Removing the last one says "none" in the keys the runtime reads as none:
     an empty `tool_ids` alone would hand the field back. */
  it('removing a row removes the id', async () => {
    const { onCommitPatch } = setup({ name: 'Researcher', tool_ids: ['t-alpha'] });

    fireEvent.click(await screen.findByRole('button', { name: 'Remove Order lookup' }));
    expect(onCommitPatch).toHaveBeenCalledWith({ tool_ids: [], tools: [] });
  });

  it('commits a skill pick as one patch, appended to what is there', async () => {
    const { onCommitPatch } = setup({ name: 'Researcher', skills: ['sv-9'] });

    fireEvent.click(await screen.findByRole('button', { name: 'Add skill' }));
    const picker = within(await screen.findByRole('dialog'));
    fireEvent.click(await picker.findByLabelText(/Tone/));
    fireEvent.click(picker.getByRole('button', { name: 'Add 1 skill' }));

    expect(onCommitPatch).toHaveBeenCalledTimes(1);
    expect(onCommitPatch).toHaveBeenCalledWith({ skills: ['sv-9', 'sv-1'] });
  });

  it('removing a skill row removes the id', async () => {
    const { onCommitPatch } = setup({ name: 'Researcher', skills: ['sv-1'] });
    fireEvent.click(await screen.findByRole('button', { name: 'Remove Tone' }));
    expect(onCommitPatch).toHaveBeenCalledWith({ skills: [] });
  });

  /* Survives the move to the picker: the gate is now `disabledReason`, which
     also says WHY, where the checkbox could only be greyed out. */
  it('leaves a quarantined skill unattachable', async () => {
    setup({ name: 'Researcher', skills: [] });
    fireEvent.click(await screen.findByRole('button', { name: 'Add skill' }));
    const picker = within(await screen.findByRole('dialog'));
    expect((await picker.findByLabelText(/Risky/)) as HTMLInputElement).toBeDisabled();
  });
});

describe('MemberInspector legacy tools', () => {
  const LEGACY: MemberRecord = {
    name: 'Old hand',
    tools: [{ id: 't-alpha', type: 'http' }, { id: 't-deleted', type: 'http' }],
  };

  it('shows the JSON-managed note and offers no editing rather than migrating', async () => {
    setup(LEGACY);

    expect(await screen.findByText('These tools are managed as JSON.')).toBeInTheDocument();
    // The row is there — it shows what the member actually has — but read-only:
    // no remove control and no way to add, since the JSON is the source of truth
    // until the user explicitly switches.
    expect(await screen.findByText('Order lookup')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Remove Order lookup' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Add tool' })).not.toBeInTheDocument();
  });

  it('is honest about what the switch will drop, and only switches on confirm', async () => {
    const { onCommitPatch } = setup(LEGACY);

    fireEvent.click(await screen.findByRole('button', { name: 'Switch to picker-managed tools' }));
    expect(
      screen.getByText(/1 of them is no longer in your workspace and will be dropped/),
    ).toBeInTheDocument();
    expect(onCommitPatch).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Switch' }));
    expect(onCommitPatch).toHaveBeenCalledWith({ tool_ids: ['t-alpha'], tools: [] });
  });

  it('cancelling the switch leaves the JSON untouched', async () => {
    const { onCommitPatch } = setup(LEGACY);

    fireEvent.click(await screen.findByRole('button', { name: 'Switch to picker-managed tools' }));
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(onCommitPatch).not.toHaveBeenCalled();
    expect(
      screen.getByRole('button', { name: 'Switch to picker-managed tools' }),
    ).toBeInTheDocument();
  });

  it('a picker-managed member gets no legacy affordance', async () => {
    setup({ name: 'Modern', tool_ids: ['t-alpha'], tools: [{ id: 't-old' }] });

    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Remove Order lookup' })).toBeEnabled(),
    );
    expect(screen.queryByText('These tools are managed as JSON.')).not.toBeInTheDocument();
  });
});

describe('MemberInspector agent reference (CW-MC 2.2)', () => {
  /* Every member is based on an agent. Only a hand-edited flow can hold
     one without, and then there is nothing to configure until one is picked. */
  it('asks for an agent, and offers nothing else, when a member has none', async () => {
    setup({ name: 'Researcher', agent_id: '' });
    expect(await screen.findByRole('combobox', { name: 'Based on agent' })).toBeInTheDocument();
    expect(
      screen.getByText('Every member is based on an agent. Pick one, or create one.'),
    ).toBeInTheDocument();
    expect(screen.queryByText('Instructions')).not.toBeInTheDocument();
    expect(screen.queryByText('Tools')).not.toBeInTheDocument();
  });

  /* The member is a crew-local instance of a shared definition, and the
     copy has to make the blast radius of an edit obvious. */
  it('names the agent it is based on and scopes edits to this crew', async () => {
    setup({ name: 'Billing', agent_id: 'ag-1' });
    expect(await screen.findByText(/Follows Billing Specialist/)).toBeInTheDocument();
    expect(screen.getByText('Edit Billing Specialist')).toBeInTheDocument();
  });
});

describe('MemberInspector persona and policies (CW-MC 2.3)', () => {
  it('shows an attached policy as a row, not a catalog checkbox', async () => {
    setup({ name: 'Researcher', policy_ids: ['po-1'] });
    expect(await screen.findByRole('button', { name: 'Remove Refund limits' })).toBeInTheDocument();
  });

  it('commits a policy pick as one patch', async () => {
    const { onCommitPatch } = setup({ name: 'Researcher' });
    fireEvent.click(await screen.findByRole('button', { name: 'Add policy' }));
    const picker = within(await screen.findByRole('dialog'));
    fireEvent.click(await picker.findByLabelText(/Refund limits/));
    fireEvent.click(picker.getByRole('button', { name: 'Add 1 policy' }));
    expect(onCommitPatch).toHaveBeenCalledWith({ policy_ids: ['po-1'] });
  });

  /* Mandatory policies bind every member with no opt-out, so a control
     that appeared to turn one off would be a lie. It is now reported rather
     than offered — the agent editor's treatment, and the same one word. */
  it('reports a mandatory policy as always applied, and never offers it', async () => {
    setup({ name: 'Researcher' });
    expect(await screen.findByText('Always applied')).toBeInTheDocument();
    expect(screen.getByText('PII handling')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Add policy' }));
    const picker = within(await screen.findByRole('dialog'));
    await picker.findByLabelText(/Refund limits/);
    expect(picker.queryByLabelText(/PII handling/)).not.toBeInTheDocument();
  });

  /* Policies are the one facet that never overrides. `_merge_policies`
     concatenates the crew's, the base agent's, the member's own and every
     mandatory one, so this list must not read as the whole set. */
  it('says policies stack rather than replace', async () => {
    setup({ name: 'Researcher', agent_id: 'ag-1' });
    const note = await screen.findByText(/Policies stack/);
    await waitFor(() => expect(note.textContent).toContain('Billing Specialist'));
  });

  it('offers the persona catalog with an explicit no-persona option', async () => {
    setup({ name: 'Researcher', persona: '' });
    expect(
      await screen.findByRole('combobox', { name: 'Persona for this member' }),
    ).toBeInTheDocument();
  });
});

describe('MemberInspector facet focus (CW-MC 3.3)', () => {
  beforeEach(() => {
    // Spied so the tests below can assert it is *never* reached: a facet tile
    // scrolls the inspector's own body, and `scrollIntoView` would scroll
    // every scrollable ancestor with it — including the `overflow-hidden`
    // editor grid, which is what slid the whole editor sideways.
    Element.prototype.scrollIntoView = vi.fn();
  });

  it('renders an anchor for every facet a capability tile can point at', async () => {
    setup({ name: 'Researcher' });
    await screen.findByText('1 from Billing Specialist');

    // The strip's tiles are useless if these ids are absent — the class of
    // "component tested, never mounted" gap that bit batches 2 and 4.
    for (const id of Object.values(MEMBER_FACET_ANCHORS)) {
      expect(document.getElementById(id)).not.toBeNull();
    }
  });

  it('scrolls to and flashes the facet a tile named', async () => {
    setup({ name: 'Researcher' }, { facet: 'skills', nonce: 1 });
    await screen.findByText('1 from Billing Specialist');

    const skills = document.getElementById(MEMBER_FACET_ANCHORS.skills)!;
    expect(skills.classList.contains(FACET_FLASH_CLASS)).toBe(true);
    // The panel body is what scrolls. jsdom has no layout, so the observable
    // half is the flash above and the prohibition below.
    expect(skills.closest('.overflow-y-auto')).not.toBeNull();
    expect(skills.scrollIntoView).not.toHaveBeenCalled();
  });

  it('re-focuses when the same tile is clicked again (the nonce, not the facet)', async () => {
    const { rerender } = setup({ name: 'Researcher' }, { facet: 'tools', nonce: 1 });
    await screen.findByText('1 from Billing Specialist');

    const tools = document.getElementById(MEMBER_FACET_ANCHORS.tools)!;
    // Strip the flash the first activation left, so what comes back can only
    // have come from the second one. The nonce is the whole mechanism here:
    // `facet` is unchanged, so nothing else in the props has moved.
    tools.classList.remove(FACET_FLASH_CLASS);

    rerender({ facet: 'tools', nonce: 2 });
    expect(tools.classList.contains(FACET_FLASH_CLASS)).toBe(true);
  });

  it('does nothing until a tile asks', async () => {
    setup({ name: 'Researcher' });
    await screen.findByText('1 from Billing Specialist');

    const tools = document.getElementById(MEMBER_FACET_ANCHORS.tools)!;
    expect(tools.classList.contains(FACET_FLASH_CLASS)).toBe(false);
  });
});

describe('MemberInspector panel frame', () => {
  it('names the member in the identity band, above the scroll', async () => {
    setup({ name: 'Researcher' });
    await screen.findByText('1 from Billing Specialist');

    // The band is a header, not the first row of the body: it says what you
    // are looking at whether or not the tools list has been scrolled past.
    const band = screen.getByText('Member · Researcher').closest('header');
    expect(band).not.toBeNull();
    expect(
      within(band!).getByText('Crew member · a delegate the lead can hand work to'),
    ).toBeInTheDocument();
  });

  it('falls back to the canvas tile’s own words for a member with no name', async () => {
    setup({ name: '' });
    // The same string `MemberNode` prints under an unnamed tile, so the panel
    // and the thing that was clicked agree.
    expect(await screen.findByText('Member · Unnamed member')).toBeInTheDocument();
  });

  it('closes only where the caller can give the track back', async () => {
    const onClose = vi.fn();
    setup({ name: 'Researcher' }, undefined, { onClose });
    fireEvent.click(await screen.findByRole('button', { name: 'Close the member panel' }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('offers no close affordance when there is nothing to close to', async () => {
    setup({ name: 'Researcher' });
    await screen.findByText('1 from Billing Specialist');
    expect(screen.queryByRole('button', { name: 'Close the member panel' })).not.toBeInTheDocument();
  });

  it('keeps the remove verb in the footer, still behind a confirm', async () => {
    const onRemove = vi.fn();
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <MemberInspector
            member={memberNode({ name: 'Researcher' })}
            onInput={vi.fn()}
            onChange={vi.fn()}
            onCommit={vi.fn()}
            onRemove={onRemove}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const footer = screen.getByRole('button', { name: 'Remove member' }).closest('footer');
    expect(footer).not.toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Remove member' }));
    expect(onRemove).not.toHaveBeenCalled();
    expect(screen.getByText('Remove this member from the crew?')).toBeInTheDocument();
    fireEvent.click(within(footer!).getByRole('button', { name: 'Remove member' }));
    expect(onRemove).toHaveBeenCalledTimes(1);
  });
});

describe('MemberInspector "Test this member"', () => {
  it('asks the caller to focus the crew chat', async () => {
    const onTest = vi.fn();
    setup({ name: 'Researcher' }, undefined, { onTest });
    fireEvent.click(await screen.findByRole('button', { name: 'Test this member' }));
    expect(onTest).toHaveBeenCalledTimes(1);
  });

  /* Deferred #3: there is no per-member run route, and the button must not
     imply one. The honest version says what it actually does, in the title. */
  it('says in words that the crew is what runs, not the member', async () => {
    setup({ name: 'Researcher' }, undefined, { onTest: vi.fn() });
    const button = await screen.findByRole('button', { name: 'Test this member' });
    expect(button.getAttribute('title')).toContain("crew's test chat");
    expect(button.getAttribute('title')).toContain('Researcher');
  });

  it('carries no test verb where there is no chat to focus', async () => {
    setup({ name: 'Researcher' });
    await screen.findByText('1 from Billing Specialist');
    expect(screen.queryByRole('button', { name: 'Test this member' })).not.toBeInTheDocument();
  });
});

/* The panel used to describe the runtime in words that were, in two
   places, false — and the fix is only worth anything if it stays true, so each
   test below names the harness rule it is standing in for. */
describe('MemberInspector inheritance', () => {
  const settings = () => screen.getByRole('group', { name: /^How this crew uses/ });
  const radio = (name: 'Use base' | 'Override') =>
    within(settings()).getByRole('button', { name });
  const sectionSwitch = (title: string) =>
    screen.queryByRole('group', { name: new RegExp(`^${title}:`) });
  const mode = (title: string, label: 'Use base' | 'Override') =>
    within(sectionSwitch(title)!).getByRole('button', { name: label });

  it('starts on Use base: everything read-only, no section switches', async () => {
    setup({ name: 'Billing', agent_id: 'ag-1' });
    await screen.findByText('1 from Billing Specialist');
    expect(radio('Use base')).toHaveAttribute('aria-pressed', 'true');
    expect(radio('Override')).toHaveAttribute('aria-pressed', 'false');
    for (const title of ['Instructions', 'Model', 'Built-in tools', 'Tools', 'Skills']) {
      expect(sectionSwitch(title)).not.toBeInTheDocument();
    }
    expect(within(card('Instructions')).queryByRole('textbox')).not.toBeInTheDocument();
    expect(within(card('Model')).queryByRole('combobox')).not.toBeInTheDocument();
  });

  /* `_resolve_member_tool_ids` skips a member whose `tool_ids` is EMPTY, so the
     inherited tools survive. "Nothing attached" over that was wrong about what
     the run would bind — the lie this task was opened for. */
  it('shows the inherited tools, never "nothing attached", and read-only', async () => {
    setup({ name: 'Billing', agent_id: 'ag-1' });
    expect(await screen.findByText('1 from Billing Specialist')).toBeInTheDocument();
    const tools = card('Tools');
    expect(within(tools).getByText('Order lookup')).toBeInTheDocument();
    expect(within(tools).queryByText('Nothing attached')).not.toBeInTheDocument();
    expect(within(tools).queryByRole('button', { name: 'Add tool' })).not.toBeInTheDocument();
    // Policies keep it, and correctly: that list really can be empty.
    expect(screen.getByText('Nothing attached')).toBeInTheDocument();
  });

  it('Override shows the section switches, all on Use base, and writes nothing', async () => {
    const { onCommitPatch } = setup({ name: 'Billing', agent_id: 'ag-1' });
    await screen.findByText('1 from Billing Specialist');
    fireEvent.click(radio('Override'));
    expect(radio('Override')).toHaveAttribute('aria-pressed', 'true');
    for (const title of ['Instructions', 'Model', 'Built-in tools', 'Tools', 'Skills']) {
      expect(mode(title, 'Use base')).toHaveAttribute('aria-pressed', 'true');
    }
    expect(onCommitPatch).not.toHaveBeenCalled();
  });

  it('goes back to Use base at once when nothing was overridden', async () => {
    setup({ name: 'Billing', agent_id: 'ag-1' });
    await screen.findByText('1 from Billing Specialist');
    fireEvent.click(radio('Override'));
    fireEvent.click(radio('Use base'));
    expect(radio('Use base')).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByText(/^Go back to/)).not.toBeInTheDocument();
    expect(sectionSwitch('Instructions')).not.toBeInTheDocument();
  });

  /* Each Override starts from the agent's value, and records the agent
     version it started from. */
  it("overrides a section from the agent's value, stamping its version", async () => {
    const { onCommitPatch } = setup({ name: 'Billing', agent_id: 'ag-1' });
    await screen.findByText('1 from Billing Specialist');
    fireEvent.click(radio('Override'));
    fireEvent.click(mode('Tools', 'Override'));
    expect(onCommitPatch).toHaveBeenCalledWith({
      tool_ids: ['t-alpha'],
      override_base_versions: { tools: 3 },
    });
    fireEvent.click(mode('Instructions', 'Override'));
    expect(onCommitPatch).toHaveBeenCalledWith({
      instructions: 'You handle billing.',
      override_base_versions: { instructions: 3 },
    });
    fireEvent.click(mode('Model', 'Override'));
    expect(onCommitPatch).toHaveBeenCalledWith({
      model_profile: 'prod sonnet',
      override_base_versions: { model: 3 },
    });
  });

  it('shows the agent’s built-ins read-only, and overrides from them', async () => {
    const { onCommitPatch } = setup({ name: 'Billing', agent_id: 'ag-1' });
    await screen.findByText('1 from Billing Specialist');
    expect(await screen.findByRole('switch', { name: /Check the date and time/ })).toBeDisabled();
    fireEvent.click(radio('Override'));
    fireEvent.click(mode('Built-in tools', 'Override'));
    expect(onCommitPatch).toHaveBeenCalledWith({
      builtin_tools: [{ id: 'web_fetch', allow_autonomous: false }],
      override_base_versions: { builtin_tools: 3 },
    });
  });

  it('opens on Override when a section is overridden, and hands one back', async () => {
    const { onCommitPatch } = setup({
      name: 'Billing',
      agent_id: 'ag-1',
      instructions: 'Only handle refunds.',
      override_base_versions: { instructions: 3 },
    });
    await screen.findByDisplayValue('Only handle refunds.');
    expect(radio('Override')).toHaveAttribute('aria-pressed', 'true');
    expect(mode('Instructions', 'Override')).toHaveAttribute('aria-pressed', 'true');

    fireEvent.click(mode('Instructions', 'Use base'));
    // `undefined` is a DELETE (see `applyMemberEdit`): the runtime decides
    // inheritance on key presence, so writing '' here would be the opposite of
    // what the button says. The starting version goes with it.
    expect(onCommitPatch).toHaveBeenCalledWith({
      instructions: undefined,
      override_base_versions: undefined,
    });
  });

  it('asks before Use base discards overrides, then resets all in one patch', async () => {
    const { onCommitPatch } = setup({
      name: 'Billing',
      agent_id: 'ag-1',
      instructions: 'Only handle refunds.',
    });
    await screen.findByDisplayValue('Only handle refunds.');
    fireEvent.click(radio('Use base'));
    expect(onCommitPatch).not.toHaveBeenCalled();
    expect(screen.getByText('Go back to Billing Specialist?')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Keep changes' }));
    expect(screen.queryByText('Go back to Billing Specialist?')).not.toBeInTheDocument();
    expect(onCommitPatch).not.toHaveBeenCalled();

    fireEvent.click(radio('Use base'));
    fireEvent.click(screen.getByRole('button', { name: 'Discard changes and use base' }));
    expect(onCommitPatch).toHaveBeenCalledTimes(1);
    expect(onCommitPatch).toHaveBeenCalledWith({
      instructions: undefined,
      model_profile: undefined,
      model_tier: undefined,
      tool_ids: undefined,
      tools: undefined,
      skills: undefined,
      persona_id: undefined,
      persona: undefined,
      builtin_tools: undefined,
      override_base_versions: undefined,
    });
  });

  it('offers Save as new agent only when something is overridden', async () => {
    setup({ name: 'Billing', agent_id: 'ag-1' });
    await screen.findByRole('link', { name: 'Edit Billing Specialist' });
    expect(screen.queryByRole('button', { name: 'Save as new agent' })).toBeNull();
  });

  it('saves the changes as an agent and repoints the member in one patch', async () => {
    const record = {
      name: 'Billing',
      agent_id: 'ag-1',
      instructions: 'Only handle refunds.',
      policy_ids: ['po-1'],
      override_base_versions: { instructions: 3 },
    };
    const { onCommitPatch, fetchMock } = setup(record);
    // The default name is the base's, so wait for it to load.
    await screen.findByText(/follow Billing Specialist/);
    fireEvent.click(await screen.findByRole('button', { name: 'Save as new agent' }));
    const input = await screen.findByLabelText('Name');
    expect(input).toHaveValue('Billing Specialist (copy)');
    fireEvent.change(input, { target: { value: 'Refunds specialist' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(onCommitPatch).toHaveBeenCalledTimes(1));
    const derive = fetchMock.mock.calls.find(([url]) => String(url).includes('/derive'));
    expect(JSON.parse(String(derive![1]!.body))).toEqual({ name: 'Refunds specialist', overrides: record });
    const patch = onCommitPatch.mock.calls[0]![0] as Record<string, unknown>;
    expect(patch.agent_id).toBe('ag-new');
    // Every override key goes, policies included: the new agent holds them.
    for (const key of ['instructions', 'policy_ids', 'tool_ids', 'skills', 'override_base_versions']) {
      expect(key in patch && patch[key] === undefined).toBe(true);
    }
    expect(await screen.findByText(/Saved as Refunds specialist/)).toBeInTheDocument();
  });

  it('⋯ Change agent… brings the Based on picker into focus', async () => {
    setup({ name: 'Billing', agent_id: 'ag-1' });
    await screen.findByRole('link', { name: 'Edit Billing Specialist' });
    fireEvent.pointerDown(screen.getByRole('button', { name: 'More actions for this member' }), {
      button: 0,
      pointerType: 'mouse',
    });
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Change agent…' }));
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole('combobox', { name: 'Based on agent' })),
    );
  });

  it("compares an overridden brief with the agent's", async () => {
    setup({ name: 'Billing', agent_id: 'ag-1', instructions: 'Only handle refunds.' });
    await screen.findByDisplayValue('Only handle refunds.');
    expect(screen.queryByText('You handle billing.')).not.toBeInTheDocument();
    fireEvent.click(await screen.findByRole('button', { name: 'Compare with Billing Specialist' }));
    expect(screen.getByText('You handle billing.')).toBeInTheDocument();
  });

  it('says when the agent changed an overridden section since', async () => {
    const { onCommitPatch } = setup({
      name: 'Billing',
      agent_id: 'ag-1',
      instructions: 'Only handle refunds.',
      override_base_versions: { instructions: 1 },
    });
    expect(
      await screen.findByText(
        "Billing Specialist's brief changed after you overrode it (v1 → v3).",
      ),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Keep mine' }));
    expect(onCommitPatch).toHaveBeenCalledWith({ override_base_versions: { instructions: 3 } });
  });

  it('stays quiet when the agent changed other fields only', async () => {
    setup({
      name: 'Billing',
      agent_id: 'ag-1',
      instructions: 'Only handle refunds.',
      override_base_versions: { instructions: 2 },
    });
    await screen.findByDisplayValue('Only handle refunds.');
    await waitFor(() =>
      expect(screen.queryByText(/changed after you overrode it/)).not.toBeInTheDocument(),
    );
  });
});

/* The member drawer's header carries the step panel's controls. */
describe('MemberInspector header controls', () => {
  function renderWith(history?: {
    canUndo: boolean;
    canRedo: boolean;
    onUndo: () => void;
    onRedo: () => void;
  }) {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation(() =>
        Promise.resolve(
          new Response(JSON.stringify({ items: [] }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        ),
      ),
    );
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <MemberInspector
            member={memberNode({ name: 'Researcher' })}
            onInput={vi.fn()}
            onChange={vi.fn()}
            onCommit={vi.fn()}
            onRemove={vi.fn()}
            history={history}
            inWorkbench
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }

  it('undoes and redoes through the canvas history', () => {
    const onUndo = vi.fn();
    renderWith({ canUndo: true, canRedo: false, onUndo, onRedo: vi.fn() });
    fireEvent.click(screen.getByRole('button', { name: 'Undo change' }));
    expect(onUndo).toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Redo change' })).toBeDisabled();
  });

  it('links to the docs and keeps Remove behind the footer confirm', async () => {
    renderWith();
    expect(screen.getByRole('link', { name: 'Read about crew members' })).toBeInTheDocument();
    fireEvent.pointerDown(screen.getByRole('button', { name: 'More actions for this member' }), {
      button: 0,
      pointerType: 'mouse',
    });
    expect(screen.getByRole('menuitem', { name: /Copy member name/ })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('menuitem', { name: /Remove member/ }));
    expect(await screen.findByText('Remove this member from the crew?')).toBeInTheDocument();
  });
});
