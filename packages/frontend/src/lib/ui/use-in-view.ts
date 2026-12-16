import { useEffect, useRef, useState } from 'react';

/**
 * Gates expensive work (a fetch, a heavy render) behind the element
 * actually approaching the viewport, instead of paying for it on every page
 * load. Fires once — the observer disconnects itself on the first
 * intersection, so scrolling the element back out of view never re-triggers
 * it (a page that lazy-loads once should not lazy-*unload*).
 */
export function useInView<T extends Element>(rootMargin = '0px') {
  const ref = useRef<T | null>(null);
  const [inView, setInView] = useState(false);

  useEffect(() => {
    if (inView) return;
    const node = ref.current;
    if (!node) return;

    const observer = new IntersectionObserver(
      (entries) => {
        if (entries[0]?.isIntersecting) {
          setInView(true);
          observer.disconnect();
        }
      },
      { rootMargin },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [inView, rootMargin]);

  return { ref, inView } as const;
}
