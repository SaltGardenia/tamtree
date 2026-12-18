/**
 * A test case that no longer fits its workflow,
 * said where the case is loaded — the case editor, Test with, the import
 * preview. Each issue reads as the server wrote it, with its one-click fix when
 * the host can apply it. Any issue keeps the case from running.
 */

import { AlertTriangle } from 'lucide-react';
import type { ReactNode } from 'react';

import { Button } from '../ui';
import { FIX_LABEL } from '../../lib/case-issues';
import type { CaseIssue } from '../../lib/api/evals';

/** A message with its `step` / `setting` names set in code. */
export function issueText(message: string): ReactNode[] {
  return message.split('`').map((part, index) =>
    index % 2 === 1 ? (
      <code key={index} className="font-mono font-semibold text-ink">
        {part}
      </code>
    ) : (
      part
    ),
  );
}

export interface CaseIssuesNoticeProps {
  issues: CaseIssue[];
  /** Apply one issue's fix; without it, the issues are listed only. */
  onFix?: (issue: CaseIssue) => void;
  /** Issues already fixed (in a form not yet saved), left out of the list. */
  isResolved?: (issue: CaseIssue) => boolean;
  /** What follows the list: e.g. the host's own actions. */
  children?: ReactNode;
}

export function CaseIssuesNotice({ issues, onFix, isResolved, children }: CaseIssuesNoticeProps) {
  const open = issues.filter((issue) => !isResolved?.(issue));
  if (issues.length === 0) return null;
  if (open.length === 0) {
    return (
      <p className="rounded bg-surface-2 px-3 py-2 text-sm text-ink-2" data-testid="case-issues-fixed">
        Every problem is fixed. Save the test case to keep the changes.
      </p>
    );
  }
  return (
    <div
      role="alert"
      className="flex flex-col gap-2 rounded border border-danger bg-danger-soft px-3 py-2.5"
      data-testid="case-issues"
    >
      <p className="flex items-center gap-2 text-sm font-semibold text-danger-ink">
        <AlertTriangle size={16} aria-hidden />
        This test case doesn’t fit the workflow any more
      </p>
      <p className="text-xs text-ink-2">
        The workflow has changed since the test case was written. It won’t run until each of these is fixed.
      </p>
      <ul className="flex flex-col gap-1.5">
        {open.map((issue, index) => (
          <li key={`${issue.kind}:${issue.step ?? issue.variable}:${issue.setting ?? ''}:${index}`} className="flex flex-wrap items-center gap-2 text-sm text-ink">
            <span className="min-w-0 flex-1">{issueText(issue.message)}</span>
            {onFix && issue.fix && (
              <Button variant="ghost" size="sm" onClick={() => onFix(issue)}>
                {FIX_LABEL[issue.fix]}
              </Button>
            )}
          </li>
        ))}
      </ul>
      {children}
    </div>
  );
}
