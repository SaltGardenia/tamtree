/**
 * Export a workflow as a package another workspace can import.
 * The choices are the ones that decide whether production gets what was
 * tested: which version goes (published by default — what is live and passed
 * its gate), and whether its evaluations go with it so production publishes
 * gated too. Used from the editor's overflow menu and the Flows row menu.
 */

import { useMutation, useQuery } from '@tanstack/react-query';
import { useState } from 'react';

import {
  Button,
  Checkbox,
  Choice,
  Modal,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '../ui';
import { ApiError } from '../../lib/api/api';
import { listFlowVersions } from '../../lib/api/flows';
import {
  downloadFlowExport,
  type ExportVersion,
  type FlowExportOutcome,
} from '../../lib/api/templates';

/** The secret-scan sentence the Flows row export has always used. */
function exportError(cause: unknown, flowName: string): string {
  if (cause instanceof ApiError && cause.code === 'secret_material_found') {
    const findings = Array.isArray(cause.detail) ? ` Found in: ${cause.detail.join('; ')}.` : '';
    return (
      `“${flowName}” can't be exported — it contains text that looks like a secret.` +
      `${findings} Move secrets into Credentials, then try again.`
    );
  }
  return cause instanceof Error ? cause.message : 'Could not export the workflow.';
}

export function ExportWorkflowDialog({
  flowId,
  flowName,
  onClose,
}: {
  flowId: string;
  flowName: string;
  onClose: () => void;
}) {
  const versions = useQuery({
    queryKey: ['flow-versions', flowId],
    queryFn: () => listFlowVersions(flowId),
  });
  const items = versions.data?.items ?? [];
  const live = items.find((item) => item.active);
  const earlier = items.filter((item) => !item.active && item.status !== 'blocked');

  const [choice, setChoice] = useState<'published' | 'draft' | 'earlier'>('published');
  const [earlierVersion, setEarlierVersion] = useState<number | null>(null);
  const [includeEvals, setIncludeEvals] = useState(false);
  const [outcome, setOutcome] = useState<FlowExportOutcome | null>(null);

  const version: ExportVersion =
    choice === 'earlier' && earlierVersion !== null
      ? earlierVersion
      : choice === 'draft'
        ? 'draft'
        : 'published';

  const download = useMutation({
    mutationFn: () => downloadFlowExport(flowId, { version, includeEvals }),
    onSuccess: setOutcome,
  });

  if (outcome) {
    return (
      <Modal
        isOpen
        onClose={onClose}
        title="Workflow exported"
        description={
          outcome.version === 'draft'
            ? 'The current draft was downloaded.'
            : `Version ${outcome.version} was downloaded.`
        }
        footer={
          <Button size="sm" onClick={onClose}>
            Done
          </Button>
        }
      >
        <div className="space-y-3 text-sm text-ink-2">
          {outcome.warnings.length > 0 && (
            <div className="rounded border border-warn bg-warn-soft px-3.5 py-3">
              <ul className="list-disc space-y-1 pl-5">
                {outcome.warnings.map((warning) => (
                  <li key={warning}>{warning}</li>
                ))}
              </ul>
            </div>
          )}
          <p>
            In the other workspace, open <span className="font-medium text-ink">Workflows</span> and
            choose <span className="font-medium text-ink">Import workflow</span>. If this workflow
            was imported there before, the import adds a new draft to it instead of a copy.
          </p>
        </div>
      </Modal>
    );
  }

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={`Export “${flowName}”`}
      description="Download it as a file you can import into another workspace, such as production."
      footer={
        <>
          {download.isError && (
            <p className="mr-auto self-center text-sm text-danger-ink">
              {exportError(download.error, flowName)}
            </p>
          )}
          <Button variant="ghost" size="sm" onClick={onClose}>
            Cancel
          </Button>
          <Button
            size="sm"
            disabled={download.isPending || (choice === 'earlier' && earlierVersion === null)}
            onClick={() => download.mutate()}
          >
            {download.isPending ? 'Exporting…' : 'Download'}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <div role="radiogroup" aria-label="Version to export" className="space-y-2">
          <Choice
            checked={choice === 'published'}
            onSelect={() => setChoice('published')}
            name={
              live ? (
                <>
                  Published version{' '}
                  <span className="text-ink-3">(v{live.version} — what's live)</span>
                </>
              ) : (
                <>
                  Published version{' '}
                  <span className="text-ink-3">(not published yet — the draft goes instead)</span>
                </>
              )
            }
          />
          <Choice
            checked={choice === 'draft'}
            onSelect={() => setChoice('draft')}
            name={
              <>
                Current draft{' '}
                <span className="text-ink-3">(including changes you haven't published)</span>
              </>
            }
          />
          {earlier.length > 0 && (
            <div>
              <Choice
                checked={choice === 'earlier'}
                onSelect={() => setChoice('earlier')}
                name="An earlier version"
              />
              {choice === 'earlier' && (
                <div className="mt-1 pl-6">
                  <Select
                    value={earlierVersion !== null ? String(earlierVersion) : undefined}
                    onValueChange={(next) => setEarlierVersion(Number(next))}
                  >
                    <SelectTrigger aria-label="Earlier version">
                      <SelectValue placeholder="Choose a version…" />
                    </SelectTrigger>
                    <SelectContent>
                      {earlier.map((item) => (
                        <SelectItem key={item.version} value={String(item.version)}>
                          v{item.version}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
              )}
            </div>
          )}
        </div>
        <Checkbox
          label="Include evaluations"
          description="Brings the evaluation suites that gate this workflow, with their test cases, so publishing in the other workspace is gated too. Cases can contain real data."
          checked={includeEvals}
          onChange={(event) => setIncludeEvals(event.target.checked)}
        />
        <p className="text-sm text-ink-3">
          Credentials and models travel as placeholders you connect on import. Documents, data-table
          rows, run history and secrets never leave this workspace.
        </p>
      </div>
    </Modal>
  );
}
