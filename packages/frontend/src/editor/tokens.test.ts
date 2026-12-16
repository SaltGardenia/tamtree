/**
 * `tokens.css` is plain CSS — jsdom doesn't run Tailwind and can't resolve a
 * custom property that was never applied to a document, so these assert the
 * *source*, which is where the real failure modes live: a token defined in
 * light and forgotten in dark (the mock was light-only by scope cut; the
 * product is not), or a reduced-motion block that drifts from the token names
 * it is supposed to zero.
 */

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

import { DRAWER_MS } from './canvas/editor-dock';

// Resolved from the package root (vitest's cwd), not `import.meta.url` — under
// the jsdom environment that is an http:// URL, not a file one.
const read = (path: string) => readFileSync(resolve(process.cwd(), path), 'utf8');
const css = read('src/editor/tokens.css');
const indexCss = read('src/index.css');

const MOTION_DURATIONS = [
  '--motion-duration-micro',
  '--motion-duration-short',
  '--motion-duration-moderate',
  '--motion-duration-slow',
];

/** The declarations inside the first block matching `selector`. */
function block(source: string, selector: string): string {
  const start = source.indexOf(selector);
  expect(start, `no ${selector} block`).toBeGreaterThan(-1);
  const open = source.indexOf('{', start);
  let depth = 0;
  for (let i = open; i < source.length; i++) {
    if (source[i] === '{') depth++;
    if (source[i] === '}' && --depth === 0) return source.slice(open + 1, i);
  }
  throw new Error(`unterminated ${selector} block`);
}

describe('motion tokens', () => {
  it('defines all four durations and all three easings', () => {
    for (const token of MOTION_DURATIONS) expect(css).toContain(`${token}:`);
    for (const token of ['standard', 'enter', 'exit']) {
      expect(css).toMatch(new RegExp(`--motion-easing-${token}:\\s*cubic-bezier`));
    }
  });

  it('zeroes every duration under prefers-reduced-motion', () => {
    const reduced = block(css, '@media (prefers-reduced-motion: reduce)');
    for (const token of MOTION_DURATIONS) {
      expect(reduced, token).toMatch(new RegExp(`${token}:\\s*0ms`));
    }
  });

  /* `--duration-*` is not a Tailwind v4 theme namespace and silently produces
     no utility at all; `--transition-duration-*` is. Easy to "fix" wrongly. */
  it('maps the durations onto Tailwind through --transition-duration-*', () => {
    for (const token of MOTION_DURATIONS) {
      const name = token.replace('--motion-duration-', '');
      expect(indexCss).toContain(`--transition-duration-${name}: var(${token});`);
    }
  });

  /* `@theme inline` is what makes each utility emit `var(--motion-…)` rather
     than the resolved number — without it the reduced-motion block above
     zeroes variables nothing reads. */
  it('maps them from an inline theme block', () => {
    expect(indexCss).toMatch(/@theme inline\b/);
  });
});

describe('edge tokens', () => {
  it('defines colour and the three weights in the light root', () => {
    const root = block(css, ':root {');
    for (const token of ['--edge:', '--edge-done:', '--edge-w:', '--edge-w-done:', '--edge-w-hot:']) {
      expect(root, token).toContain(token);
    }
  });

  /* The two dark blocks (OS preference and the forced `data-theme`) must stay
     identical — the same copy-paste rule index.css states for every token it
     owns, and the same one that makes a forgotten dark value invisible until
     someone toggles the theme. */
  it('overrides both edge colours in both dark blocks, identically', () => {
    const media = block(css, "@media (prefers-color-scheme: dark)");
    const forced = block(css, ":root[data-theme='dark']");
    const declarations = (source: string) =>
      [...source.matchAll(/--edge(?:-done)?:\s*([^;]+);/g)].map((m) => m[0].trim());
    expect(declarations(media)).toHaveLength(2);
    expect(declarations(media)).toEqual(declarations(forced));
  });

  it('is exposed to Tailwind as a colour', () => {
    expect(indexCss).toContain('--color-edge: var(--edge);');
    expect(indexCss).toContain('--color-edge-done: var(--edge-done);');
  });
});

/* ── index.css: the Meridian token layer ────────────────────────────────────
   The migration off the warm-brown v2.0 palette was a hard rename with no
   compatibility aliases (a deliberate call — an alias layer is how two
   vocabularies end up shipping side by side for a year). These assert the
   properties that make that safe: nothing defined in light and forgotten in
   dark, the two dark blocks in lockstep, and none of the retired names quietly
   reintroduced by a later edit.                                             */

