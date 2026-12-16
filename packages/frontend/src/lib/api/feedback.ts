/**
 * Feedback client: what real users thought of runs. Negative ratings
 * (≤ 2) were auto-seeded as eval cases server-side — `seeded_case_id` marks
 * the loop already closed for that row.
 */

import { api } from './api';

export interface FeedbackItem {
  id: string;
  run_id: string;
  flow_id: string;
  rating: number;
  comment: string;
  seeded_case_id: string | null;
  created_at: string;
  /** `studio` is a builder's thumb from the editor, `end_user` the rest. */
  source?: 'end_user' | 'studio';
  author_user_id?: string | null;
}

export const listFeedback = (
  filters: { flow_id?: string; source?: 'end_user' | 'studio'; limit?: number } = {},
) => {
  const query = new URLSearchParams(
    Object.entries(filters)
      .filter(([, value]) => value != null)
      .map(([key, value]) => [key, String(value)]),
  ).toString();
  return api<{ items: FeedbackItem[] }>(`/api/feedback${query ? `?${query}` : ''}`);
};

/** Every rating left on one run, newest first: the first is its thumb. */
export const runFeedbackKey = (runId: string) => ['run-feedback', runId] as const;

export const listRunFeedback = (runId: string) =>
  api<{ items: FeedbackItem[] }>(`/api/runs/${runId}/feedback`);

/** A builder's thumb (5 up, 1 down) and note on a run. Append-only: a
 *  changed mind is a new row. Never seeds an eval case. */
export const leaveRunFeedback = (runId: string, body: { rating: number; comment?: string }) =>
  api<FeedbackItem>(`/api/runs/${runId}/feedback`, { method: 'POST', body });
