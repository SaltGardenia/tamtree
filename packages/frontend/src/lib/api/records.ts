/**
 * sheet-records — the Records steps' one studio lookup: what a list holds
 * before anything runs (its tabs, its columns, what the step's conditions
 * match right now, and the next few records in the order they would be taken).
 */
import { api } from './api';

export interface RecordColumn {
  name: string;
  type: 'text' | 'number' | 'date' | 'boolean' | 'choice';
  choices: string[] | null;
}

export interface RecordFilter {
  column: string;
  op: string;
  value?: unknown;
}

export interface RecordSort {
  column: string;
  direction?: 'asc' | 'desc';
}

export interface RecordsInspectRequest {
  source: string;
  credentialId: string | null;
  location: Record<string, unknown>;
  filters?: RecordFilter[];
  match?: 'all' | 'any';
  sort?: RecordSort[];
  keyColumn?: string | null;
}

export interface RecordsInspection {
  lists: string[];
  selected: string | null;
  columns: RecordColumn[];
  fingerprint: string | null;
  matched: number | null;
  preview: { fields: Record<string, unknown>; row: number | null; held: boolean }[];
  skipped_filters: number;
  /** The source's refusal ("Share it with … as an Editor."), said beside the
   *  field that fixes it. Never a 4xx. */
  error: string | null;
}

/** Which connection types each source accepts, in the order the step prefers
 *  them. Mirrors each source's `credential_types`. */
export const RECORD_SOURCE_CONNECTIONS: Record<string, string[]> = {
  google_sheets: ['google_service_account', 'google_workspace_bot', 'google_api'],
};

export function inspectRecords(request: RecordsInspectRequest): Promise<RecordsInspection> {
  return api<RecordsInspection>('/api/records/inspect', {
    method: 'POST',
    body: {
      source: request.source,
      credential_id: request.credentialId,
      location: request.location,
      filters: request.filters ?? [],
      match: request.match ?? 'all',
      sort: request.sort ?? [],
      key_column: request.keyColumn || null,
    },
  });
}
