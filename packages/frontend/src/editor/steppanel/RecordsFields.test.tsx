import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';

import type { RecordsInspection } from '../../lib/api/records';
import { CARD_INVENTORY } from './card-inventory';
import {
  filtersOf,
  RecordConditionsRow,
  RecordsListRow,
  RecordsPreview,
  recordsCredentialId,
  recordsPreviewSummary,
  sortOf,
} from './RecordsFields';

vi.mock('../../lib/api/records', async (original) => ({
  ...(await original<typeof import('../../lib/api/records')>()),
  inspectRecords: vi.fn(),
}));

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

const INSPECTION: RecordsInspection = {
  lists: ['Videos', 'Archive'],
  selected: 'Videos',
  columns: [
    { name: 'Title', type: 'text', choices: null },
    { name: 'Status', type: 'choice', choices: ['TODO', 'DONE'] },
  ],
  fingerprint: 'abc',
  matched: 2,
  preview: [
    { fields: { Title: 'Cocoa', Status: 'TODO' }, row: 4, held: true },
    { fields: { Title: 'Coffee', Status: 'TODO' }, row: 2, held: false },
  ],
  skipped_filters: 0,
  error: null,
};

describe('reading the stored params', () => {
  it('reads conditions leniently, defaulting the operator to "is"', () => {
    expect(filtersOf([{ column: 'Status', value: 'TODO' }, 'junk', null])).toEqual([
      { column: 'Status', op: 'eq', value: 'TODO' },
    ]);
    expect(filtersOf('{{ $json.filters }}')).toEqual([]);
  });

  it('reads an order given as a bare column name', () => {
    expect(sortOf(['Order', { column: 'Date', direction: 'desc' }])).toEqual([
      { column: 'Order', direction: 'asc' },
      { column: 'Date', direction: 'desc' },
    ]);
  });

  it('prefers a service account over a Google account', () => {
    expect(
      recordsCredentialId('google_sheets', { google_api: 'oauth-1', google_service_account: 'sa-1' }),
    ).toBe('sa-1');
    expect(recordsCredentialId('google_sheets', {})).toBeNull();
  });
});

describe('what the step would take', () => {
  it('names the next record a run would take, skipping one another run holds', () => {
    expect(recordsPreviewSummary(INSPECTION, 'tamtree.records_claim')).toBe(
      '2 records match · next is row 2, Coffee',
    );
    expect(recordsPreviewSummary(INSPECTION, 'tamtree.records_find')).toBe('2 records match');
  });

  it('says calmly when nothing matches', () => {
    expect(recordsPreviewSummary({ ...INSPECTION, matched: 0, preview: [] }, 'tamtree.records_claim')).toBe(
      'Nothing matches right now',
    );
  });

  it('shows a refusal where the preview would be', () => {
    wrap(
      <RecordsPreview
        inspection={{ ...INSPECTION, error: 'Share it with bot@x.iam.gserviceaccount.com as an Editor.' }}
        isFetching={false}
        enabled
        nodeType="tamtree.records_claim"
      />,
    );
    expect(screen.getByText(/Share it with bot@x/)).toBeTruthy();
  });

  it('marks a record another run holds as taken', () => {
    wrap(<RecordsPreview inspection={INSPECTION} isFetching={false} enabled nodeType="tamtree.records_claim" />);
    expect(screen.getByText('taken')).toBeTruthy();
    expect(screen.getByText('row 4')).toBeTruthy();
  });

  it('asks for a connection and a link before reading anything', () => {
    wrap(<RecordsPreview inspection={undefined} isFetching={false} enabled={false} nodeType="tamtree.records_find" />);
    expect(screen.getByText(/paste the spreadsheet’s link/)).toBeTruthy();
  });
});

