import { cva, type VariantProps } from 'class-variance-authority';
import {
  type ButtonHTMLAttributes,
  createContext,
  forwardRef,
  type ReactNode,
  useContext,
} from 'react';

import { cn } from '../../lib/ui/utils';

/* Meridian's button vocabulary: primary, secondary, ghost, danger, icon.
   34px tall on --r-btn (8px, one step softer than everything else in the
   small-radius family — a button is the thing you press, and it is the only
   one that wanted the extra roundness), 13px at weight 560.

   Two variants were retired with the v3.0 migration: `pill`, which had no call
   sites, and `soft`, whose 37 uses were almost all empty-state CTAs. Meridian's
   own empty states pair a primary with a secondary, so those became secondary —
   a brand-tinted third emphasis level would have competed with the primary it
   sits beside, and "one primary per page" only holds if there is one thing that
   looks like one.

   `accent` brings the shape of `pill` and the fill of `soft` back for one
   narrow case the retirement note didn't cover: a lone colour affordance
   riding in a cluster of otherwise-neutral icon buttons (the canvas's
   floating Add-step chip), never a second CTA beside a primary. Full radius
   marks it as the one actionable thing in that cluster; the brand fill is
   what a raised icon button can't say on its own.

   `size` is listed before `variant` so the self-sizing `icon` variant wins over
   the default padding through tailwind-merge.

   The transition list carries the box as well as the paint — height, width,
   padding, font-size — because a button's size is not always fixed for its
   lifetime: `PageHeader` runs its action cluster at `lg` and drops it to `md`
   when the hero condenses, and 6px of height arriving in one frame under a
   collapse that is itself animated is the jolt the collapse was smoothed to
   avoid. It costs nothing anywhere else: these properties only move when
   `size` does, and an auto width does not interpolate, so a label changing
   from "Duplicate" to "Duplicating…" still resizes instantly.

   Relief — the raise, glow and inset emboss on hover, the pressed-in inset on
   active, and the focus ring — is `btn-emboss` plus one `btn-emboss-*` palette
   per variant, both defined in index.css. It has to be real CSS rather than
   utilities so hover, active and focus-visible settle in source order; see the
   comment there. `focus-visible` is no longer set here for the same reason:
   the ring composes with the glow in that block instead of fighting it. */
const buttonVariants = cva(
  'btn-emboss inline-flex items-center justify-center gap-1.5 whitespace-nowrap rounded-btn border border-transparent text-sm font-[560] transition-[background-color,border-color,color,box-shadow,transform,height,width,padding,font-size] duration-[110ms] ease-[cubic-bezier(0.2,0.6,0.3,1)] disabled:pointer-events-none disabled:opacity-45',
  {
    variants: {
      size: {
        md: 'h-[34px] px-3',
        sm: 'h-7 px-2.5',
        lg: 'h-10 px-4 text-base',
      },
      variant: {
        primary:
          'btn-emboss-brand bg-brand-solid text-ink-inv hover:bg-brand-hover active:bg-brand-press',
        secondary:
          'btn-emboss-neutral border-line-2 bg-surface text-ink hover:border-line-strong hover:bg-surface-2',
        ghost: 'btn-emboss-quiet text-ink-2 hover:bg-surface-2 hover:text-ink',
        danger:
          'btn-emboss-danger border-line-2 bg-surface text-danger-ink hover:border-danger hover:bg-danger-soft',
        /** Outlined run affordance in the step panel header — brand ink on white,
         *  not a filled primary. One per panel, always beside duplicate/delete. */
        run: 'btn-emboss-neutral border-brand-soft-2 bg-surface font-extrabold text-brand-ink hover:border-brand-soft-2 hover:bg-brand-soft',
        icon: 'btn-emboss-quiet h-[34px] w-[34px] p-0 text-ink-2 hover:bg-surface-2 hover:text-ink',
        accent:
          'btn-emboss-quiet rounded-full bg-brand-soft text-brand-ink hover:bg-brand-soft-2',
      },
    },
    /* `icon` hard-codes its own 34px square, which is what makes it self-sizing
       and what lets it win over `size` through tailwind-merge. That is right
       for `sm`/`md`, where it is the odd one out on purpose, and wrong for
       `lg`: a hero cluster that grows its labelled buttons to 40px and leaves
       the icon beside them at 34 reads as a misalignment, not a size. Compound
       variants are emitted after the base ones, so this wins over both. */
    compoundVariants: [
      { size: 'lg', variant: 'icon', class: 'h-10 w-10' },
      /* And the same argument downwards. A row's action cell runs at `sm`, and
         a 34px square beside 28px labelled buttons is the same misalignment
         the `lg` rule exists to prevent — one row taller than the text it sits
         with. 28px keeps the 4px hit-area margin `sm` already has. */
      { size: 'sm', variant: 'icon', class: 'h-7 w-7' },
    ],
    defaultVariants: { variant: 'primary', size: 'md' },
  },
);

