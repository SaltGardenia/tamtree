/**
 * A canvas with nothing on it.
 *
 * Rarer than it sounds: a new workflow arrives with a trigger already placed
 * (`pipelineStarterDefinition`), so this is reached by deleting the last step,
 * or by opening a flow that came from the API, the CLI or an import with an
 * empty definition. Both are real, and both used to land you on an infinite
 * expanse of dots with no indication that the rail above was where to look.
 *
 * ## No templates yet, on purpose
 *
 * The plan called for a 2×2 of template cards here. The templates themselves
 * are a product decision that has not been made, and inventing four plausible
 * ones would mean shipping content nobody signed off, then unpicking it. The
 * frame ships; the grid slots straight in under the heading when there are real
 * definitions to put in it, with no redesign.
 *
 * ## Both flow types
 *
 * It was pipeline-only, and the carve-out said why: *"a crew editor keeps its
 * sidebar palette, which carries its own 'Build your crew' empty state — two
 * competing empty states on one screen is worse than either."* The canvas rework deleted
 * that palette, and with it the second empty state, so an empty crew canvas had
 * nothing on it at all. Same frame, same ⌘K footnote, different question:
 * "What are you trying to build?" is the wrong thing to ask someone assembling
 * a crew, and "Add the first step" is not what the button does.
 *
 * An empty *crew* canvas means it has no lead — a crew with a lead and no
 * members is not empty, and that state has its own affordance on the canvas
 * (the dashed ghost in `MemberNode.tsx`) rather than a second frame here.
 */

export interface EmptyCanvasStateProps {
  /** Opens the catalogue — the same one every other add route opens. */
  onAddStep: () => void;
  /** Which question this canvas is asking. */
  flowType?: 'pipeline' | 'crew';
}

const COPY = {
  pipeline: {
    heading: 'What are you trying to build?',
    body: 'A workflow is a sequence of steps. Most start with a trigger — something that says when to run — and go from there.',
    action: 'Add the first step',
  },
  crew: {
    heading: 'Who is on this crew?',
    body: 'A crew is a lead agent and the members it delegates to. The lead comes first — it is what holds the crew together.',
    action: 'Add the lead agent',
  },
} as const;

export function EmptyCanvasState({ onAddStep, flowType = 'pipeline' }: EmptyCanvasStateProps) {
  const copy = COPY[flowType];
  return (
    /* Above the dot grid, below every dialog. `pointer-events-none` on the
       backdrop so the canvas underneath still pans and zooms — this is a
       prompt, not a modal, and trapping the pointer would make an empty canvas
       feel broken rather than empty. */
    <div className="pointer-events-none absolute inset-0 z-[5] flex items-center justify-center p-6">
      <div className="pointer-events-auto flex max-w-[420px] flex-col items-center gap-3 rounded border-2 border-dashed border-line-2 bg-surface/80 px-8 py-9 text-center backdrop-blur">
        <h2 className="text-xl font-bold text-ink">{copy.heading}</h2>
        <p className="text-sm leading-[1.5] text-ink-2">{copy.body}</p>
        <button
          type="button"
          onClick={onAddStep}
          className="mt-1 rounded-md bg-brand px-4 py-2 text-sm font-semibold text-white transition-colors duration-micro ease-standard hover:bg-brand-hover"
        >
          {copy.action}
        </button>
        <p className="text-xs text-ink-3">
          or press{' '}
          <kbd className="rounded-sm border border-line-2 bg-surface px-[5px] font-sans text-xs">
            ⌘K
          </kbd>{' '}
          for anything else
        </p>
      </div>
    </div>
  );
}
