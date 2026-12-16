/**
 * NavCard — a card whose whole job is "go here": a brand-soft icon wash, a
 * name, one plain line about what is behind it, and a chevron. The Settings hub
 * is a grid of these; any index page that fans out to a handful of destinations
 * wants the same card.
 *
 * **Not `EntityCard`.** That one carries a *record* — badges, chips, metrics, a
 * footer, hover-revealed actions, a status edge — and is sized for it (a 128px
 * floor). A destination has none of that, and the two kept diverging when one
 * component tried to be both: the settings cards wanted no status edge, no
 * actions, a tighter box and a chevron the badge slot had to be talked into.
 *
 * The construction is the one `EntityCard` proved and for the same reasons: the
 * *title* is the link, stretched over the whole card with `after:inset-0`, so
 * the card is clickable everywhere while a screen reader gets one link named by
 * the heading it reads. Never nest a `<button>` in an `<a>`; this is how a
 * whole-card target is done without that.
 *
 * The mock this comes from floats these on a soft drop shadow. Here they are
 * hairline panels lifted by `.card-emboss` on hover, like every other clickable
 * card: elevation in Meridian means something genuinely floating (rule 04), and
 * a grid where every card is raised ranks nothing.
 *
 * For a card that *opens in place* rather than navigating, use `Disclosure` —
 * it is the same shape built on `<details>`/`<summary>`, which is what keeps the
 * expanded state honest for assistive tech.
 */

import { ChevronRight, type LucideIcon } from 'lucide-react';
import type { ReactNode } from 'react';
import { Link } from 'react-router';

import { IconChip, type IconChipTone } from './icon-chip';
import { cn } from '../../lib/ui/utils';

export interface NavCardProps {
  /** Where the card goes. */
  to: string;
  icon: LucideIcon;
  /** Defaults to `brand`. Give it a status tone only when the destination's
   *  state is genuinely that — the wash is not decoration. */
  tone?: IconChipTone;
  title: ReactNode;
  /** One line, two at most — what you would say if asked "what's in there?".
   *  Clamped at two so a long one cannot set the row's height on its own. */
  description?: ReactNode;
  /** A trailing element on the title line, before the chevron (e.g. a `Badge`
   *  reading "Beta", a `CountChip`). */
  badge?: ReactNode;
  className?: string;
}

export function NavCard({
  to,
  icon,
  tone = 'brand',
  title,
  description,
  badge,
  className,
}: NavCardProps) {
  return (
    <div
      className={cn(
        'group relative flex items-start gap-4 rounded border border-line bg-surface p-5',
        // Same clock and easing as the button and `EntityCard`: the border firms
        // up and the card lifts a pixel on a lit top edge.
        'card-emboss transition-[border-color,box-shadow,transform] duration-[110ms] ease-[cubic-bezier(0.2,0.6,0.3,1)] hover:border-line-strong',
        className,
      )}
    >
      <IconChip icon={icon} tone={tone} size={44} />
      <div className="min-w-0 flex-1">
        <div className="flex items-start gap-2">
          <Link
            to={to}
            className="min-w-0 flex-1 text-base font-semibold text-ink after:absolute after:inset-0 after:content-[''] hover:underline"
          >
            {title}
          </Link>
          {badge}
          <ChevronRight
            aria-hidden
            className="mt-0.5 size-4 shrink-0 text-ink-3 transition-transform group-hover:translate-x-0.5 group-hover:text-ink-2"
          />
        </div>
        {description && (
          <p className="mt-1 line-clamp-2 text-sm text-ink-3">{description}</p>
        )}
      </div>
    </div>
  );
}
