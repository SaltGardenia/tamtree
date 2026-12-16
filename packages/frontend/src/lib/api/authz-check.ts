/**
 * authz: `POST /api/authz/check`, batched. Every `useCan(permission,
 * resource)` that renders in the same tick shares one request (up to the
 * server's 200 items); each answer is then cached by react-query under its own
 * key. Only called when the session is `resource_scoped`: under the core's
 * role table `MeOut.permissions` already answers everything.
 */

import { api } from './api';

export interface ResourceTarget {
  type: string;
  id: string;
}

interface CheckItem {
  permission: string;
  resource_type: string;
  resource_id: string;
}

interface Pending {
  item: CheckItem;
  resolve: (allowed: boolean) => void;
  reject: (error: unknown) => void;
}

const MAX_ITEMS = 200;
let queue: Pending[] = [];
let scheduled = false;

async function flush(): Promise<void> {
  const batch = queue;
  queue = [];
  scheduled = false;
  for (let start = 0; start < batch.length; start += MAX_ITEMS) {
    const chunk = batch.slice(start, start + MAX_ITEMS);
    try {
      const { results } = await api<{ results: boolean[] }>('/api/authz/check', {
        method: 'POST',
        body: { items: chunk.map((pending) => pending.item) },
      });
      chunk.forEach((pending, index) => pending.resolve(results[index] ?? false));
    } catch (error) {
      chunk.forEach((pending) => pending.reject(error));
    }
  }
}

/** Whether `permission` holds on `resource`, asked together with the other
 *  checks made in the same tick. */
export function checkAccess(permission: string, resource: ResourceTarget): Promise<boolean> {
  return new Promise((resolve, reject) => {
    queue.push({
      item: { permission, resource_type: resource.type, resource_id: resource.id },
      resolve,
      reject,
    });
    if (!scheduled) {
      scheduled = true;
      queueMicrotask(() => void flush());
    }
  });
}
