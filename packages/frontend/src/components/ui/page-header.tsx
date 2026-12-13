/**
 * The hero at the top of a page: an optional back control, a metadata eyebrow,
 * the display title, a prose lede, and an action row.
 *
 * **Back sits on the title line, not above it.** It used to render "← {label}"
 * on its own row, and in that position it was unusable on the page it was for:
 * this hero condenses when scrolled, and the row folded away with the eyebrow,
 * so the affordance vanished at exactly the point in a long form where you
 * reach for it. Nothing in the tree passed the prop. Inline it survives the
 * collapse, costs no vertical space, and reads as part of the title it returns
 * from.
 *
 * It sits alongside the shell bar's breadcrumb (`usePageHeader({ back })`),
 * knowingly, and the two are not the same control. The trail says where this
 * record sits — "Agents › Support Lead" — at 13px, in grey, in app chrome,
 * three zones from the record; only its parent crumb is a link, and `07a20f1`
 * shrank it to that size precisely because a title-sized "← Agents" competed
 * with the page's own `<h1>` one line below. Which leaves the trail answering
 * "where am I" and nothing answering "take me back" at the size or the position
 * of the thing being read. This is that. The hook's `back` stays required — it
 * is what keeps `AppShell` from rendering a second `<h1>`.
 *
 * Task 5.1 (C1). Every detail page in the app rolls its own header today; this
 * is the shape the mock prescribes and the one they should all converge on.
 *
 * The title is 24px and the lede 12px, reduced on request
 * (2026-11-21) from 28px / 14px — the hero reads as orientation, not a banner.
 * The hero padding is `py-3` and the cluster `md` in both states, from
 * the 2026-11-21 enterprise-ui-polish pass (T4), which superseded the lede half
 * of D-AI14 (`text-lg`) and the `lg` cluster at rest: the hero kept its look and
 * lost its height, about 108px at rest down to about 82px, so a listing's first
 * screen shows rows rather than a banner.
 *
 * `sticky` pins the whole hero to the top of the scrolling region. Any page
 * frame long enough to scroll has the same problem: the primary leaves the
 * viewport, and a button you have to go looking for is a button people stop
 * pressing — so the title, the lede and the action cluster travel with the page.
 * On an editor that button is Save; on a listing it is `New {thing}`, and the
 * title is what still says which collection the rows under it belong to. The
 * band it paints runs the full width of the scroll column while the title and
 * the cluster stay in the page's own measure (see the bleed layer below), and
 * it pairs with `DETAIL_RAIL_SCROLLING`: two sticky columns fight over the same
 * strip of viewport, and the hero wins because it is the one holding the
 * primary.
 *
 * A listing pins its title row and **nothing below it**. The stat strip, the
 * toolbar and the tabs scroll away underneath: pinning those too means a second
 * bar agreeing on an offset that changes the moment this one condenses, and
 * three stacked bars leave a card grid reading through a letterbox.
 *
 * **A scrolled hero narrows.** At rest it is the full hero — eyebrow, title,
 * lede, actions. Once the page has moved a hero's height past it, it collapses
 * to a single bar: the eyebrow and the lede fold away, the title steps down one
 * notch, the padding halves. A form page spends most of its life scrolled, and
 * so does a listing a few pages deep; at full height this bar eats ~82px (more
 * with an eyebrow or a `below` row) of the viewport you are trying to read — while the only parts of it still doing
 * work down there are the title (which record, or which collection, am I in)
 * and the cluster (save it / make another one). The facts and the prose are
 * orientation you read once, on arrival.
 *
 * The collapse is animated rather than snapped because it is a size change on
 * something the eye is resting on. The page under it does *not* jump: a sticky
 * box still occupies its flow height, so losing 55px of hero would drag every
 * field upward — except that scroll anchoring takes that same 55px back out of
 * `scrollTop`, and the content stays exactly where it was. That compensation is
 * also the reason for the threshold in `useCondensed`; see there.
 */

import { ChevronLeft, ExternalLink } from 'lucide-react';
import { Children, cloneElement, isValidElement, useEffect, useRef, useState, type ReactNode, type RefObject } from 'react';
import { Link, useLocation } from 'react-router';

