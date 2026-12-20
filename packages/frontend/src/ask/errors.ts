/**
 * Failures Ask can say something useful about. A failed turn with one of these
 * codes shows a card with the cause and the next step instead of a red bubble;
 * any other failure keeps the plain banner.
 */

import type { ChatItem } from '../editor/run/run';

export interface AskErrorAdvice {
  title: string;
  cause: string;
  /** Where the fix lives, when there is a page for it. */
  action?: { label: string; to: string };
}

const MODEL_KEY: AskErrorAdvice = {
  title: 'Ask cannot reach its model',
  cause:
    'The model provider refused the request: the key may be expired, missing or not allowed to use this model. Check the model profile, then retry.',
  action: { label: 'Open Models', to: '/models' },
};

const ADVICE: Record<string, AskErrorAdvice> = {
  'resource.model_access_denied': MODEL_KEY,
  'workflow.model_request_rejected': MODEL_KEY,
  'resource.model_not_found': {
    ...MODEL_KEY,
    title: 'Ask cannot find its model',
    cause:
      'The model profile names a model the provider does not offer this account. Pick another model, then retry.',
  },
  'workflow.cost_limit': {
    title: 'This turn reached its spending limit',
    cause:
      'A budget stopped the run before it finished. Raise the limit or wait for it to reset, then retry.',
    action: { label: 'Open Budgets', to: '/budgets' },
  },
  'platform.worker_misconfigured': {
    title: 'No worker is ready to run this',
    cause:
      'The worker that runs Ask is not set up correctly. Ask the person who runs this Tamtree to check it, then retry.',
  },
};

export function adviceFor(code: string | undefined): AskErrorAdvice | null {
  return code ? (ADVICE[code] ?? null) : null;
}

/**
 * Splits the failed banners Ask has advice for out of the thread. Repeats are
 * dropped so the same failure does not stack up message after message; the
 * card is returned only while the latest item is still that failure, so it goes
 * away once a later turn works.
 */
export function pullErrorCard(items: ChatItem[]): {
  items: ChatItem[];
  card: { advice: AskErrorAdvice; message: string } | null;
} {
  const known = (item: ChatItem) =>
    item.type === 'banner' &&
    item.status === 'failed' &&
    adviceFor(item.errorCode) !== null;
  const rest = items.filter((item) => !known(item));
  const last = items.at(-1);
  if (!last || last.type !== 'banner' || !known(last))
    return { items: rest, card: null };
  const advice = adviceFor(last.errorCode);
  return advice
    ? { items: rest, card: { advice, message: last.message ?? '' } }
    : { items: rest, card: null };
}