/** Custom-property names declared directly in `source`. */
function declaredTokens(source: string): string[] {
  return [...source.matchAll(/^\s*(--[a-z0-9-]+):/gm)].map((m) => m[1]);
}

/** Collapses whitespace so "identical" means the declarations, not the indent. */
function normalise(source: string): string {
  return source
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)
    .join('\n');
}

describe('meridian token layer', () => {
  const lightRoot = block(indexCss, ':root {');
  const forcedDark = block(indexCss, ":root[data-theme='dark']");
  const mediaDark = block(block(indexCss, '@media (prefers-color-scheme: dark)'), ':root:not(');

  /* Theme-independent families: type, space, radius, motion and shell metrics
     have one value each by design, so their absence from the dark blocks is
     correct rather than an oversight. Everything else is a colour and must be
     answered in both themes. */
  const THEME_INDEPENDENT =
    /^--(font|t-|s[1-8]$|r$|r-|radius|gutter|rail-w|bar-h|panel-w|ease|fast|base|glass-blur|glass-bg|spacing)/;

  it('answers every colour token in both dark blocks', () => {
    const dark = new Set(declaredTokens(forcedDark));
    const missing = declaredTokens(lightRoot).filter(
      (name) => !THEME_INDEPENDENT.test(name) && !dark.has(name),
    );
    expect(missing, 'defined in light, forgotten in dark').toEqual([]);
  });

  /* The failure this catches is invisible until someone toggles the theme
     switcher: the OS-preference block and the forced block drift, and only one
     of the two routes into dark mode is correct. */
  it('keeps the two dark blocks identical', () => {
    expect(normalise(mediaDark)).toBe(normalise(forcedDark));
  });

  it('defines the six type steps and the four radii', () => {
    for (const step of ['display', 'title', 'lead', 'body', 'sm', 'micro']) {
      expect(lightRoot, `--t-${step}`).toContain(`--t-${step}:`);
    }
    for (const radius of ['--r-sm:', '--r-btn:', '--r:', '--r-lg:', '--r-pill:']) {
      expect(lightRoot, radius).toContain(radius);
    }
  });

  /* Meridian is hairline-first: structure is the 1px border, and shadow is
     spent only on things that genuinely float. Three shadows is the budget — a
     fourth is the signal that something flat has been given elevation to make
     it stand out, which is what the border is for.
     
     It was two until the step panel became a card inset over the editor, which
     is the one full-height surface in the app that genuinely floats over
     another. `--shadow-panel` is not a third *level* — it is `--shadow-pop`'s
     job at a size pop's geometry cannot do (see index.css). Anything else
     reaching for it should be asked whether it floats or merely wants to. */
  it('ships exactly three shadow tokens', () => {
    const shadows = declaredTokens(lightRoot).filter((name) => name.startsWith('--shadow'));
    expect(shadows.sort()).toEqual(['--shadow-bar', '--shadow-panel', '--shadow-pop']);
  });

  /* The retired v2.0 vocabulary. Each entry is a name the app used to draw
     with; a hit here means a hard rename was partially undone, which is exactly
     how the two palettes would start shipping together. */
  /* NB: this list is the one place in the app where the retired spellings must
     survive verbatim — it is the assertion. A find-and-replace across `src`
     will happily rewrite them into the new names and quietly invert every
     check, so keep this array out of any future codemod. */
  it.each([
    '--hairline',
    '--critical',
    '--warning',
    '--serious',
    '--brand-gradient',
    '--brand-glow',
    '--shadow-md',
    '--shadow-lg',
    '--elev-',
    '--font-display',
    '--dur-fast',
    '--dur-base',
    '--sidebar-w',
    '--header-h',
    '--text-3xl',
  ])('has retired %s', (retired) => {
    expect(indexCss).not.toContain(retired);
  });
});

/* ── Nothing may reference a token that does not exist ──────────────────────
   An undefined custom property fails *silently*: `var(--gone)` simply doesn't
   apply, so the element keeps its inherited value and the page looks almost
   right. The Meridian migration produced exactly this — a save bar offset by
   `var(--sidebar-w)` after that token was renamed, an active tab reaching for
   `--elev-1` after the elevation scale was deleted. Neither failed to compile
   and neither failed a test.

   So the whole of `src` is checked against the tokens actually declared, not
   just index.css. This is the assertion that makes the hard rename safe.     */