import { navIconFor } from '../../layouts/nav-map';
import { docsUrl } from '../../lib/docs';
import { cn } from '../../lib/utils';
import { buttonClass } from './button';
import { PageActions } from './page-actions';

export interface PageHeaderProps {
  /** A `<` control on the title line itself, before the record's name.
   *
   *  `label` is not drawn — it names the destination for the accessible name
   *  ("Back to Agents"), because at this size the glyph is the whole control.
   *  `onClick` runs before navigation, which is where a dirty-form page puts
   *  its confirm. */
  back?: { to: string; label: string; onClick?: (e: React.MouseEvent) => void };
  /** Small facts above the title — usually a `MetaBar`. Spans the whole hero,
   *  above the action cluster too, so it is not squeezed into the title's
   *  measure. Folds away once the hero has been scrolled past. */
  eyebrow?: ReactNode;
  title: ReactNode;
  /** **One** sentence in plain language, constrained to a readable measure.
   *  Folds away once the hero has been scrolled past.
   *
   *  One, not two: the lede is orientation, not documentation. It used to carry
   *  the whole explanation because nothing linked out, and the pages that took
   *  that furthest ran past 30 words — three wrapped lines pinned above the
   *  longest scroll in the product. `docs` is where the rest of it goes. */
  lede?: ReactNode;
  /** A documentation slug. Renders `Learn more ↗` inline at the end of the
   *  lede, opening `docsUrl(slug)` in a new tab.
   *
   *  Inline, inside the lede's own `<p>`, for two reasons: it costs no vertical
   *  space in a hero that is pinned over every page, and it folds and unfolds
   *  with the prose it belongs to rather than leaving a stray row behind when
   *  the hero condenses.
   *
   *  Needs a `lede` — with no paragraph to sit in there is nothing to render
   *  it in, and a bare "Learn more" under a title is a link with no subject.
   *  For **static** ledes only: the detail pages whose lede is the record's own
   *  click-to-edit description must not put a link inside an editable region. */
  docs?: string;
  /**
   * One more row of hero, under the lede, folding with it.
   *
   * For a **measure of the record itself** that belongs above the fold and
   * cannot be said in the lede's prose — `/runs/:id`'s segmented progress track
   * (§4.5) is what this exists for, and it is a picture of the run, not another
   * sentence about it.
   *
   * **It spans the hero, not the left column** — the one slot here that does.
   * The left column is the title's measure, sized by what is left after the
   * action cluster, and on a run with four buttons in it that is 600px of a
   * 1145px hero: a track drawn there stopped halfway across the page and read
   * as half a bar rather than as a whole run. The design draws it edge to edge
   * under the lede (`tamtreerundetail.html`, `.prog-track{flex:1}` inside a
   * full-width `.hero-in`), which is also the only width at which one segment
   * per step stays a segment. A prose lede has the opposite need and keeps its
   * `max-w`, so this is a property of the slot, not of the hero.
   *
   * Not a general escape hatch. Anything that is a *control* belongs in
   * `actions`, and anything that is a fact about the record belongs in
   * `eyebrow` or in the page's stat strip; a hero that grows a third slot per
   * page is a hero with no shape.
   */
  below?: ReactNode;
  /** Buttons, right-aligned on wide viewports and wrapped underneath on narrow.
   *  Rendered through `PageActions`, whose cluster order they must follow:
   *  secondaries, then any overflow menu, then the one primary, last. */
  actions?: ReactNode;
  /** Pin the hero to the top of the scroll region while the page moves under
   *  it, narrowing it to a bar once the page has scrolled past it. Detail,
   *  editor and listing pages all want it; on a listing it pins the title row
   *  and nothing below it. */
  sticky?: boolean;
  className?: string;
}

/** Every scroll container in the app scrolls its own box, not the document —
 *  `AppShell`'s `<main>` is the one under most pages — so "has the sticky
 *  header reached the top" is measured against that box, not the viewport. */
