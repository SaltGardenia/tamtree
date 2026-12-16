/**
 * Studio API client for the session-authenticated `/api` surface.
 *
 * - Cookies ride along (`credentials: same-origin`); never used for `/v1`.
 * - Every state-changing request carries `X-Tamtree-Client: studio` — its
 *   presence forces a CORS preflight, which SameSite=Lax plus the locked
 *   CORS origin then protects.
 * - error envelopes parse into a typed `ApiError`.
 */

export interface ApiErrorBody {
  code: string;
  message: string;
  detail?: unknown;
  /**
   * RFC 9457 Problem Details, one per defect, when the server refused a
   * flow definition. Carries the taxonomy code and the node/field the
   * defect sits on — the same vocabulary a failed run's banner speaks, so the
   * editor can chip a rejected publish the way it chips a failed run.
   */
  issues?: unknown;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly detail?: unknown;
  readonly issues?: unknown;

  constructor(status: number, body: ApiErrorBody) {
    super(body.message);
    this.status = status;
    this.code = body.code;
    this.detail = body.detail;
    this.issues = body.issues;
  }
}

/** Plain-language copy when rejects a new run at the budget gate. */
export const BUDGET_EXCEEDED_MESSAGE = 'Monthly budget reached';

/**
 * The budget's other refusal: too many calls this month could not be priced, so
 * their spend is uncappable. Distinct copy because the fix is distinct — the
 * cap is not the problem, the missing price rows are.
 */
export const UNPRICED_BLOCKED_MESSAGE = 'Too much unpriced spend to run safely';

/** Chat midturn message: five messages already wait behind the turn. */
export const QUEUE_FULL_MESSAGE =
  'Five messages are already waiting for the crew. Send this one once it catches up.';

export function runTriggerErrorMessage(cause: unknown): string {
  if (cause instanceof ApiError && cause.code === 'budget_exceeded') {
    return BUDGET_EXCEEDED_MESSAGE;
  }
  if (cause instanceof ApiError && cause.code === 'unpriced_spend_blocked') {
    return UNPRICED_BLOCKED_MESSAGE;
  }
  if (cause instanceof ApiError && cause.code === 'conversation_queue_full') {
    return QUEUE_FULL_MESSAGE;
  }
  return cause instanceof Error ? cause.message : 'Something went wrong.';
}

const MUTATING = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);

export async function api<T>(
  path: string,
  options: { method?: string; body?: unknown; headers?: Record<string, string> } = {},
): Promise<T> {
  const method = options.method ?? 'GET';
  const headers: Record<string, string> = { ...options.headers };
  if (MUTATING.has(method)) headers['X-Tamtree-Client'] = 'studio';
  if (options.body !== undefined) headers['Content-Type'] = 'application/json';

  const response = await fetch(path, {
    method,
    headers,
    credentials: 'same-origin',
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
  });

  if (!response.ok) {
    let body: ApiErrorBody = { code: 'internal', message: response.statusText };
    try {
      const parsed = (await response.json()) as { error?: ApiErrorBody };
      if (parsed.error?.code) body = parsed.error;
    } catch {
      // non-JSON error body: keep the status-text fallback
    }
    throw new ApiError(response.status, body);
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}
