/**
 * The flow suite page's file actions: download a
 * template to write cases in by hand, export the cases, and import a file.
 *
 * Import checks the file first (`dry_run`) and shows what it would add and
 * replace, and any warning, before anything is written; a file with problems
 * lists every one, each naming its case and field, and writes nothing. Cases
 * are matched by name, so importing a file again replaces rather than repeats.
 */

import { useMutation } from '@tanstack/react-query';
import { Download, Upload } from 'lucide-react';
import { useRef, useState } from 'react';

import { Button, Modal } from '../ui';
import { issueText } from './CaseIssuesNotice';
import { ApiError } from '../../lib/api/api';
import {
  type SuiteImportResult,
  downloadFlowCaseTemplate,
  downloadSuiteExport,
  importSuiteCases,
} from '../../lib/api/evals';

/** An error's message and, from a 422, each problem the server listed. */
export function errorLines(error: unknown): { message: string; detail: string[] } {
  if (error instanceof ApiError) {
    const detail = Array.isArray(error.detail) ? error.detail.map(String) : [];
    return { message: error.message, detail };
  }
  return { message: error instanceof Error ? error.message : 'Something went wrong.', detail: [] };
}

function NameList({ title, names }: { title: string; names: string[] }) {
  if (names.length === 0) return null;
  return (
    <div className="flex flex-col gap-1">
      <p className="text-sm font-medium text-ink">
        {title} · {names.length}
      </p>
      <ul className="list-disc pl-5 text-sm text-ink-2">
        {names.map((name) => (
          <li key={name}>{name}</li>
        ))}
      </ul>
    </div>
  );
}

export function CaseFileActions({
  suiteId,
  flowId,
  hasCases,
  onImported,
}: {
  suiteId: string;
  flowId: string;
  hasCases: boolean;
  onImported: () => Promise<void> | void;
}) {
  const fileInput = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<{ name: string; content: string } | null>(null);
  const [preview, setPreview] = useState<SuiteImportResult | null>(null);

  const template = useMutation({ mutationFn: () => downloadFlowCaseTemplate(flowId) });
  const exportAll = useMutation({ mutationFn: () => downloadSuiteExport(suiteId) });
  const check = useMutation({
    mutationFn: (content: string) => importSuiteCases(suiteId, content, true),
    onSuccess: setPreview,
  });
  const commit = useMutation({
    mutationFn: () => importSuiteCases(suiteId, file!.content, false),
    onSuccess: async () => {
      await onImported();
      close();
    },
  });

  const close = () => {
    setFile(null);
    setPreview(null);
    check.reset();
    commit.reset();
  };

  const pick = async (picked: File | undefined) => {
    if (!picked) return;
    const content = await picked.text();
    setFile({ name: picked.name, content });
    check.mutate(content);
  };

  const downloadError = template.error ?? exportAll.error;
  const failure = check.error ?? commit.error;
  const problems = failure ? errorLines(failure) : null;

  return (
    <div className="flex flex-col items-end gap-1">
      <div className="flex items-center gap-1">
        <Button
          variant="ghost"
          size="sm"
          icon={<Download className="h-4 w-4" aria-hidden />}
          onClick={() => template.mutate()}
          disabled={template.isPending}
        >
          Download template
        </Button>
        {hasCases && (
          <Button
            variant="ghost"
            size="sm"
            icon={<Download className="h-4 w-4" aria-hidden />}
            onClick={() => exportAll.mutate()}
            disabled={exportAll.isPending}
          >
            Export
          </Button>
        )}
        <Button
          variant="ghost"
          size="sm"
          icon={<Upload className="h-4 w-4" aria-hidden />}
          onClick={() => fileInput.current?.click()}
        >
          Import
        </Button>
        <input
          ref={fileInput}
          type="file"
          accept=".yaml,.yml,application/yaml,text/yaml"
          className="hidden"
          aria-label="Test cases file"
          onChange={(event) => {
            void pick(event.target.files?.[0]);
            event.target.value = '';
          }}
        />
      </div>
      {downloadError && <p className="text-sm text-danger-ink">{errorLines(downloadError).message}</p>}

      <Modal
        isOpen={file !== null}
        onClose={close}
        title={`Import ${file?.name ?? ''}`}
        description="Cases are matched by name: one with the same name as an existing case replaces it. Cases the file doesn’t name stay as they are."
        footer={
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={close}>
              Cancel
            </Button>
            <Button
              onClick={() => commit.mutate()}
              disabled={!preview || commit.isPending || preview.created.length + preview.updated.length === 0}
            >
              Import cases
            </Button>
          </div>
        }
      >
        <div className="flex flex-col gap-3" data-testid="import-preview">
          {check.isPending && <p className="text-sm text-ink-3">Checking the file…</p>}
          {problems && (
            <div className="flex flex-col gap-1">
              <p className="text-sm text-danger-ink">{problems.message}</p>
              {problems.detail.length > 0 && (
                <ul className="list-disc pl-5 font-mono text-xs text-danger-ink">
                  {problems.detail.map((line) => (
                    <li key={line}>{line}</li>
                  ))}
                </ul>
              )}
            </div>
          )}
          {preview && !failure && (
            <>
              <NameList title="Adds" names={preview.created} />
              <NameList title="Replaces" names={preview.updated} />
              {preview.warnings.map((warning) => (
                <p key={warning} className="rounded bg-warn-soft px-3 py-2 text-sm text-warn-ink">
                  {warning}
                </p>
              ))}
              {/* Each case that won't run as it
                  is, and why — it still imports, to be fixed in the editor. */}
              {Object.entries(preview.issues ?? {}).map(([name, issues]) => (
                <div key={name} className="flex flex-col gap-1" data-testid="import-case-issues">
                  <p className="text-sm font-semibold text-ink">{name}</p>
                  <ul className="ml-4 list-disc text-sm text-ink-2">
                    {issues.map((issue, index) => (
                      <li key={index}>{issueText(issue.message)}</li>
                    ))}
                  </ul>
                </div>
              ))}
            </>
          )}
        </div>
      </Modal>
    </div>
  );
}
