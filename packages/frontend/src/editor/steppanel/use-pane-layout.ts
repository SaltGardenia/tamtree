import { useCallback, useEffect, useState } from 'react';

import {
  type PaneId,
  type PaneLayout,
  paneForShortcut,
  readPaneLayout,
  togglePane,
  writePaneLayout,
} from './workbench-layout';

/** Which of the workbench's three panes are open, remembered across steps,
 *  and the ⌘1 / ⌘2 / ⌘3 keys that fold them. Moved out of `StepWorkbench`. */
export function usePaneLayout(isFirstStep: boolean | undefined) {
  const [storedLayout, setLayout] = useState<PaneLayout>(readPaneLayout);
  // A step with nothing wired in has no input to show: its Input pane starts
  // as a spine, opened only on request and never written to the remembered
  // layout (the next step with an input should still get its pane).
  const [emptyInputOpen, setEmptyInputOpen] = useState(false);
  const layout: PaneLayout = isFirstStep ? { ...storedLayout, input: emptyInputOpen } : storedLayout;
  const toggle = useCallback(
    (pane: PaneId) => {
      if (pane === 'input' && isFirstStep) {
        setEmptyInputOpen((open) => !open);
        return;
      }
      setLayout((current) => {
        const next = togglePane(current, pane);
        writePaneLayout(next);
        return next;
      });
    },
    [isFirstStep],
  );

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const pane = paneForShortcut(event);
      if (!pane) return;
      event.preventDefault();
      toggle(pane);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [toggle]);

  return { layout, toggle, setLayout };
}
