/** Shared fixtures for the three widget page suites, so a field added to the
 *  API shape is one edit rather than three that drift. */
import type { StudioFlowSummary } from '../../lib/api/flows';
import type { Widget } from '../../lib/api/widgets';

export const flow = (overrides: Partial<StudioFlowSummary> = {}): StudioFlowSummary => ({
  id: 'flow-crew',
  name: 'Support crew',
  flow_type: 'crew',
  step_count: 0,
  published_version: 1,
  is_active: true,
  publish_status: 'idle',
  has_subworkflow_trigger: false,
  sub_workflow_ids: [],
  folder_id: null,
  description: null,
  tags: [],
  managed_by: null,
  created_at: '2026-07-14T10:00:00',
  updated_at: '2026-07-14T10:00:00',
  ...overrides,
});

export const widget = (overrides: Partial<Widget> = {}): Widget => ({
  id: '0198-widget',
  name: 'Support chat',
  flow_id: 'flow-crew',
  widget_type: 'chat',
  allowed_origins: ['https://example.com'],
  config: { mode: 'bubble', accent: '#123456', greeting: 'Hi!' },
  rate_limit_rpm: null,
  is_active: true,
  created_at: '2026-07-14T10:00:00',
  updated_at: '2026-07-14T10:00:00',
  ...overrides,
});

/** The browser APIs Radix's Select and Menu reach for and jsdom does not
 *  implement: the trigger is measured with `ResizeObserver`, and the dropdown
 *  opens through pointer capture and scrolls its active item into view. Without
 *  these the controls simply never open, which reads as a missing field. */
export function stubRadixJsdom() {
  class ResizeObserverStub {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  globalThis.ResizeObserver = ResizeObserverStub as typeof ResizeObserver;
  Element.prototype.hasPointerCapture = () => false;
  Element.prototype.releasePointerCapture = () => {};
  Element.prototype.scrollIntoView = () => {};
}

export function json(payload: unknown, status = 200) {
  return Promise.resolve(
    new Response(status === 204 ? null : JSON.stringify(payload), {
      status,
      headers: { 'Content-Type': 'application/json' },
    }),
  );
}