export type ButtonSize = NonNullable<VariantProps<typeof buttonVariants>['size']>;

/**
 * A size a container hands down to the buttons inside it, for the case where
 * the container knows the size and the caller does not.
 *
 * `PageHeader` is the case: its action cluster is `lg` while the hero is at
 * rest and `md` once it condenses, and the buttons in it are written by 35
 * different pages that have no idea the hero is even sticky. Passing `size`
 * through `actions` is not open to it — the prop is an opaque `ReactNode`, and
 * by the time it holds it the elements are already made.
 *
 * An explicit `size` on the button always wins; this is a default, not an
 * override. `RunDetailPage` puts a deliberate `size="sm"` Stop-run in its
 * cluster, and it stays small.
 *
 * Only *components* can read it — a raw `<a className={buttonClass(...)}>`
 * created in a page's own render is not inside this provider's subtree and
 * never sees it. Those call sites pass `size` themselves.
 */
const ButtonSizeContext = createContext<ButtonSize | undefined>(undefined);

export function ButtonSizeProvider({
  size,
  children,
}: {
  size?: ButtonSize;
  children: ReactNode;
}) {
  return <ButtonSizeContext.Provider value={size}>{children}</ButtonSizeContext.Provider>;
}

/**
 * The button recipe as a class string, for anchors that should *look* like a
 * button without becoming one.
 *
 * A destination is a link: middle-click, copy-link-address, open-in-new-tab and
 * the `link` role all come from a real `<a href>` and none of them survive an
 * `onClick` that calls `window.open`. Reach for this whenever the thing being
 * pressed navigates somewhere, and for `<Button>` whenever it acts.
 */
export function buttonClass(
  opts: VariantProps<typeof buttonVariants> = {},
  className?: string,
): string {
  return cn(buttonVariants(opts), className);
}

export interface ButtonProps
  extends ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {
  /** Show a spinner and disable the button while an action is in flight. */
  loading?: boolean;
  /** Stretch to the container width. */
  fullWidth?: boolean;
  /**
   * Leading icon (the sole child for the `icon` variant).
   *
   * Meridian rule 06 — buttons carry an icon. It is what makes a toolbar
   * scannable without reading it, and what survives a label translated into a
   * language that runs 40% longer. The prop stays optional because a few
   * genuine exceptions exist (Cancel in a dialog, a bare "Save"), but the
   * default answer is yes.
   */
  icon?: ReactNode;
}

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(
  (
    { className, variant, size, loading, fullWidth, icon, disabled, children, ...props },
    ref,
  ) => {
    const inherited = useContext(ButtonSizeContext);
    return (
      <button
        ref={ref}
        className={cn(
          buttonVariants({ variant, size: size ?? inherited }),
          fullWidth && 'w-full',
          className,
        )}
        disabled={disabled || loading}
        {...props}
      >
        {loading ? (
          <span
            className={cn(
              'size-4 animate-spin rounded-full border-2',
              variant == null || variant === 'primary'
                ? 'border-white/30 border-t-white'
                : 'border-line-2 border-t-ink-2',
            )}
            aria-hidden
          />
        ) : (
          icon
        )}
        {children}
      </button>
    );
  },
);
Button.displayName = 'Button';
