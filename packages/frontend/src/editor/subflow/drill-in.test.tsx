import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { describe, expect, it } from 'vitest';

import { DrillInProvider, OpenChildLink, trailCrumbs, type TrailStep } from './drill-in';

const VIEWPORT = { x: 10, y: 20, zoom: 1.5 };

function renderLink(props: {
  flowId: string;
  flowName: string;
  trail: readonly TrailStep[];
  stepId?: string;
}) {
  return render(
    <MemoryRouter>
      <DrillInProvider {...props} getViewport={() => VIEWPORT}>
        <OpenChildLink childFlowId="child-1" label="Open this flow →" />
      </DrillInProvider>
    </MemoryRouter>,
  );
}

describe('OpenChildLink', () => {
  it('navigates in-app rather than opening a new tab', () => {
    // The affordance it replaces was `<a target="_blank">`: a new tab with no
    // trail and no way back short of the browser's own.
    renderLink({ flowId: 'parent', flowName: 'Main flow', trail: [] });
    const link = screen.getByRole('link', { name: /Open this flow/ });
    expect(link.getAttribute('target')).toBeNull();
    expect(link.getAttribute('href')).toBe('/flows/child-1/edit');
  });

  it('still links to the child when rendered outside the canvas', () => {
    // The context is inert rather than absent so a param control does not have
    // to mount a whole canvas to render.
    render(
      <MemoryRouter>
        <OpenChildLink childFlowId="child-1" label="Open this flow →" />
      </MemoryRouter>,
    );
    expect(screen.getByRole('link', { name: /Open this flow/ }).getAttribute('href')).toBe(
      '/flows/child-1/edit',
    );
  });
});

describe('trailCrumbs', () => {
  const trail: TrailStep[] = [
    { flowId: 'root', flowName: 'Main flow', stepId: 'each', viewport: VIEWPORT },
    { flowId: 'mid', flowName: 'Enrich leads', stepId: 'inner' },
  ];

  it('puts the step in the URL and the viewport in state', () => {
    // The step id survives being copied into a message; the viewport is about
    // this tab's scroll position and would mean nothing to anyone else.
    const crumbs = trailCrumbs(trail);
    expect(crumbs[0].to).toBe('/flows/root/edit?node=each');
    expect(crumbs[0].label).toBe('Main flow');
    expect(crumbs[0].state.viewport).toEqual(VIEWPORT);
  });

  it('truncates each crumb to its own depth', () => {
    // Going back two levels and then forward again must not resurrect the
    // branch that was left.
    const crumbs = trailCrumbs(trail);
    expect(crumbs[0].state.trail).toEqual([]);
    expect(crumbs[1].state.trail).toEqual([trail[0]]);
  });

  it('omits ?node= for a step that was never recorded', () => {
    expect(trailCrumbs([{ flowId: 'root', flowName: 'Main flow' }])[0].to).toBe(
      '/flows/root/edit',
    );
  });
});

describe('the trail accumulates on the way down', () => {
  function Landing() {
    const location = useLocation();
    return <pre data-testid="state">{JSON.stringify(location.state)}</pre>;
  }

  it('pushes the flow being left, with its step and viewport', () => {
    // This is what makes the crumb back able to restore both the selection and
    // the canvas position the user left behind.
    const existing: TrailStep[] = [{ flowId: 'root', flowName: 'Main flow' }];
    render(
      <MemoryRouter initialEntries={['/flows/mid/edit']}>
        <Routes>
          <Route
            path="/flows/mid/edit"
            element={
              <DrillInProvider
                flowId="mid"
                flowName="Enrich leads"
                trail={existing}
                stepId="each"
                getViewport={() => VIEWPORT}
              >
                <OpenChildLink childFlowId="child-1" label="Open this flow →" />
              </DrillInProvider>
            }
          />
          <Route path="/flows/child-1/edit" element={<Landing />} />
        </Routes>
      </MemoryRouter>,
    );

    fireEvent.click(screen.getByRole('link', { name: /Open this flow/ }));

    expect(JSON.parse(screen.getByTestId('state').textContent!)).toEqual({
      trail: [
        { flowId: 'root', flowName: 'Main flow' },
        { flowId: 'mid', flowName: 'Enrich leads', stepId: 'each', viewport: VIEWPORT },
      ],
    });
  });
});
