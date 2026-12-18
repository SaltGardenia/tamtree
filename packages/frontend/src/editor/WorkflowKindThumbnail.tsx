/**
 * Mini-canvas thumbnails for the New-workflow choice (crew-canvas):
 * a hand-drawn, dependency-free preview of what each kind opens on the canvas,
 * so a first-time user can predict the choice before committing to it.
 *
 * Pipeline = three connected step boxes (fixed steps in order). Crew = an Agent
 * root with two member nodes and a chat bubble (an agent that figures out the
 * steps and talks). Pure inline SVG — strokes/fills ride `currentColor`, so the
 * caller's text color drives light/dark with no images and no theme branching.
 */

import type { WorkflowKind } from '../pages/flows/FlowsPage';

export function WorkflowKindThumbnail({ kind }: { kind: WorkflowKind }) {
  return kind === 'crew' ? <CrewThumbnail /> : <PipelineThumbnail />;
}

/* Shared node look: a rounded box outlined in the current text color with a
   faint fill, matching the canvas's hairline-node feel at thumbnail scale. */
const NODE = {
  rx: 3,
  fill: 'currentColor',
  fillOpacity: 0.08,
  stroke: 'currentColor',
  strokeOpacity: 0.55,
  strokeWidth: 1.25,
} as const;

const LINK = {
  stroke: 'currentColor',
  strokeOpacity: 0.4,
  strokeWidth: 1.25,
} as const;

function PipelineThumbnail() {
  return (
    <svg
      viewBox="0 0 132 48"
      className="h-12 w-full text-ink-3"
      fill="none"
      aria-hidden
      role="presentation"
    >
      {/* connectors behind the boxes */}
      <line x1="40" y1="24" x2="52" y2="24" {...LINK} />
      <line x1="80" y1="24" x2="92" y2="24" {...LINK} />
      {[8, 52, 96].map((x) => (
        <rect key={x} x={x} y="15" width="28" height="18" {...NODE} />
      ))}
    </svg>
  );
}

function CrewThumbnail() {
  return (
    <svg
      viewBox="0 0 132 48"
      className="h-12 w-full text-ink-3"
      fill="none"
      aria-hidden
      role="presentation"
    >
      {/* root → members */}
      <line x1="40" y1="16" x2="24" y2="30" {...LINK} />
      <line x1="46" y1="16" x2="62" y2="30" {...LINK} />
      {/* Agent root */}
      <rect x="30" y="6" width="26" height="16" {...NODE} />
      {/* two members */}
      <rect x="8" y="28" width="24" height="14" {...NODE} />
      <rect x="52" y="28" width="24" height="14" {...NODE} />
      {/* chat bubble */}
      <rect x="92" y="10" width="32" height="20" {...NODE} rx={5} />
      <path
        d="M100 30 l0 6 l7 -6 z"
        fill={NODE.fill}
        fillOpacity={NODE.fillOpacity}
        stroke={NODE.stroke}
        strokeOpacity={NODE.strokeOpacity}
        strokeWidth={NODE.strokeWidth}
        strokeLinejoin="round"
      />
      <line x1="98" y1="17" x2="118" y2="17" {...LINK} />
      <line x1="98" y1="23" x2="112" y2="23" {...LINK} />
    </svg>
  );
}

/**
 * What a template *is*, drawn rather than described: the same three-box
 * pipeline as the "Step by step" card, but already filled in — each box has a
 * tick, and the last one is a dashed slot labelled by a key glyph, meaning
 * "this is the one thing you add: your own account". Same `currentColor`
 * contract as the kind thumbnails; the brand tint carries the "ready-made"
 * accent so it reads as a third, different kind of start.
 */
export function TemplateThumbnail() {
  return (
    <svg
      viewBox="0 0 132 48"
      className="h-12 w-full text-ink-3"
      fill="none"
      aria-hidden
      role="presentation"
    >
      <line x1="40" y1="24" x2="52" y2="24" {...LINK} />
      <line x1="80" y1="24" x2="92" y2="24" {...LINK} />
      {[8, 52].map((x) => (
        <g key={x}>
          <rect x={x} y="15" width="28" height="18" {...NODE} />
          {/* tick: this step is already set up */}
          <path
            d={`M${x + 9} 24 l4 4 l7 -8`}
            className="stroke-brand"
            strokeWidth={1.75}
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </g>
      ))}
      {/* the slot you fill: dashed, with a key */}
      <rect
        x="96"
        y="15"
        width="28"
        height="18"
        rx="3"
        stroke="currentColor"
        strokeOpacity={0.55}
        strokeWidth={1.25}
        strokeDasharray="3 2.5"
      />
      <circle cx="107" cy="24" r="3" className="stroke-brand" strokeWidth={1.5} />
      <path d="M110 24 h8 M115 24 v3" className="stroke-brand" strokeWidth={1.5} strokeLinecap="round" />
      {/* sparkle: ready-made */}
      <path
        d="M20 5 l1.4 3.2 l3.2 1.4 l-3.2 1.4 l-1.4 3.2 l-1.4 -3.2 l-3.2 -1.4 l3.2 -1.4 z"
        className="fill-brand"
      />
    </svg>
  );
}
