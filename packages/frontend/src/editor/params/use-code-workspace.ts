import { useCallback, useEffect, useRef, useState } from 'react';

import { useEscapeLayer } from '../canvas/keyboard';

/** The Code step's ⌘E workspace: its open flag, the chord that toggles it and
 *  Esc that closes it. Moved out of `ParamPanel` unchanged. */
export function useCodeWorkspace(stepId: string | undefined, isCodeStep: boolean) {
  /* The code workspace's open flag, and the two keys that move it.
     Declared before the early return so the hook order stays unconditional, and
     inert on every step but a Code step.

     It lives here rather than on the canvas because everything the workspace
     needs — the code, the run, the commit boundary — is already here. What the
     canvas owns is *where* it mounts (`overlayHost`), which is a layout fact
     and the only thing that had to be passed down. */
  const [workspaceOpen, setWorkspaceOpen] = useState(false);

  /* Per step and transient: selecting another step leaves the workspace, the
     same way it leaves everything else about the step you were editing. */
  const workspaceStep = useRef(stepId);
  if (workspaceStep.current !== stepId) {
    workspaceStep.current = stepId;
    if (workspaceOpen) setWorkspaceOpen(false);
  }

  useEffect(() => {
    if (!isCodeStep) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (!(event.metaKey || event.ctrlKey) || event.shiftKey || event.altKey) return;
      if (event.key.toLowerCase() !== 'e') return;
      /* Deliberately **not** guarded by `isEditableTarget`: the chord's whole
         job is to be pressable from inside the editor you are typing in, which
         is the state the modifier vocabulary exists to survive. */
      event.preventDefault();
      setWorkspaceOpen((open) => !open);
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [isCodeStep]);

  useEscapeLayer(
    'code-workspace',
    useCallback(() => {
      if (!workspaceOpen) return false;
      setWorkspaceOpen(false);
      return true;
    }, [workspaceOpen]),
  );
  return { workspaceOpen, setWorkspaceOpen };
}
