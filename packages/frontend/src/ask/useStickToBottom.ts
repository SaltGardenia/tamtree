import { useCallback, useEffect, useRef, useState, type UIEvent } from 'react';

import type { RunProgress } from '../editor/run/run';

/** How close to the bottom (px) still counts as "at the bottom". */
const STICK_PX = 80;

/** A thread that follows new output only while the person is at the bottom:
 *  someone reading back up the thread is not yanked down by each event. */
export function useStickToBottom(progress: RunProgress | null) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const [atBottom, setAtBottom] = useState(true);
  const atBottomRef = useRef(atBottom);
  atBottomRef.current = atBottom;

  const toBottom = useCallback((smooth = false) => {
    const el = scrollRef.current;
    if (!el) return;
    if (typeof el.scrollTo === 'function') {
      el.scrollTo({ top: el.scrollHeight, behavior: smooth ? 'smooth' : 'auto' });
    } else el.scrollTop = el.scrollHeight;
  }, []);

  const lastItem = progress?.messages.at(-1);
  const lastText = lastItem?.type === 'assistant' ? lastItem.content.length : 0;
  useEffect(() => {
    if (atBottomRef.current) toBottom();
  }, [progress?.messages.length, lastText, progress?.awaitingHuman, toBottom]);

  const onScroll = useCallback((event: UIEvent<HTMLDivElement>) => {
    const el = event.currentTarget;
    setAtBottom(el.scrollHeight - el.scrollTop - el.clientHeight < STICK_PX);
  }, []);

  /** Follow again from now on; `jump` also scrolls down at once (smoothly). */
  const stick = useCallback(
    (jump = false) => {
      setAtBottom(true);
      atBottomRef.current = true;
      if (jump) toBottom(true);
    },
    [toBottom],
  );

  return { scrollRef, atBottom, onScroll, stick };
}
