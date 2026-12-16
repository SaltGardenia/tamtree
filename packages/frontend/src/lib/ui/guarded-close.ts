/**
 * Wrap a close handler so it confirms before discarding unsaved work. Used by
 * create/edit drawers where an accidental overlay-click or Escape would
 * otherwise throw away a partly-filled form. When `dirty` is false the close
 * happens immediately; when true the user must confirm.
 */
export function guardedClose(dirty: boolean, close: () => void): () => void {
  return () => {
    if (dirty && !window.confirm('Discard unsaved changes?')) return;
    close();
  };
}
