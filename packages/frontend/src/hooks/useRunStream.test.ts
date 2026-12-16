import { renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { KNOWN_EVENTS } from '../editor/run/run';
import { DISCONNECT_GRACE_MS, RUN_STREAM_EVENTS, useRunStream } from './useRunStream';

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  url: string;
  listeners = new Map<string, (event: MessageEvent<string>) => void>();

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }

  addEventListener(type: string, handler: (event: MessageEvent<string>) => void) {
    this.listeners.set(type, handler);
  }

  close() {
    /* noop */
  }

  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;

  /** The transport dropping. `EventSource` reconnects on its own, so this is
   *  what a *transient* blip looks like too — telling the two apart is the
   *  whole point of the debounce under test. */
  drop() {
    this.onerror?.();
  }

  reopen() {
    this.onopen?.();
  }

  emit(type: string, data: unknown) {
    const handler = this.listeners.get(type);
    if (!handler) return;
    handler({ data: JSON.stringify(data) } as MessageEvent<string>);
  }
}

afterEach(() => {
  vi.unstubAllGlobals();
  FakeEventSource.instances = [];
});

describe('useRunStream', () => {
  it('subscribes to every event the run reducer handles', () => {
    // A name the reducer knows but the stream does not listen for is dropped
    // by the browser before any code sees it (the waiting chip).
    const subscribed = new Set<string>(RUN_STREAM_EVENTS);
    expect([...KNOWN_EVENTS].filter((name) => !subscribed.has(name))).toEqual([]);
  });

  it('subscribes to every lifecycle and chat event name', () => {
    vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);
    const onEvent = vi.fn();

    renderHook(() => useRunStream('run-42', { onEvent }));

    const source = FakeEventSource.instances[0];
    expect(source.url).toBe('/api/runs/run-42/stream');
    for (const name of RUN_STREAM_EVENTS) {
      expect(source.listeners.has(name)).toBe(true);
    }
  });

  it('resumes with ?after= when provided', () => {
    vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);
    renderHook(() => useRunStream('run-42', { onEvent: vi.fn(), after: '1700000000000-0' }));
    expect(FakeEventSource.instances[0].url).toBe(
      '/api/runs/run-42/stream?after=1700000000000-0',
    );
  });

  it('dispatches parsed payloads and closes on terminal events', () => {
    vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);
    const onEvent = vi.fn();
    const onTerminal = vi.fn();
    const close = vi.spyOn(FakeEventSource.prototype, 'close');

    renderHook(() => useRunStream('run-42', { onEvent, onTerminal }));

    const source = FakeEventSource.instances[0];
    source.emit('step_start', { event: 'step_start', step_id: 'greet' });
    expect(onEvent).toHaveBeenCalledWith({ event: 'step_start', step_id: 'greet' });

    source.emit('run_complete', { event: 'run_complete', status: 'succeeded' });
    expect(onTerminal).toHaveBeenCalled();
    expect(close).toHaveBeenCalled();
  });

  it('follows `streamUrl` instead of the run route when given one', () => {
    vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);
    const onEvent = vi.fn();
    const streamUrl = '/api/flows/flow-1/composer/turns/turn-9/stream';

    // The id argument names the *turn* here: a composer turn is not a run, so
    // there is no `/api/runs/…` resource to fall back to.
    renderHook(() => useRunStream('turn-9', { onEvent, streamUrl }));

    const source = FakeEventSource.instances[0];
    expect(source.url).toBe(streamUrl);
    expect(source.listeners.has('flow_edit')).toBe(true);
    expect(source.listeners.has('composer_done')).toBe(true);
  });

  /* `onError` fires on every reconnect attempt, which is far too eager to
     render off: a socket that drops and resumes in 300ms would flash
     "disconnected" at someone watching a perfectly healthy run. What a
     consumer actually needs is "the stream has stopped carrying this run",
     which only time can establish. */
  describe('reporting a real disconnection', () => {
    it('says nothing about a blip that resolves inside the grace period', () => {
      vi.useFakeTimers();
      vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);
      const onConnectionChange = vi.fn();
      renderHook(() => useRunStream('run-42', { onEvent: vi.fn(), onConnectionChange }));

      const source = FakeEventSource.instances[0];
      source.drop();
      vi.advanceTimersByTime(DISCONNECT_GRACE_MS - 1);
      source.reopen();
      vi.advanceTimersByTime(DISCONNECT_GRACE_MS * 2);

      expect(onConnectionChange).not.toHaveBeenCalled();
      vi.useRealTimers();
    });

    it('reports a drop that outlasts the grace period, once', () => {
      vi.useFakeTimers();
      vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);
      const onConnectionChange = vi.fn();
      renderHook(() => useRunStream('run-42', { onEvent: vi.fn(), onConnectionChange }));

      const source = FakeEventSource.instances[0];
      source.drop();
      source.drop(); // a retry failing is not a second disconnection
      vi.advanceTimersByTime(DISCONNECT_GRACE_MS);

      expect(onConnectionChange).toHaveBeenCalledTimes(1);
      expect(onConnectionChange).toHaveBeenCalledWith(false);
      vi.useRealTimers();
    });

    /* An event arriving is proof the connection works, whatever `onopen` did
       or did not fire — some proxies deliver frames on a socket the browser
       never reported as reopened. */
    it('treats a delivered event as the connection coming back', () => {
      vi.useFakeTimers();
      vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);
      const onConnectionChange = vi.fn();
      renderHook(() => useRunStream('run-42', { onEvent: vi.fn(), onConnectionChange }));

      const source = FakeEventSource.instances[0];
      source.drop();
      vi.advanceTimersByTime(DISCONNECT_GRACE_MS);
      expect(onConnectionChange).toHaveBeenLastCalledWith(false);

      source.emit('step_start', { event: 'step_start', step_id: 'a', seq: 1 });
      expect(onConnectionChange).toHaveBeenLastCalledWith(true);
      expect(onConnectionChange).toHaveBeenCalledTimes(2);
      vi.useRealTimers();
    });
  });
});
