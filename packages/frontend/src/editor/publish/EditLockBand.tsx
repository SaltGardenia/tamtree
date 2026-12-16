/**
 * EditLockBand — "Alice is editing · read-only".
 *
 * Shown above a canvas that is read-only because another tab holds the flow's
 * edit lock (`useEditLock`). It names who, and offers **Take over editing**
 * once they have stopped (the lock is stale) — or at any time to an admin.
 * Taking over reloads the latest draft: whatever they saved last.
 */
import { Lock } from 'lucide-react';

import { Button, Timestamp } from '../../components/ui';
import type { EditLock } from '../../lib/api/flows';

export function EditLockBand({
  lock,
  canTakeOver,
  takingOver,
  error,
  onTakeOver,
}: {
  lock: EditLock;
  canTakeOver: boolean;
  takingOver: boolean;
  error: string | null;
  onTakeOver: () => void;
}) {
  const name = lock.holder?.name || 'Someone';
  return (
    <div
      role="status"
      data-testid="edit-lock-band"
      className="flex min-h-11 items-center gap-3 border-b border-line bg-surface-2 px-3 py-1.5 text-sm"
    >
      <Lock size={16} aria-hidden className="shrink-0 text-ink-3" />
      <span className="min-w-0 flex-1 truncate">
        <span className="font-semibold text-ink">{name} is editing</span>
        <span className="text-ink-3"> · read-only</span>
        {lock.stale && lock.renewed_at && (
          <span className="text-ink-3"> · last active <Timestamp iso={lock.renewed_at} /></span>
        )}
      </span>
      {error && <span className="shrink-0 text-xs text-danger-ink">{error}</span>}
      <Button
        size="sm"
        variant="secondary"
        disabled={!canTakeOver || takingOver}
        onClick={onTakeOver}
        title={
          canTakeOver
            ? 'Edit this workflow yourself — the latest saved draft loads first'
            : `You can take over once ${name} stops editing`
        }
      >
        {takingOver ? 'Taking over…' : 'Take over editing'}
      </Button>
    </div>
  );
}
