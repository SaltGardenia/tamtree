/**
 * Client-side pinning (issue 7, owner decision 3): `localStorage`
 * only, no backend, no migration, no server-side notion of "pinned" at all.
 * Generic over entity kind from the start (the issue says "or any other
 * listing"), keyed by workspace so switching workspaces never leaks another
 * workspace's pins; only the agents listing wires this in this phase.
 */

import { useCallback, useEffect, useState } from 'react';

import { useSession } from '../session';

function storageKey(workspaceId: string, kind: string): string {
  return `tamtree:pinned:${workspaceId}:${kind}`;
}

function readPinned(key: string): Set<string> {
  try {
    const raw = localStorage.getItem(key);
    if (!raw) return new Set();
    const parsed: unknown = JSON.parse(raw);
    return Array.isArray(parsed) ? new Set(parsed.filter((v) => typeof v === 'string')) : new Set();
  } catch {
    // Private mode, quota exceeded, corrupt JSON: degrade to no pins, never throw.
    return new Set();
  }
}

function writePinned(key: string, ids: Set<string>): void {
  try {
    localStorage.setItem(key, JSON.stringify(Array.from(ids)));
  } catch {
    // Storage unavailable: the toggle still applies for this render, it just
    // won't survive a reload.
  }
}

export interface UsePinned {
  pinned: Set<string>;
  toggle: (id: string) => void;
  /** Drops ids that no longer match anything in `validIds` — call once a
   *  listing has loaded. Pinning a since-deleted entity is harmless (it just
   *  never matches), so this is opportunistic cleanup, not correctness. */
  prune: (validIds: Iterable<string>) => void;
}

export function usePinned(kind: string): UsePinned {
  const { data: user } = useSession();
  const key = user ? storageKey(user.workspace_id, kind) : null;
  const [pinned, setPinned] = useState<Set<string>>(() => (key ? readPinned(key) : new Set()));

  // Workspace switch (clears the query cache, so `key` changes once the
  // new session lands) must re-read this workspace's own pins, not keep the
  // previous workspace's Set around.
  useEffect(() => {
    setPinned(key ? readPinned(key) : new Set());
  }, [key]);

  const toggle = useCallback(
    (id: string) => {
      if (!key) return;
      setPinned((prev) => {
        const next = new Set(prev);
        if (next.has(id)) next.delete(id);
        else next.add(id);
        writePinned(key, next);
        return next;
      });
    },
    [key],
  );

  const prune = useCallback(
    (validIds: Iterable<string>) => {
      if (!key) return;
      const valid = new Set(validIds);
      setPinned((prev) => {
        if (Array.from(prev).every((id) => valid.has(id))) return prev;
        const next = new Set(Array.from(prev).filter((id) => valid.has(id)));
        writePinned(key, next);
        return next;
      });
    },
    [key],
  );

  return { pinned, toggle, prune };
}
