/**
 * The safety report — what the scan found, in words the person who has to
 * act on it can use. Shaped after the `templates.html` safety-review panel: an
 * overall verdict up top, the findings under it, and a "what we checked"
 * expander so the check itself isn't a black box.
 *
 * **There is no override here, anywhere, by design (.)** Quarantine
 * is fail-closed: no endpoint exists to bypass it, the API returns 409 on an
 * attach attempt, and the runtime refuses non-clean content besides. A button
 * that promised otherwise would be lying, so the Blocked state says plainly
 * that the only way out is to change the content — and offers the one action
 * that actually helps, which is to go and edit it.
 *
 * The report never gates anything client-side beyond what the API already
 * enforces: advisory findings are shown and then got out of the way of.
 */

import { Ban, Hand, Info, type LucideIcon } from 'lucide-react';

import { Disclosure, Notice } from '../ui';
import { cn } from '../../lib/ui/utils';
import {
  findingCopy,
  orderFindings,
  skillRating,
  WHAT_WE_CHECKED,
} from '../../lib/skills/skill-findings';
import type { FindingSeverity, ScanFinding, ScanStatus } from '../../lib/api/skills';

const SEVERITY: Record<FindingSeverity, { icon: LucideIcon; ink: string; wash: string; word: string }> =
  {
    block: {
      icon: Ban,
      ink: 'text-danger-ink',
      wash: 'bg-danger-soft',
      word: 'Blocking',
    },
    warn: {
      icon: Hand,
      ink: 'text-warn-ink',
      wash: 'bg-warn-soft',
      word: 'Worth a look',
    },
    info: {
      icon: Info,
      ink: 'text-running-ink',
      wash: 'bg-running-soft',
      word: 'For your information',
    },
  };

function FindingRow({ finding }: { finding: ScanFinding }) {
  const severity = SEVERITY[finding.severity] ?? SEVERITY.info;
  const Icon = severity.icon;
  const copy = findingCopy(finding);
  return (
    <li className="flex gap-3 border-t border-line px-5 py-4 first:border-0">
      <span
        aria-hidden
        className={cn(
          'mt-0.5 grid size-7 shrink-0 place-items-center rounded-btn',
          severity.wash,
          severity.ink,
        )}
      >
        <Icon size={15} strokeWidth={2.25} />
      </span>
      <div className="min-w-0 flex-1">
        <p className="text-sm font-semibold text-ink">
          {copy.headline}
          {/* Tone never travels alone: the severity is a word, not just a hue. */}
          <span className={cn('ml-2 text-xs font-medium', severity.ink)}>{severity.word}</span>
        </p>
        <p className="mt-1 text-sm text-ink-2">{copy.explanation}</p>
        <p className="mt-1.5 text-sm text-ink-3">{copy.action}</p>
      </div>
    </li>
  );
}

export interface SkillSafetyReportProps {
  status: ScanStatus;
  findings: ScanFinding[];
  /** Focuses the editor. The one action a blocked skill is offered — not a way
   *  round the block, the way *through* it. */
  onEdit?: () => void;
}

export function SkillSafetyReport({ status, findings, onEdit }: SkillSafetyReportProps) {
  const rating = skillRating(status, findings);
  const ordered = orderFindings(findings);

  return (
    <div className="flex flex-col">
      <div className="p-5 pb-0">
        <Notice
          tone={rating.tone}
          title={rating.label}
          actions={
            status === 'quarantined' && onEdit ? (
              <button
                type="button"
                onClick={onEdit}
                className="text-sm font-semibold text-brand-ink hover:underline"
              >
                Edit &amp; re-check
              </button>
            ) : undefined
          }
        >
          {rating.summary}
          {status === 'quarantined' && (
            <>
              {' '}
              <strong className="font-semibold">There’s no override</strong> — fix the content and
              save to run the check again.
            </>
          )}
        </Notice>
      </div>

      {ordered.length > 0 ? (
        <ul className="mt-5">
          {ordered.map((finding, index) => (
            <FindingRow key={`${finding.rule}-${index}`} finding={finding} />
          ))}
        </ul>
      ) : (
        status !== 'pending' && (
          <p className="px-5 pt-4 text-sm text-ink-3">
            The scan raised nothing at all on this version.
          </p>
        )
      )}

      <div className="p-5 pt-4">
        <Disclosure
          title="What we checked"
          description="The same checks run on every version, every time it changes."
        >
          <ul className="flex list-disc flex-col gap-1 pl-5 text-sm text-ink-2">
            {WHAT_WE_CHECKED.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </Disclosure>
      </div>
    </div>
  );
}
