/**
 * The banner the editor shows when the server refuses a save or publish.
 *
 * Before this, a refused save or publish was **silent** — the mutation errored,
 * nothing rendered, and the author was left looking at a Publish button that
 * had apparently done nothing. Everything the server knew (which node, which
 * param, whose fault) was already in the response and reached no one.
 *
 * Each issue is a row you can click: it selects the node on the canvas, the
 * same move the run banner's "Open the step that failed" link makes from a
 * failed run. One error language, and one gesture for acting on it.
 */

import { noticeBox, noticeInk } from '../components/ui';
import { cn } from '../lib/ui/utils';
import { flowIssuesLead, type FlowIssue } from '../lib/flows/flow-issues';

/** Amber for "you can fix this here", neutral-red for a missing referent. */
/* 35% was this file's own invention; the shared box carries the design's 30/28
   and the ink with it. */
const TONE = {
  workflow: cn(noticeBox('warn'), noticeInk('warn')),
  resource: cn(noticeBox('error'), noticeInk('error')),
} as const;

export function FlowIssuesBanner({
  issues,
  fallbackMessage,
  onSelectNode,
  onDismiss,
}: {
  issues: readonly FlowIssue[];
  /**
   * What to say when the refusal carried no issue list — an older server, or a
   * failure that is not about the definition at all (a 403, a lost connection).
   * The author still has to be told something happened.
   */
  fallbackMessage: string | null;
  /** Select the node on the canvas. Omitted rows simply do not link. */
  onSelectNode?: (nodeId: string) => void;
  onDismiss: () => void;
}) {
  if (issues.length === 0 && !fallbackMessage) return null;
  // `resource` anywhere in the batch sets the tone: a missing referent is the
  // more serious of the two and reading the softer colour first would undersell
  // it. Unknown categories fall to `workflow`, which is the safe direction —
  // it never tells an author something is our fault when it is theirs to fix.
  const tone = issues.some((issue) => issue.category === 'resource')
    ? TONE.resource
    : TONE.workflow;
  return (
    /* (phase 4): a floating card over the canvas, not a strip above it.
       As a bordered row it pushed the canvas down every time it appeared and
       back up when dismissed — the graph jumped under the pointer at the exact
       moment the author was reading about a problem in it. Floating also gives
       it somewhere to live in focus mode, where there is no chrome to sit
       under. `pointer-events-auto` because the layer around it is `none`, so
       the canvas stays pannable everywhere the card is not. */
    <div
      role="alert"
      data-testid="flow-issues-banner"
      className={cn(
        'pointer-events-auto w-full max-w-2xl rounded-btn border px-4 py-2.5 shadow-pop backdrop-blur',
        tone,
      )}
    >
      <div className="flex items-start gap-3">
        <p className="flex-1 text-sm font-[650]">
          {issues.length > 0 ? flowIssuesLead(issues) : fallbackMessage}
        </p>
        <button
          type="button"
          onClick={onDismiss}
          aria-label="Dismiss"
          className="text-sm font-semibold opacity-70 hover:opacity-100"
        >
          ✕
        </button>
      </div>
      {issues.length > 0 && (
        <ul className="mt-1.5 space-y-1">
          {issues.map((issue, index) => (
            <li
              key={`${issue.code}:${issue.nodeId ?? ''}:${index}`}
              data-testid="flow-issue"
              data-code={issue.code}
              className="text-sm text-ink-2"
            >
              {issue.nodeId && onSelectNode ? (
                <button
                  type="button"
                  onClick={() => onSelectNode(issue.nodeId as string)}
                  className="text-left font-semibold text-brand-ink hover:underline"
                >
                  {issue.message}
                </button>
              ) : (
                <span>{issue.message}</span>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
