/**
 * The flow suite page's file actions: import
 * checks the file first and shows what it would add and replace, and a file
 * with problems lists each one and writes nothing.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '../../lib/api/api';

const importSuiteCases = vi.fn();
const downloadFlowCaseTemplate = vi.fn();
const downloadSuiteExport = vi.fn();

vi.mock('../../lib/api/evals', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api/evals')>()),
  importSuiteCases: (...args: unknown[]) => importSuiteCases(...args),
  downloadFlowCaseTemplate: (...args: unknown[]) => downloadFlowCaseTemplate(...args),
  downloadSuiteExport: (...args: unknown[]) => downloadSuiteExport(...args),
}));

const { CaseFileActions } = await import('./CaseFileActions');

function renderActions(onImported = vi.fn()) {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <CaseFileActions suiteId="s1" flowId="flow-1" hasCases onImported={onImported} />
    </QueryClientProvider>,
  );
  return onImported;
}

function pickFile(content: string) {
  const file = new File([content], 'tests.yaml', { type: 'application/yaml' });
  fireEvent.change(screen.getByLabelText('Test cases file'), { target: { files: [file] } });
}

describe('CaseFileActions', () => {
  beforeEach(() => {
    importSuiteCases.mockReset();
    downloadFlowCaseTemplate.mockReset().mockResolvedValue(undefined);
    downloadSuiteExport.mockReset().mockResolvedValue(undefined);
  });

  it('downloads the template and exports the suite', async () => {
    renderActions();
    fireEvent.click(screen.getByRole('button', { name: 'Download template' }));
    fireEvent.click(screen.getByRole('button', { name: 'Export' }));
    await waitFor(() => expect(downloadFlowCaseTemplate).toHaveBeenCalledWith('flow-1'));
    expect(downloadSuiteExport).toHaveBeenCalledWith('s1');
  });

  it('previews an import, then writes it', async () => {
    importSuiteCases
      .mockResolvedValueOnce({ created: ['Order 43'], updated: ['Order 42'], warnings: ['Written against another version'], dry_run: true })
      .mockResolvedValueOnce({ created: ['Order 43'], updated: ['Order 42'], warnings: [], dry_run: false });
    const onImported = renderActions();
    pickFile('apiVersion: tamtree.dev/v1');

    expect(await screen.findByText('Adds · 1')).toBeInTheDocument();
    expect(screen.getByText('Replaces · 1')).toBeInTheDocument();
    expect(screen.getByText('Written against another version')).toBeInTheDocument();
    expect(importSuiteCases).toHaveBeenCalledWith('s1', 'apiVersion: tamtree.dev/v1', true);

    fireEvent.click(screen.getByRole('button', { name: 'Import cases' }));
    await waitFor(() => expect(onImported).toHaveBeenCalled());
    expect(importSuiteCases).toHaveBeenLastCalledWith('s1', 'apiVersion: tamtree.dev/v1', false);
  });

  it('lists every problem in a file and offers no import', async () => {
    importSuiteCases.mockRejectedValueOnce(
      new ApiError(422, {
        code: 'invalid_file',
        message: 'the file has problems; nothing was imported',
        detail: ['cases[0] "A" → assertions[0]: unknown type', 'cases[1] "A" → name: same name'],
      }),
    );
    renderActions();
    pickFile('bad');

    expect(await screen.findByText('the file has problems; nothing was imported')).toBeInTheDocument();
    expect(screen.getByText('cases[1] "A" → name: same name')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Import cases' })).toBeDisabled();
  });
});
