import { useEffect } from 'react';

/**
 * Ref-counted body-scroll lock shared by the overlay components (Modal,
 * SlidePanel). Counting matters when overlays stack — e.g. a Modal opening
 * over a SlidePanel: the page must stay locked until the *last* overlay closes,
 * and the original overflow is captured once (before any lock) and restored
 * once (after all locks release), rather than each overlay snapshotting the
 * already-locked value.
 */
let lockCount = 0;
let savedOverflow = '';

/** Lock body scroll while `active` is true; unlocks when the last holder releases. */
export function useBodyScrollLock(active: boolean) {
  useEffect(() => {
    if (!active) return;
    if (lockCount === 0) {
      savedOverflow = document.body.style.overflow;
      document.body.style.overflow = 'hidden';
    }
    lockCount += 1;
    return () => {
      lockCount = Math.max(0, lockCount - 1);
      if (lockCount === 0) document.body.style.overflow = savedOverflow;
    };
  }, [active]);
}
