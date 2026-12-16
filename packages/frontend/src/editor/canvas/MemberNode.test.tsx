import { ReactFlowProvider } from '@xyflow/react';
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { CanvasActionsProvider } from './canvas-actions';
import { MEMBER_GHOST_NODE_TYPE, MEMBER_NODE_TYPE, type MemberCanvasNode } from '../convert';
import { MemberGhostNode, MemberNode } from './MemberNode';
import type { SyntheticMemberNode } from '../members/members-projection';

function renderMember(
  member: Partial<SyntheticMemberNode>,
  selected = false,
  lintMessage?: string,
  runState?: MemberCanvasNode['data']['runState'],
) {
  const full: SyntheticMemberNode = {
    id: 'member:agent_1:0',
    agentNodeId: 'agent_1',
    index: 0,
    position: { x: 0, y: 0 },
    name: '',
    description: '',
    toolCount: 0,
    skillCount: 0,
    member: {},
    ...member,
  };
  const node: MemberCanvasNode = {
    id: full.id,
    type: MEMBER_NODE_TYPE,
    position: full.position,
    data: { member: full, ...(lintMessage ? { lintMessage } : {}), ...(runState ? { runState } : {}) },
  };
  return render(
    <ReactFlowProvider>
      <MemberNode
        id={node.id}
        type={MEMBER_NODE_TYPE}
        data={node.data}
        selected={selected}
        dragging={false}
        zIndex={0}
        isConnectable
        positionAbsoluteX={0}
        positionAbsoluteY={0}
        deletable={false}
        selectable={false}
        draggable={false}
      />
    </ReactFlowProvider>,
  );
}

describe('MemberNode', () => {
  it('shows the member name and description', () => {
    renderMember({ name: 'Researcher', description: 'finds sources' });
    expect(screen.getByText('Researcher')).toBeInTheDocument();
    expect(screen.getByText('finds sources')).toBeInTheDocument();
  });

  it('carries the canvas lint mark for a member with no agent', () => {
    renderMember({ name: 'Writer' }, false, 'Writer needs an agent — pick one or create one');
    expect(
      screen.getByRole('alert', { name: 'Writer needs an agent — pick one or create one' }),
    ).toBeInTheDocument();
  });

  it('carries a step tile’s run mark once the run asked this member', () => {
    renderMember({ name: 'Fact Checker' }, false, undefined, 'succeeded');
    expect(screen.getByRole('status', { name: 'Done' })).toBeInTheDocument();
  });

  it('carries no run mark in build mode', () => {
    renderMember({ name: 'Fact Checker' });
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });

  it('has no lint mark when the canvas gives it none', () => {
    renderMember({ name: 'Writer' });
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('falls back to a placeholder for an unnamed member', () => {
    renderMember({ name: '' });
    expect(screen.getByText('Unnamed member')).toBeInTheDocument();
  });

  /* The counts are a suffix on the meta line, not chips in the tile's
     corner. Tried as a corner chip first — a 60px box already holds the kind
     glyph, and a `2` beside it is either unreadable or fighting the glyph for
     the box. On the meta line the same fact reads at every zoom the name does,
     and it can say *what* it is counting, which a corner badge cannot. */
  it('folds singular/plural tool and skill counts onto the meta line', () => {
    renderMember({ name: 'X', toolCount: 1, skillCount: 3 });
    expect(screen.getByText('1 tool · 3 skills')).toBeInTheDocument();
  });

  it('keeps the description first when a member has both', () => {
    renderMember({ name: 'X', description: 'finds sources', toolCount: 2, skillCount: 0 });
    // What the member is *for* beats what it is carrying; two independent lines
    // would put a 60px tile under three rows of text, which is the card this
    // stopped being.
    expect(screen.getByText('finds sources · 2 tools')).toBeInTheDocument();
  });

  it('says nothing under the name when a member has no tools or skills', () => {
    renderMember({ name: 'Bare' });
    expect(screen.queryByText(/tool|skill/)).not.toBeInTheDocument();
  });

  /* The tile's grammar: same box as a step, and selection is a border and a
     ring — never a size change. */
  it('is a tile of the canvas’s own size, selected or not', () => {
    const { container, unmount } = renderMember({ name: 'X' });
    const box = container.querySelector('[data-selected]');
    expect(box).toBeNull(); // unselected carries no flag
    unmount();

    const selected = renderMember({ name: 'X' }, true);
    expect(selected.container.querySelector('[data-selected]')).not.toBeNull();
    expect(selected.container.firstElementChild).toHaveStyle({ width: '60px', height: '60px' });
  });

  it('draws the same selection ring as a step tile', () => {
    const { container } = renderMember({ name: 'X' }, true);
    const box = container.querySelector('[data-selected]');
    expect(box?.className).toContain('[outline:3px_solid_var(--brand)]');
  });

  it('opens the member panel from the tile pencil, like a step', () => {
    const onEditNode = vi.fn();
    render(
      <ReactFlowProvider>
        <CanvasActionsProvider value={{ onEditNode }}>
          <MemberNode
            id="member:agent_1:0"
            type={MEMBER_NODE_TYPE}
            data={{
              member: {
                id: 'member:agent_1:0',
                agentNodeId: 'agent_1',
                index: 0,
                position: { x: 0, y: 0 },
                name: 'Researcher',
                description: '',
                toolCount: 0,
                skillCount: 0,
                member: { name: 'Researcher' },
              },
            }}
            selected={false}
            dragging={false}
            zIndex={0}
            isConnectable
            positionAbsoluteX={0}
            positionAbsoluteY={0}
            deletable={false}
            selectable={false}
            draggable={false}
          />
        </CanvasActionsProvider>
      </ReactFlowProvider>,
    );
    fireEvent.click(screen.getByTestId('node-edit'));
    expect(onEditNode).toHaveBeenCalledWith('member:agent_1:0');
  });
});

describe('MemberGhostNode', () => {
  function renderGhost(onAddCrewMember?: () => void) {
    return render(
      <ReactFlowProvider>
        <CanvasActionsProvider value={{ onAddCrewMember }}>
          <MemberGhostNode
            id="member:agent_1:ghost"
            type={MEMBER_GHOST_NODE_TYPE}
            data={{}}
            selected={false}
            dragging={false}
            zIndex={0}
            isConnectable
            positionAbsoluteX={0}
            positionAbsoluteY={0}
            deletable={false}
            selectable={false}
            draggable={false}
          />
        </CanvasActionsProvider>
      </ReactFlowProvider>,
    );
  }

  it('asks for the first member, in the shape of the thing it is asking for', () => {
    renderGhost();
    expect(screen.getByRole('button', { name: 'Add the first member' })).toBeInTheDocument();
  });

  it('opens the crew catalogue when pressed', () => {
    const onAdd = vi.fn();
    renderGhost(onAdd);
    fireEvent.click(screen.getByRole('button', { name: 'Add the first member' }));
    expect(onAdd).toHaveBeenCalled();
  });

  /* Soft freeze: the canvas drops the callback mid-turn, and the ghost
     must not pretend otherwise by doing nothing silently — it simply cannot
     fire, like every other frozen edit gesture. */
  it('does nothing when the canvas offers no add action', () => {
    renderGhost(undefined);
    expect(() =>
      fireEvent.click(screen.getByRole('button', { name: 'Add the first member' })),
    ).not.toThrow();
  });
});
