/**
 * Shared SSE follower. Tails `GET /api/runs/{id}/stream` and
 * dispatches parsed payloads. `Last-Event-ID` resume uses the stream entry
 * `id:` the browser tracks on reconnect; an explicit `after` query param
 * supports manual resume when opening a fresh `EventSource`.
 */

import { useEffect, useRef } from 'react';

import { runStreamUrl } from '../lib/api/flows';
import { TERMINAL_RUN_STATUSES } from '../editor/run/run';

/** Lifecycle + chat events the editor consumes. */
export const RUN_STREAM_EVENTS = [
  'step_start',
  // A suspended step. An `EventSource` delivers a named event only to
  // a listener for that name, so a reducer case without an entry here never
  // runs in a live editor.
  'step_waiting',
  'step_complete',
  'run_complete',
  'run_failed',
  'token',
  'think',
  'act',
  'observe',
  'awaiting_human',
  'human_message',
  'guardrail',
  'usage',
  // The sources behind an answer, after its tokens.
  'citations',
  // Composer turns. Additive: every other consumer simply never sees
  // these names, because only the composer stream emits them.
  'flow_edit',
  'composer_done',
  // Chat midturn message: a queued message's outcome. Without the entry a
  // live chat never hears that the running turn took it.
  'message_status',
] as const;

export type RunStreamEventName = (typeof RUN_STREAM_EVENTS)[number];

export interface UseRunStreamOptions {
  /** Called with each parsed `data:` payload (already JSON-parsed). */
  onEvent: (data: unknown) => void;
  /** Fires once when a terminal `run_complete` / `run_failed` arrives. */
  onTerminal?: () => void;
  /**
   * The connection dropped or never opened. `EventSource` reconnects on its
   * own, so this is advisory — a consumer that has a polling fallback (the run
   * detail does) uses it to stop depending on the stream.
   */
  onError?: () => void;
  /**
   * Whether the stream is actually *carrying* the run, debounced.
   *
   * `onError` above fires on every transient reconnect, which is far too eager
   * to render off — a browser that drops and resumes in 300ms would flash
   * "disconnected" at a person watching a healthy run. This fires `false` only
   * once the connection has been down for `DISCONNECT_GRACE_MS`, and `true`
   * the moment it comes back.
   *
   * Worth having because the alternative is worse than an unhelpful message:
   * with nothing rendered, a run whose stream died at step 3 of 5 goes on
   * showing a spinning tile and a ticking clock forever, and there is no way to
   * tell that from a step that is genuinely taking a long time. Freezing is
   * correct; freezing *silently* is not.
   */
  onConnectionChange?: (live: boolean) => void;
  /** Resume from a prior stream entry id (`?after=`). */
  after?: string | null;
  /** When false, any open connection is closed. Default true. */
  enabled?: boolean;
  /**
   * Follow this URL instead of `runStreamUrl(runId)`. Composer turns are
   * not runs and so live under `/api/flows/…/composer/turns/…/stream`,
   * but the frames are the same shape — only the address differs. The
   * `runId` argument then names the *turn*, which is what keys the effect.
   */
  streamUrl?: string;
}

/** How long the stream may be down before a consumer is told. Long enough to
 *  cover `EventSource`'s own reconnect (which is immediate, then backs off) and
 *  a laptop lid closing for a moment; short enough that a run frozen at step 3
 *  says so while the person is still looking at it. */
export const DISCONNECT_GRACE_MS = 10_000;

export function useRunStream(runId: string | null, options: UseRunStreamOptions): void {
  const { onEvent, onTerminal, onError, onConnectionChange, after, enabled = true, streamUrl } = options;
  const onEventRef = useRef(onEvent);
  const onTerminalRef = useRef(onTerminal);
  const onErrorRef = useRef(onError);
  const onConnectionRef = useRef(onConnectionChange);
  onEventRef.current = onEvent;
  onTerminalRef.current = onTerminal;
  onErrorRef.current = onError;
  onConnectionRef.current = onConnectionChange;

  useEffect(() => {
    if (!runId || !enabled) return;

    const source = new EventSource(streamUrl ?? runStreamUrl(runId, after ?? undefined));

    /* The debounce behind `onConnectionChange`. `live` is what the consumer has
       last been told, so neither edge is ever reported twice — a flapping
       connection produces one "down" and one "up", not one pair per attempt. */
    let live = true;
    let downTimer: number | undefined;
    const markLive = () => {
      window.clearTimeout(downTimer);
      downTimer = undefined;
      if (live) return;
      live = true;
      onConnectionRef.current?.(true);
    };
    const markDownSoon = () => {
      if (!live || downTimer !== undefined) return;
      downTimer = window.setTimeout(() => {
        downTimer = undefined;
        live = false;
        onConnectionRef.current?.(false);
      }, DISCONNECT_GRACE_MS);
    };

    source.onopen = markLive;
    source.onerror = () => {
      onErrorRef.current?.();
      markDownSoon();
    };

    const handle = (event: MessageEvent<string>) => {
      // An event arriving *is* the connection working, whatever `onopen` did or
      // did not fire — some proxies deliver frames on a socket the browser
      // never reported as reopened.
      markLive();
      let data: unknown;
      try {
        data = JSON.parse(event.data);
      } catch {
        return;
      }
      onEventRef.current(data);
      if (
        typeof data === 'object' &&
        data !== null &&
        'event' in data &&
        (data as { event: string }).event === 'run_complete'
      ) {
        const status = (data as { status?: string }).status;
        if (status && TERMINAL_RUN_STATUSES.has(status)) {
          onTerminalRef.current?.();
          source.close();
        }
      }
      if (
        typeof data === 'object' &&
        data !== null &&
        'event' in data &&
        (data as { event: string }).event === 'run_failed'
      ) {
        onTerminalRef.current?.();
        source.close();
      }
    };

    for (const name of RUN_STREAM_EVENTS) {
      source.addEventListener(name, handle);
    }

    return () => {
      window.clearTimeout(downTimer);
      source.close();
    };
  }, [runId, after, enabled, streamUrl]);
}