describe('token references resolve', () => {
  /** Every `--name` declared across the two token files. */
  const declared = new Set(
    [...(css + indexCss).matchAll(/^\s*(--[a-z0-9-]+)\s*:/gm)].map((m) => m[1]),
  );

  /* Tailwind owns these namespaces — they are consumed as utilities
     (`rounded-sm`, `text-xs`), and the `--color-*`/`--radius-*`/`--text-*`
     entries in `@theme inline` are its inputs, not ours to resolve. */
  const TAILWIND_OWNED = /^--(color|radius|text|font|spacing|transition|ease|tw)-/;
  /* Set by a third party at runtime, so they are never declared by us. */
  const THIRD_PARTY = /^--radix-/;

  it('every var(--token) in src names a declared token', async () => {
    const { globSync } = await import('node:fs');
    const { dirname } = await import('node:path');
    const offenders: string[] = [];
    // Tests quote token names as expected *values* (card-grid.test.tsx
    // asserts the `--min` its subject sets), so they are assertions about
    // strings rather than references that have to resolve at paint time.
    const files = globSync('src/**/*.{ts,tsx,css}').filter((file) => !/\.test\.tsx?$/.test(file));
    // A component may declare its own property inline (card-grid's `--min`);
    // if the file sets it, the file may read it, and so may the files beside
    // it (FlowCanvas sets `--editor-left`; its side panel reads it).
    const local = new Map<string, Set<string>>();
    for (const file of files) {
      const set = local.get(dirname(file)) ?? new Set<string>();
      for (const m of read(file).matchAll(/'(--[a-z0-9-]+)'\s*:|^\s*(--[a-z0-9-]+)\s*:/gm)) {
        set.add(m[1] ?? m[2]);
      }
      local.set(dirname(file), set);
    }
    for (const file of files) {
      const source = read(file);
      const nearby = local.get(dirname(file)) ?? new Set<string>();
      for (const [, name] of source.matchAll(/var\((--[a-z0-9-]+)/g)) {
        // A trailing hyphen means the name was built from a template literal
        // (`var(--code-${kind})`) or is a `*` wildcard in prose — either way
        // there is no single token to check.
        if (name.endsWith('-')) continue;
        if (declared.has(name) || nearby.has(name)) continue;
        if (TAILWIND_OWNED.test(name) || THIRD_PARTY.test(name)) continue;
        offenders.push(`${file}: var(${name})`);
      }
    }
    expect(offenders, 'reference a token that is not declared').toEqual([]);
  });

  /* The same silent failure one layer up. Tailwind compiles `text-ink-1` or
     `bg-warning-soft` to nothing when the theme has no such colour, so the
     text inherits and the banner loses its wash. The workbench shipped eleven
     of these: "✓ Succeeded" with no green, warnings with no background. Only
     the theme's own families are checked; Tailwind's palette is not ours. */
  it('every colour utility on a theme family names a declared --color-*', async () => {
    const { globSync } = await import('node:fs');
    const colours = new Set(
      [...indexCss.matchAll(/^\s*--color-([a-z0-9-]+)\s*:/gm)].map((m) => m[1]),
    );
    const families =
      'ink|line|surface|brand|compose|good|warn|danger|success|warning|error|running|live|neutral|page|band|nested|popover|overlay|focus|series|edge|grid';
    const utility = new RegExp(
      `(?<![\\w-])(?:text|bg|border(?:-[trblxy])?|ring|fill|stroke|divide|outline|decoration|from|to|via|placeholder|caret|accent)-((?:${families})(?:-[a-z0-9]+)*)(?:/\\d+)?(?![\\w-])`,
      'g',
    );
    const offenders: string[] = [];
    for (const file of globSync('src/**/*.{ts,tsx}')) {
      if (/\.test\.tsx?$/.test(file)) continue;
      for (const [, name] of read(file).matchAll(utility)) {
        if (!colours.has(name)) offenders.push(`${file}: ${name}`);
      }
    }
    expect(offenders, 'name a colour the theme does not define').toEqual([]);
  });
});

/* The panel's drawer and the canvas's pan have to last the same length of time
   or the two read as a panel landing on a canvas that then reacts to it. The
   drawer runs on `--motion-duration-short` — the token that names this exact
   job — while React Flow's pan takes a number, so the number lives in
   `FlowCanvas`. This is what stops the two from drifting. */
describe('the step panel drawer', () => {
  it('pans the canvas for exactly as long as the drawer slides', () => {
    expect(block(css, ':root')).toContain(`--motion-duration-short: ${DRAWER_MS}ms;`);
  });
});