describe('the list', () => {
  it('asks for a connection first', () => {
    wrap(
      <RecordsListRow label="List" value={{}} inspection={undefined} credentialId={null} onChange={() => {}} />,
    );
    expect(screen.getByText(/Choose a connection above/)).toBeTruthy();
  });

  it('keeps the tab when the link changes', () => {
    const onChange = vi.fn();
    wrap(
      <RecordsListRow
        label="List"
        value={{ spreadsheet: '', sheet: 'Videos' }}
        inspection={undefined}
        credentialId="sa-1"
        onChange={onChange}
      />,
    );
    fireEvent.change(screen.getByLabelText('Spreadsheet link'), {
      target: { value: 'https://docs.google.com/spreadsheets/d/abc/edit' },
    });
    expect(onChange).toHaveBeenCalledWith({
      spreadsheet: 'https://docs.google.com/spreadsheets/d/abc/edit',
      sheet: 'Videos',
    });
  });
});

describe('the linked spreadsheet (redesign)', () => {
  const link = 'https://docs.google.com/spreadsheets/d/1AbCdEfGhIjKlMnOpQrS/edit#gid=0';

  it('shows a sheet that answered as the resource, with the link behind Change', () => {
    wrap(
      <RecordsListRow
        label="List"
        value={{ spreadsheet: link, sheet: 'Videos' }}
        inspection={INSPECTION}
        credentialId="sa-1"
        onChange={() => {}}
      />,
    );
    const card = screen.getByTestId('linked-spreadsheet');
    expect(card).toHaveTextContent('Google Sheet · Videos');
    expect(card).toHaveTextContent('docs.google.com/spreadsheets/d/1AbCdEfGhI…');
    expect(screen.getByRole('link', { name: /Open/ })).toHaveAttribute('href', link);
    expect(screen.queryByLabelText('Spreadsheet link')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Change' }));
    expect(screen.getByLabelText('Spreadsheet link')).toHaveValue(link);
  });

  it('keeps the field while the sheet refuses', () => {
    wrap(
      <RecordsListRow
        label="List"
        value={{ spreadsheet: link }}
        inspection={{ ...INSPECTION, error: 'Share it with the service account.' }}
        credentialId="sa-1"
        onChange={() => {}}
      />,
    );
    expect(screen.getByLabelText('Spreadsheet link')).toBeInTheDocument();
  });
});

describe('conditions', () => {
  it('adds a condition on the first column', () => {
    const onChange = vi.fn();
    wrap(
      <RecordConditionsRow
        label="Only records where"
        columns={INSPECTION.columns}
        value={[]}
        onChange={onChange}
        expression={{ upstreamNames: [] }}
      />,
    );
    expect(screen.getByText(/every record counts/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /Add a condition/ }));
    expect(onChange).toHaveBeenCalledWith([{ column: 'Title', op: 'eq', value: '' }]);
  });

  it('removes a condition', () => {
    const onChange = vi.fn();
    wrap(
      <RecordConditionsRow
        label="Only records where"
        columns={INSPECTION.columns}
        value={[{ column: 'Status', op: 'eq', value: 'TODO' }]}
        onChange={onChange}
        expression={{ upstreamNames: [] }}
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Remove condition 1' }));
    expect(onChange).toHaveBeenCalledWith([]);
  });
});

describe('cards', () => {
  it('says what Take next record does when a run fails, folded away', () => {
    const card = CARD_INVENTORY['tamtree.records_claim'].find((spec) => spec.title === 'Taking and giving back');
    expect(card?.collapsible).toBe(true);
    expect(card?.summary?.({ claim_column: 'Status', if_run_fails: 'mark' })).toBe(
      'Status → In progress · marked failed if the run fails',
    );
    expect(card?.summary?.({})).toBe('Tracked by Tamtree · put back if the run fails');
  });

  it('names the tab once a sheet is chosen', () => {
    const list = CARD_INVENTORY['tamtree.records_find'][0];
    expect(list.summary?.({})).toBe('No spreadsheet chosen');
    expect(list.summary?.({ location: { spreadsheet: 'x', sheet: 'Videos' } })).toBe('Videos tab');
  });
});