function nearestScroller(el: HTMLElement): HTMLElement | null {
  for (let node = el.parentElement; node; node = node.parentElement) {
    const { overflowY } = getComputedStyle(node);
    if (overflowY === 'auto' || overflowY === 'scroll' || overflowY === 'overlay') return node;
  }
  return null;
}

/**
 * True while the hero should be showing as a bar rather than as the full hero.
 *
 * The obvious rule — "condense as soon as it sticks" — flickers, and the reason
 * is worth writing down because it will catch the next person too.
 *
 * Collapsing removes ~55px of flow height from *above* the viewport, so the
 * browser's scroll anchoring compensates: it takes the same 55px back out of
 * `scrollTop` to hold the content still. That is exactly what we want visually,
 * and it is a feedback loop. Condense the moment the hero sticks and the
 * pullback drops `scrollTop` back below the point it sticks at — so it
 * un-sticks, expands, anchoring pushes `scrollTop` up again, and it sticks. At
 * 60fps. Measured on /agents/:id: 32 unstable frames and no settle anywhere in
 * the 55px band above the stick point, which is precisely "scrolling a little".
 *
 * So the two edges are held apart by more than the loop can move them:
 *
 *   condense once `scrollTop` is a **full hero height** past where it sticks
 *   expand    once it is not stuck at all
 *
 * The band is the whole hero, not the 55px it actually loses, because the hero
 * is the one number available without collapsing it first — and it is provably
 * enough: what the collapse gives back is always less than the full height (the
 * bar keeps some of it), so neither edge can ever be crossed by the pullback.
 * The leftover margin either way is the height of the bar, ~85px.
 *
 * Both numbers are measured, not declared. `stick` is how far the hero sits
 * from the top of its scroller, which is the page frame's padding plus whatever
 * a page puts above the hero — a constant this component does not own and
 * should not keep a second copy of. It is read while the hero is expanded and
 * not yet stuck, the only state in which it is visible. `full` is kept as a
 * high-water mark so a frame sampled mid-animation cannot shrink it: reading it
 * too large only delays the collapse, reading it too small is what would
 * reopen the loop.
 */
function useCondensed(ref: RefObject<HTMLElement | null>, enabled: boolean) {
  const [condensed, setCondensed] = useState(false);

  useEffect(() => {
    if (!enabled) {
      setCondensed(false);
      return;
    }
    const el = ref.current;
    if (!el) return;

    const scroller = nearestScroller(el);
    const target: HTMLElement | Window = scroller ?? window;
    let frame = 0;
    let stick = 0;
    let full = 0;
    let on = false;

    const measure = () => {
      frame = 0;
      const offset = scroller ? scroller.scrollTop : window.scrollY;
      const edge = scroller ? scroller.getBoundingClientRect().top : 0;
      const rect = el.getBoundingClientRect();

      if (!on) {
        // Both readings mean something only on the full hero, before it has
        // travelled: once it is stuck its top *is* the edge, and once it is a
        // bar its height is the bar's.
        if (rect.top - edge > 1) stick = offset + rect.top - edge;
        full = Math.max(full, rect.height);
      }

      // `full > 0` is not a formality. Anything that reports every rect as zero
      // — jsdom, a header rendered display:none — would otherwise satisfy
      // `offset >= stick + full` at rest and start out condensed.
      const next = on ? offset > stick : full > 0 && offset >= stick + full;
      if (next !== on) {
        on = next;
        setCondensed(next);
      }
    };
    // Scroll fires per frame; the read is a layout flush, so coalesce it.
    const onScroll = () => {
      if (!frame) frame = requestAnimationFrame(measure);
    };

    measure();
    target.addEventListener('scroll', onScroll, { passive: true });
    window.addEventListener('resize', onScroll, { passive: true });
    return () => {
      target.removeEventListener('scroll', onScroll);
      window.removeEventListener('resize', onScroll);
      if (frame) cancelAnimationFrame(frame);
    };
  }, [ref, enabled]);

  return condensed;
}

/** The grid-rows 0fr↔1fr collapse, which is the only way to transition to and
 *  from a content height nobody has measured. */
