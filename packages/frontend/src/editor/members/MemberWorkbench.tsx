/**
 * The drawer a crew member opens in — the step workbench's frame, so a member
 * and its lead open the same way: a drawer that slides over the canvas (it no
 * longer takes a grid track and squeezes it), with the workbench's bar —
 * `Workflows / <crew> / <member>` and the ✕ — on top.
 *
 * A member has no Input or Output — it is not a step, nothing flows into it —
 * so the panes are the member's settings and, on a canvas with a crew chat,
 * **Test this member**: the crew's test chat beside the form. It is a chat of
 * its own (its own conversation), and it still talks to the whole crew with the
 * member named in the placeholder: there is no per-member run route on the
 * server (deferred #3), and the pane's note says so.
 */

import { X } from 'lucide-react';
import type { ReactNode } from 'react';

import { Button } from '../../components/ui';
import { RailBar } from '../steppanel/StepWorkbench';

export function MemberWorkbench({
  memberName,
  flowName,
  onClose,
  chat,
  children,
}: {
  memberName: string;
  flowName?: string;
  onClose?: () => void;
  /** The Test this member pane; absent on a canvas with no crew chat. */
  chat?: ReactNode;
  /** The member's settings: `MemberInspector` in its workbench mode. */
  children: ReactNode;
}) {
  return (
    <div className="flex h-full min-h-0 w-full flex-col" data-testid="member-workbench">
      <div
        className="@container/bar pointer-events-auto mb-2 flex min-h-12 items-center justify-between gap-3 rounded-lg border border-line-2 bg-surface px-3 py-1.5"
        data-testid="workbench-bar"
      >
        <div className="min-w-0 flex-1">
          <RailBar flowName={flowName} current={memberName} onMove={() => {}} />
        </div>
        {onClose && (
          <Button
            variant="icon"
            onClick={onClose}
            aria-label="Close the member panel"
            title="Close (Esc)"
            className="size-8 shrink-0 rounded-btn"
            icon={<X className="size-[18px]" aria-hidden />}
          />
        )}
      </div>
      <div className="flex min-h-0 w-full flex-1 gap-2">
        {/* Settings is worked in: the raised, white surface, as in a step's
            workbench. Wider than the chat, which is read beside it. */}
        <section
          aria-label="Settings"
          className="pointer-events-auto flex h-full min-h-0 min-w-[300px] flex-[3_1_0] flex-col overflow-hidden rounded-lg shadow-pop"
        >
          {children}
        </section>
        {chat && (
          <section
            aria-label="Test this member"
            data-testid="member-test-pane"
            className="pointer-events-auto flex h-full min-h-0 min-w-[280px] flex-[2_1_0] flex-col overflow-hidden rounded-lg border border-line-2 bg-nested"
          >
            <header className="flex h-12 shrink-0 items-center border-b border-line-2 px-4">
              <h3 className="text-lg font-semibold text-ink">Test this member</h3>
            </header>
            <p className="border-b border-line-2 px-4 py-2 text-sm text-ink-3">
              Messages go to the whole crew, with {memberName} named. The lead decides who answers.
            </p>
            <div className="min-h-0 flex-1">{chat}</div>
          </section>
        )}
      </div>
    </div>
  );
}
