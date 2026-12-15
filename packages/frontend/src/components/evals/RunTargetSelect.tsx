/**
 * **Run against** — which definition a run of test cases
 * runs. The draft, the live version, or an older published one; gate-failed
 * versions are not offered (the server refuses them, 409).
 *
 * The same control on every surface that runs cases (the editor's case strip,
 * a flow's Test cases, a suite's Runs), so "what did this run test?" has one
 * answer everywhere. Defaults are the caller's: Draft for a flow's own cases,
 * Live for a shared suite.
 */

import { useQuery } from '@tanstack/react-query';

import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '../ui';
import type { EvalTarget } from '../../lib/api/evals';
import { listFlowVersions } from '../../lib/api/flows';
import { formatRunVersion } from '../../lib/ui/format';
import { cn } from '../../lib/ui/utils';

const encode = (target: EvalTarget) => (typeof target === 'number' ? `v${target}` : target);
const decode = (value: string): EvalTarget =>
  value === 'draft' || value === 'live' ? value : Number(value.slice(1));

/** The version a run on `target` will record (0 = the draft), when known. */
export function targetVersion(target: EvalTarget, liveVersion: number): number | null {
  if (target === 'draft') return 0;
  if (target === 'live') return liveVersion > 0 ? liveVersion : null;
  return target;
}

/** "on v2" / "on Draft": the words a result uses for what it ran on. */
export const ranOnLabel = (flowVersion: number) => `on ${formatRunVersion(flowVersion)}`;

export function RunTargetSelect({
  flowId,
  liveVersion,
  value,
  onChange,
  allowDraft = true,
  className,
}: {
  flowId: string;
  /** The flow's live version, 0 when it has never been published. */
  liveVersion: number;
  value: EvalTarget;
  onChange: (target: EvalTarget) => void;
  allowDraft?: boolean;
  className?: string;
}) {
  const versions = useQuery({
    queryKey: ['flow-versions', flowId],
    queryFn: () => listFlowVersions(flowId),
    enabled: liveVersion > 0,
  });
  const older = (versions.data?.items ?? []).filter(
    (version) =>
      version.version !== liveVersion &&
      (version.status === 'published' || version.status === 'archived'),
  );

  return (
    <Select value={encode(value)} onValueChange={(next) => onChange(decode(next))}>
      <SelectTrigger aria-label="Run against" className={cn('w-36', className)}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {allowDraft && <SelectItem value="draft">Draft</SelectItem>}
        {liveVersion > 0 && <SelectItem value="live">Live v{liveVersion}</SelectItem>}
        {older.map((version) => (
          <SelectItem key={version.version} value={encode(version.version)}>
            v{version.version}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