const HERO_FOLD =
  'grid transition-[grid-template-rows,opacity] duration-[var(--base)] [transition-timing-function:var(--ease)]';
const HERO_FOLD_OPEN = 'grid-rows-[1fr] opacity-100';
const HERO_FOLD_SHUT = 'grid-rows-[0fr] opacity-0';

/**
 * The title's initial, brand-coloured and one notch larger.
 *
 * `::first-letter` is the obvious way to draw this and it does not reach far
 * enough. A detail hero passes `title` as an element — an `IdentityTile` beside
 * the record's name, laid out with flex — and the pseudo-element applies to
 * neither a flex container nor the text inside one, so it styled every listing
 * and silently skipped every detail page. Splitting in the tree reaches both:
 * the first string in the title, at whatever depth it sits, hands its first
 * character to a span.
 *
 * Only that first string, and only its first non-space character. The walk
 * descends through `children` alone, never into what a child component
 * renders — which is what keeps an `IdentityTile`'s own initials out of it, and
 * why the cap lands on the record's name and not on the avatar beside it.
 *
 * Both halves stay inline, so the `<h1>`'s accessible name is still one
 * unbroken string: "expense-desk", not "e xpense-desk".
 *
 * `1.15em` scales with whatever the title is currently set at, so the cap rides
 * the 28px → 20px condense instead of fighting that font-size transition, and
 * against `leading-tight` (1.25) it stays inside the line box — the hero pays
 * no height for it. It is `--brand`, the accent itself, not `--brand-ink`:
 * the cap is large bold text (32px at rest, 23px condensed), held to 3:1, and
 * #ea580c clears that on the band (3.01:1) and the page (3.21:1). The darker
 * ink step exists for small text (T5) and would have changed the hero's look,
 * which was settled to stay.
 */
function withDropCap(title: ReactNode): ReactNode {
  let capped = false;

  const walk = (node: ReactNode): ReactNode => {
    if (capped) return node;

    if (typeof node === 'string') {
      const at = node.search(/\S/);
      if (at < 0) return node;
      capped = true;
      // The three pieces go back inside **one** span, and that wrapper is
      // load-bearing: a detail hero lays its title out with `flex gap-3`, where
      // every run of text is its own anonymous flex item — returning a bare
      // fragment put 12px of gap between the cap and the rest of the name, so
      // "expense-desk" read as "e xpense-desk". Wrapped, the whole title is one
      // item again and the gap goes back to separating it from the tile.
      return (
        <span>
          {node.slice(0, at)}
          <span className="text-[1.15em] text-brand">{node.charAt(at)}</span>
          {node.slice(at + 1)}
        </span>
      );
    }

    if (Array.isArray(node)) return Children.map(node, walk);

    if (isValidElement(node)) {
      const children = (node.props as { children?: ReactNode }).children;
      return children === undefined ? node : cloneElement(node, undefined, walk(children));
    }

    return node;
  };

  return walk(title);
}

