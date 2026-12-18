import { useCallback, useEffect, useState, type ReactNode } from "react";

import { AskBubble } from "./AskBubble";
import { AskDrawer } from "./AskDrawer";
import type { AskRequest } from "./request";

/**
 * Ask in the app shell: the drawer's open state, the question it was opened
 * with, ⌘J / Ctrl-J, and the corner bubble. `full` is whether the page shows
 * the full shell: only there do the bubble and the shortcut appear, since the
 * canvas keeps the corner for its own controls and a focus page has asked for
 * nothing around it.
 */
export function useAskLayer(
  full: boolean,
  path: string,
): { openAsk: (request?: AskRequest) => void; askLayer: ReactNode } {
  const [askOpen, setAskOpen] = useState(false);
  const [askRequest, setAskRequest] = useState<AskRequest | undefined>(
    undefined,
  );
  /* A fresh object every open, so the drawer re-reads the question even
     when the same chip is clicked twice. */
  const openAsk = useCallback((request?: AskRequest) => {
    setAskRequest(request ? { ...request } : undefined);
    setAskOpen(true);
  }, []);
  /* ⌘J / Ctrl-J toggles Ask wherever its bubble shows (⌘K is search). */
  useEffect(() => {
    if (!full) return undefined;
    const onKey = (event: KeyboardEvent) => {
      if (
        (event.metaKey || event.ctrlKey) &&
        !event.shiftKey &&
        event.key.toLowerCase() === "j"
      ) {
        event.preventDefault();
        setAskOpen((open) => {
          if (!open) setAskRequest(undefined);
          return !open;
        });
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [full]);
  const askLayer = (
    <>
      {!askOpen && full && <AskBubble onOpen={() => openAsk()} />}
      <AskDrawer
        isOpen={askOpen}
        onClose={() => setAskOpen(false)}
        request={askRequest}
        page={{ path }}
      />
    </>
  );
  return { openAsk, askLayer };
}
