import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { beforeAll, describe, expect, it, vi } from 'vitest';

// Radix Select scrolls the highlighted item into view on open; jsdom has no
// layout, so stub it (standard Radix-in-jsdom shim).
beforeAll(() => {
  window.HTMLElement.prototype.scrollIntoView = vi.fn();
});

import type { StudioFlowSummary } from '../../lib/api/flows';
import {
  isRunnableLoopBody,
  isSubworkflow,
  LoopBodyReferenceControl,
} from './LoopBodyReferenceControl';

const flow = (overrides: Partial<StudioFlowSummary> & { id: string; name: string }): StudioFlowSummary => ({
  flow_type: 'pipeline',
  step_count: 0,
  published_version: 1,
  is_active: true,
  publish_status: 'idle',
  has_subworkflow_trigger: true,
  sub_workflow_ids: [],
  folder_id: null,
  description: null,
  tags: [],
  managed_by: null,
  created_at: '2026-08-14T10:00:00',
  updated_at: '2026-08-14T10:00:00',
  ...overrides,
});

const FLOWS: StudioFlowSummary[] = [
  flow({ id: 'pipe-live', name: 'Generate one scene' }),
  flow({ id: 'pipe-draft', name: 'Render scene', published_version: 0 }),
  flow({ id: 'crew-1', name: 'Support Assistant', flow_type: 'crew' }),
  // A perfectly good pipeline that is simply not a sub-workflow: no
  // Sub-workflow Trigger, so no parent can run it as a step.
  flow({ id: 'pipe-plain', name: 'Nightly digest', has_subworkflow_trigger: false }),
];

function setup(options: { value?: unknown; flows?: StudioFlowSummary[]; label?: string } = {}) {
  const onChange = vi.fn();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  vi.stubGlobal(
    'fetch',
    vi.fn().mockImplementation(() =>
      Promise.resolve(
        new Response(JSON.stringify({ items: options.flows ?? FLOWS }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      ),
    ),
  );
  /* A router, because the "Open this flow" affordance is an in-app `<Link>`
     since — it used to be an `<a target="_blank">`, which needed none. */
  const result = render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <LoopBodyReferenceControl
          value={options.value ?? ''}
          onChange={onChange}
          label={options.label}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...result, onChange };
}

async function openMenu(name = 'Loop body') {
  const trigger = await screen.findByRole('combobox', { name });
  await waitFor(() => expect(trigger).toBeEnabled());
  fireEvent.keyDown(trigger, { key: 'ArrowDown' });
  return trigger;
}

describe('isSubworkflow', () => {
  it('is a pipeline carrying a Sub-workflow Trigger, published or not', () => {
    expect(isSubworkflow(FLOWS[0])).toBe(true);
    expect(isSubworkflow(FLOWS[1])).toBe(true); // not published yet, still a sub-workflow
    expect(isSubworkflow(FLOWS[2])).toBe(false); // a crew is never one
    expect(isSubworkflow(FLOWS[3])).toBe(false); // a pipeline with no such trigger
  });
});

describe('isRunnableLoopBody', () => {
  it('is a published pipeline — exactly what `resolve_published` will find', () => {
    expect(isRunnableLoopBody(FLOWS[0])).toBe(true);
    expect(isRunnableLoopBody(FLOWS[1])).toBe(false); // pipeline, never published
    expect(isRunnableLoopBody(FLOWS[2])).toBe(false); // published, but a crew
    expect(isRunnableLoopBody(FLOWS[3])).toBe(false); // published, but not a sub-workflow
  });
});

describe('LoopBodyReferenceControl', () => {
  it('offers the workspace pipelines and never the crews', async () => {
    setup();
    await openMenu();
    expect(await screen.findByRole('option', { name: 'Generate one scene' })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: 'Support Assistant' })).not.toBeInTheDocument();
  });

  it('leaves out a pipeline with no Sub-workflow Trigger — the engine would refuse it', async () => {
    setup();
    await openMenu();
    await screen.findByRole('option', { name: 'Generate one scene' });
    expect(screen.queryByRole('option', { name: /Nightly digest/ })).not.toBeInTheDocument();
  });

  it('keeps a stored id whose flow lost its trigger, disabled and explained', async () => {
    setup({ value: 'pipe-plain' });
    expect(await screen.findByText(/has no Sub-workflow Trigger, so it cannot run here/)).toBeInTheDocument();
    await openMenu();
    const stale = await screen.findByRole('option', { name: /Nightly digest — not a sub-workflow/ });
    expect(stale).toHaveAttribute('aria-disabled', 'true');
  });

  it('lists an unpublished pipeline disabled, with the reason', async () => {
    setup();
    await openMenu();
    const draft = await screen.findByRole('option', { name: /Render scene — publish first/ });
    expect(draft).toHaveAttribute('aria-disabled', 'true');
  });

  it('commits the flow id on change — the stored value is unchanged by the picker', async () => {
    const { onChange } = setup();
    await openMenu();
    fireEvent.click(await screen.findByRole('option', { name: 'Generate one scene' }));
    await waitFor(() => expect(onChange).toHaveBeenCalledWith('pipe-live'));
  });

  it('takes its accessible name from the field, so Run Sub-workflow is not called "Loop body"', async () => {
    // The same picker serves two params; an author on the Sub-workflow node
    // must hear that node's own label from a screen reader.
    setup({ label: 'Sub-workflow' });
    await openMenu('Sub-workflow');
    expect(await screen.findByRole('option', { name: 'Generate one scene' })).toBeInTheDocument();
  });

  it('keeps an id whose flow is gone, and says so', async () => {
    setup({ value: 'pipe-deleted' });
    expect(await screen.findByText(/no longer exists \(pipe-deleted\)/)).toBeInTheDocument();
  });

  it('says how to fix an empty picker when no pipeline is publishable', async () => {
    setup({ flows: [FLOWS[1], FLOWS[2], FLOWS[3]] });
    expect(
      await screen.findByText('Publish a pipeline flow starting with a Sub-workflow Trigger to use it here.'),
    ).toBeInTheDocument();
  });
});
