/**
 * PageActions — the right-aligned cluster of buttons that sits on a page's
 * title row, in one fixed order.
 *
 * Two things live in this file, and only the second one is interesting.
 *
 * The first is a flex row: `justify-end`, `gap-2`, `shrink-0`, wraps under the
 * title on a narrow viewport. `PageHeader` had that row inlined; it now renders
 * its `actions` through here, so the in-page hero and the shell header's action
 * slot cannot drift apart in spacing.
 *
 * The second is the **order**, which is the reason this is a component rather
 * than a class string somebody copies:
 *
 *   named secondary actions → overflow menu → primary
 *
 * Primary last, hard against the right edge, one per page. The eye lands on the
 * end of the cluster and every page puts the same kind of thing there, which is
 * what makes a header row scannable without reading it. An overflow `⋯` goes
 * immediately before the primary — it is where the actions too rare or too
 * destructive to spend a button on live, and it must not separate the primary
 * from the edge.
 *
 * Back is deliberately **not** part of the cluster. The reference layout this
 * was adapted from spends a button on "← Back to Events"; Tamtree's shell
 * header already turns the page title into a back link (`usePageHeader({ back
 * })`), and a second one in the action row would be two affordances for one
 * navigation, on the same line, three inches apart.
 *
 * The component cannot enforce the order — children arrive as an opaque node —
 * so this comment is the enforcement. Reviewers: check the last child.
 */

import type { ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';
import { ButtonSizeProvider, type ButtonSize } from './button';

export interface PageActionsProps {
  /** Buttons in cluster order: secondaries, then any overflow menu, then the
   *  single primary. */
  children: ReactNode;
  /** The size the buttons in this cluster take unless they name one of their
   *  own. `PageHeader` drives it: `lg` on the hero at rest, `md` once the hero
   *  condenses. Left unset the buttons keep their own default. */
  size?: ButtonSize;
  className?: string;
}

export function PageActions({ children, size, className }: PageActionsProps) {
  return (
    <div
      className={cn(
        // `max-w-full`: `shrink-0` alone holds the cluster at its content
        // width, so on a phone three buttons ran off the edge instead of
        // wrapping (found at 390px).
        'flex max-w-full shrink-0 flex-wrap items-center justify-end gap-2',
        className,
      )}
    >
      <ButtonSizeProvider size={size}>{children}</ButtonSizeProvider>
    </div>
  );
}
