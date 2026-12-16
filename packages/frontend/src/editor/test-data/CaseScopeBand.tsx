/**
 * The row on the step panel while the picked test
 * case keeps its own settings for this step.
 *
 * Workbench UX: one slim row — a chip naming the case, the state in a
 * few words, the explanation behind an ⓘ, and a × that hides it for this case
 * until the tab is closed.
 *
 * Read-only (evals-only test data): the case's settings are edited on the
 * Evals page, so the row says this test runs the step with its own settings —
 * not the ones in the panel, which are the workflow's — and links there. It
 * used to carry a "Separate settings" switch that edited the case from here.
 */

import { FlaskConical, Info, X } from 'lucide-react';
import { useState } from 'react';
import { Link } from 'react-router';

import { Tooltip } from '../../components/ui';

export interface CaseScopeBandProps {
  caseName: string;
  /** Keys the "hide" so it is remembered per case. */
  caseId?: string;
  /** The Evals page, opened on the case. */
  editHref: string;
}

const hiddenKey = (caseId: string) => `tamtree.case-band.hidden.${caseId}`;

function readHidden(caseId: string): boolean {
  try {
    return sessionStorage.getItem(hiddenKey(caseId)) === '1';
  } catch {
    return false;
  }
}

export function CaseScopeBand({ caseName, caseId, editHref }: CaseScopeBandProps) {
  const key = caseId ?? caseName;
  const [hidden, setHidden] = useState(() => readHidden(key));
  if (hidden) return null;
  const hide = () => {
    try {
      sessionStorage.setItem(hiddenKey(key), '1');
    } catch {
      // storage unavailable: hidden until the panel remounts
    }
    setHidden(true);
  };
  return (
    <div
      className="flex min-h-8 flex-wrap items-center gap-x-2.5 gap-y-1 rounded-btn bg-brand-soft px-2 py-1 text-xs"
      role="status"
      data-testid="case-scope-band"
    >
      <span className="inline-flex min-w-0 items-center gap-1.5 font-[650] text-brand-ink">
        <FlaskConical className="size-3.5 shrink-0" aria-hidden />
        <span className="truncate">{caseName}</span>
      </span>
      <span className="text-ink-2">Test-only settings</span>
      <Tooltip
        variant="note"
        content="This test runs the step with its own settings, not the ones below — those are the workflow's, and edits here change the workflow."
      >
        <button type="button" aria-label="What does this mean?" className="text-ink-3 hover:text-ink">
          <Info className="size-3.5" aria-hidden />
        </button>
      </Tooltip>
      <Link to={editHref} className="ml-auto font-medium text-brand-ink hover:underline">
        Edit the test’s settings in Evals
      </Link>
      <button
        type="button"
        onClick={hide}
        aria-label="Hide this"
        title="Hide for this test case"
        className="flex size-6 items-center justify-center rounded-btn text-ink-3 hover:bg-surface hover:text-ink"
      >
        <X className="size-3.5" aria-hidden />
      </button>
    </div>
  );
}