export function PageHeader({
  back,
  eyebrow,
  title,
  lede,
  docs,
  below,
  actions,
  sticky = false,
  className,
}: PageHeaderProps) {
  const { pathname } = useLocation();
  const NavIcon = navIconFor(pathname);
  const ref = useRef<HTMLElement>(null);
  const condensed = useCondensed(ref, sticky);

  return (
    <header
      ref={ref}
      className={cn(
        // `isolate` so the hero's negative layers — the band, and the icon
        // watermark behind the title — resolve against this box and not
        // against whatever stacking context happens to be above it.
        'relative isolate',
        // The header itself is a column of three rows: the eyebrow fold, the
        // title row (title column + cluster, below), and the `below` fold. The
        // row gaps live only on the middle one. They used to be on the header,
        // with each fold cancelling its gap with a negative margin, and that
        // cancels nothing once the fold shuts: a flex line is never shorter
        // than 0, so a 0px fold with `-mb-4` still left the full 16px gap. The
        // condensed bar measured 86px instead of 54 (a gap above the title and
        // one below it).
        'flex flex-col',
        // The strip itself is painted by the bleed layer below, not by this
        // box: a hero is laid out inside a centred, capped wrapper, and the
        // band has to run the full width of the scroll column.
        // `-mt-8` cancels the page frame's top padding. Every frame in the app
        // is an 8pt one (`DETAIL_PAGE_FRAME`, `LIST_PAGE_FRAME`), and at rest
        // that padding put a 32px ribbon of `--page` between the shell's top
        // bar and the band — a gap that closed the moment you scrolled, since
        // the hero then pins to the top of the scroll box. Two bars with a
        // stripe of page colour between them, for the first screen only. The
        // band now meets the shell bar, and its own `py-3` is the space above
        // the title.
        sticky &&
          '-mt-8 sticky top-0 z-30 transition-[padding] duration-[var(--base)] [transition-timing-function:var(--ease)]',
        sticky && (condensed ? 'py-2.5' : 'py-3'),
        className,
      )}
    >
      {/* The full-bleed strip.
       *
       * The band runs edge to edge of the scroll column while its contents stay
       * in the page's own measure — the hero is a child of a `mx-auto
       * max-w-[1280px]` wrapper, so at a 1920px viewport the box it lays out in
       * stops 172px short of each edge. It used to paint its own background and
       * bleed `-mx-8 px-8`, which covered the page frame's padding and nothing
       * beyond it: a strip that ended in mid-air with page colour either side.
       *
       * So the paint moves to a layer that is not bound by that wrapper.
       * `w-screen` centred on the hero is the one width nameable from in here —
       * the wrapper is always centred in the column, so the overhang is
       * symmetric and always covers — and `AppShell` clips the excess
       * just inside its `<main>` (see there). It sits at `-z-10` inside the hero's own stacking
       * context (`z-30` on a positioned box makes one), so it paints under the
       * title and the cluster but over the page scrolling beneath.
       *
       * `--band` is its own token rather than one of the surfaces, because it
       * has to be legible against both of its neighbours at once: the shell's
       * top bar sits directly on it (the hero is flush with it, see `-mt-8`)
       * and the page runs underneath it. `index.css` carries the reasoning and
       * the contrast arithmetic that fixes which side of `--page` it falls on.
       *
       * The hairline is there at rest too, rather than appearing on scroll: a
       * border that arrives needs a sentinel and an observer to know when, and
       * under a hero it is a reasonable thing to draw either way. It is also
       * all the separation the stuck bar gets — the system ships two shadows,
       * both of them pointing the wrong way for a top edge, and the narrowing
       * is itself the signal that the page is moving underneath. */}
      {sticky && (
        <span
          aria-hidden
          className="pointer-events-none absolute inset-y-0 left-1/2 -z-10 w-screen -translate-x-1/2 border-b border-line bg-band"
        />
      )}
      {NavIcon && (
        /* The destination's own icon — the one the rail is showing lit up two
           hundred pixels to the left — blown up and dropped behind the title as
           a watermark. Not a tile and not an ornament beside the words: at 10%
           brand it is under the reading threshold, so it reads as a tint in the
           band rather than a second thing to look at, and the title sits
           straight on top of it.

           It sits **to the left of the words and stays whole**. Anchored to the
           hero's own box it starts 24px out, inside the page frame's own 32px
           of padding, so it clears the title's measure without reaching the
           band's edge — and the title's first letters land on its right side.

           It rides the title row's centre line rather than the hero's, so it
           sits behind the words and not behind the lede under them: that line
           is `py-3` plus half of the 34px title row, so `top-[29px]` at rest and
           `top-[27px]` condensed (`py-2.5` plus 17). The mark is 44px in both
           states; it was 72px beside a 108px hero, and at the 82px one it would
           cross the band's top edge. 44px clears the edge on both sides.
           Nothing is cut off, because a mark clipped by an edge reads as a
           mistake at this opacity rather than as a bleed.

           `-z-10` is the band's own layer, entered after it, so the mark paints
           on the band and under every word in the hero. The header carries
           `isolate` for that: without a stacking context of its own, a
           non-sticky hero's negative layer would go looking for one further up
           and end up behind the page.

           `aria-hidden`, and it comes from `nav-map` rather than a prop, so it
           cannot drift from the rail. Only where the route *is* the
           destination: `navIconFor` matches exactly, so a record inside the
           section keeps its own IdentityTile and gets no watermark. */
        <NavIcon
          aria-hidden
          strokeWidth={1.25}
          className={cn(
            'pointer-events-none absolute -left-6 -z-10 -translate-y-1/2 text-brand/[0.10]',
            'transition-[height,width,top] duration-[var(--base)] [transition-timing-function:var(--ease)]',
            condensed ? 'top-[27px] size-11' : 'top-[29px] size-11',
          )}
        />
      )}
      {/* The eyebrow is a row of its own across the whole hero, above the title
          row and the action cluster, as the run-detail design draws it
          (`tamtreerundetail.html`: `.eyebrow` then `.title-row`). It used to
          open the left column, which is the title's measure — whatever the
          cluster leaves — and a run's five facts beside a four-button cluster
          wrapped onto two lines at every common width.

          The fold's own `pb-3` is the space under it at rest; shut, it is 0px
          tall and the condensed bar is the title row and cluster alone. The
          cluster now starts on the title row, so it rides the fold up with the
          title rather than holding still above it; both glide on the same
          curve. */}
      {eyebrow && (
        <div className={cn(HERO_FOLD, condensed ? HERO_FOLD_SHUT : HERO_FOLD_OPEN)}>
          <div className="-mx-1.5 overflow-hidden px-1.5">
            <div className="pb-3">{eyebrow}</div>
          </div>
        </div>
      )}
      {/* The title row: the title column and the cluster, wrapping the cluster
          underneath on a narrow viewport.

          `items-start` in **both** states, and it has to be: the cluster must
          stay level with the title while the lede under the title collapses
          (it rises with the eyebrow's fold, as the title does). Alignment is not an animatable property, but the box it
          resolves against is — the left column's height runs 140px → 34px over
          `--base` — so switching to `items-center` on the same frame the fold
          starts recomputes the cluster's offset from a column that is still
          full height, drops it ~53px in one frame, and then glides it back up
          as the column shrinks. That is the jump. Held at the top edge it
          simply stays where it already is. */}
      <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-4">
        {/* `max-sm:basis-full`: on a phone the title takes the whole row and the
            cluster wraps under it. Left to share the row, a cluster narrow
            enough to fit squeezed a long record name into a column a few words
            wide, six lines tall — the hero ran past half a 844px screen. */}
        <div className="min-w-0 flex-1 max-sm:basis-full">
          {/* The folds keep their spacing as padding *inside* the clip — a margin
              out here would survive the collapse and leave a gap under nothing.
              `-mx-1.5 px-1.5` buys a focus ring room inside that clip and hands
              the space straight back: the lede is click-to-edit on two pages, and
              `overflow-hidden` would otherwise shave its outline.

              The *vertical* padding goes one level deeper still, and that nesting
              is load-bearing. `grid-rows-[0fr]` is `minmax(auto, 0fr)`, and the
              auto minimum only drops to zero for the clip's **content**: its own
              padding and borders keep floating the track off the floor. Padding
              the clip directly left the shut fold 12px tall (`pt-3 pb-1.5
              -mb-1.5`), which on a condensed hero is 12px of nothing under the
              title and 10px of `py-2.5` above it — a bar that reads as sitting
              too high in itself. A padded child inside a bare clip collapses to 0.

              Folded content stays in the DOM and in the a11y tree. Tabbing to the
              lede's edit control while it is folded scrolls it into view, which
              scrolls the hero off its stuck edge, which opens the fold. */}
          {/* The control is the `<h1>`'s sibling, not its child. Inside it, the
              link's `aria-label` would be folded into the heading's own
              accessible name — "Back to Agents Refund assessor" — and the
              heading has one job, which is to say which record this is. */}
          {/* `min-h` is the action cluster's own height, 34px beside `md`
              buttons in both states, and it is what `items-center` on the
              header used to buy. Condensed, a listing's title row is the
              bare 27.5px `<h1>` (no back control), and top-aligned against a
              taller cluster in symmetric padding it reads as sitting high in its
              own bar. Centring the title inside a row the cluster's height puts
              it back on the cluster's centre line without either of them being
              positioned against the other — which is what lets the header stay
              `items-start` and the cluster stay still.

              The floor no longer changes between states (it ran 40px → 34px
              while the rest cluster was `lg`), so it needs no transition. */}
          <div className="flex min-h-[34px] items-center gap-3">
            {back && (
              <Link
                to={back.to}
                onClick={back.onClick}
                aria-label={`Back to ${back.label}`}
                className={buttonClass({ variant: 'icon' }, '-ml-1.5 shrink-0')}
              >
                <ChevronLeft className="h-[18px] w-[18px]" aria-hidden />
              </Link>
            )}
            <h1
              className={cn(
                'min-w-0 font-semibold tracking-tight text-ink transition-[font-size,line-height] duration-[var(--base)] [transition-timing-function:var(--ease)]',
                // Open at 24px, condensed at 20px (--t-title). Not --t-lead when
                // condensed: that is the size a *card* title is set at, and a
                // page title that reads as a card title has stopped being one.
                // A phone opens at 20px too: 24px wrapped a long name to four
                // lines in a 326px column.
                condensed ? 'text-xl leading-snug' : 'text-[24px] leading-tight max-sm:text-xl',
              )}
            >
              {withDropCap(title)}
            </h1>
          </div>
          {lede && (
            <div className={cn(HERO_FOLD, condensed ? HERO_FOLD_SHUT : HERO_FOLD_OPEN)}>
              <div className="-mx-1.5 overflow-hidden px-1.5">
                <div className="-mb-1.5 pt-1 pb-1.5">
                  <p className="max-w-[640px] text-[12px] text-ink-2">
                    {lede}
                    {/* `whitespace-nowrap` keeps the label and its glyph on one
                        line: the link lands wherever the prose happens to end, and
                        a wrap between "Learn" and "more" reads as two links. The
                        `aria-label` gives it a purpose away from this paragraph
                        (WCAG 2.4.4) — every page that passes `docs` passes a plain
                        string title, so the fallback is for a caller that has not
                        arrived yet. */}
                    {docs && (
                      <>
                        {' '}
                        <a
                          href={docsUrl(docs)}
                          target="_blank"
                          rel="noreferrer"
                          aria-label={
                            typeof title === 'string' ? `Learn more about ${title}` : undefined
                          }
                          /* The lede's own ink, not
                             brand. A bold orange link in the lede competed with
                             the primary button for the eye. It keeps a quiet
                             `--line-2` underline at rest so it is not told apart
                             from the sentence by the ↗ glyph alone (WCAG 1.4.1);
                             hover darkens the ink and the underline. */
                          className="font-medium whitespace-nowrap text-ink-2 underline decoration-line-2 underline-offset-2 transition-colors hover:text-ink hover:decoration-current"
                        >
                          Learn more
                          <ExternalLink className="ml-1 inline h-3 w-3 align-[-1px]" aria-hidden />
                        </a>
                      </>
                    )}
                  </p>
                </div>
              </div>
            </div>
          )}
        </div>
        {/* `md` in both states. It was `lg` at rest, on the reasoning that the
            primary at the top of a page is its largest affordance, but a 40px
            cluster set the title row's floor and so the hero's height. At 34px
            the primary is still the only filled button on the page. */}
        {actions && <PageActions size="md">{actions}</PageActions>}
      </div>
      {/* The header's last row, under both columns — the full width the slot
          is for (see `below`). No gap above it: the fold owns its own `pt-3`. */}
      {below && (
        <div className={cn(HERO_FOLD, condensed ? HERO_FOLD_SHUT : HERO_FOLD_OPEN)}>
          <div className="-mx-1.5 overflow-hidden px-1.5">
            <div className="-mb-1.5 pt-3 pb-1.5">{below}</div>
          </div>
        </div>
      )}
    </header>
  );
}
