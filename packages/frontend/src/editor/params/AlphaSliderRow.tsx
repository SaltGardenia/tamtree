import { Slider } from '../../components/ui';
import type { ParamField } from '../types';
import { PanelField } from './PanelField';

/** The RAG node's `alpha` renders as the "Keywords ↔ Meaning"
 *  slider the playground and the KB's own retrieval card already use, rather
 *  than as the bare number box its `number` type would otherwise get.
 *
 *  A number between 0 and 1 is exactly the value nobody can guess the effect of
 *  by typing — the slider makes the two ends of the scale legible, which is the
 *  whole of BC's plain-language rule applied to one field. The manifest already
 *  labels it and already hides it outside hybrid mode
 *  (`display_options.show.mode`), so this row supplies presentation only.
 *
 *  `null` is a real value here and not merely "unset": it means *use the
 *  knowledge base's own balance*, so the row keeps a way back to it once the
 *  slider has been moved. */
export function AlphaSliderRow({
  field,
  value,
  onInput,
  onCommit,
}: {
  field: ParamField;
  value: unknown;
  onInput: (value: unknown) => void;
  onCommit: () => void;
}) {
  const alpha = typeof value === 'number' ? value : null;
  return (
    <PanelField
      label={field.label}
      hint={field.description}
      accessory={
        alpha !== null && (
          <button
            type="button"
            onClick={() => {
              onInput(null);
              onCommit();
            }}
            className="touch-target text-xs font-semibold text-brand-ink hover:underline"
          >
            Use the knowledge base&rsquo;s balance
          </button>
        )
      }
    >
      <Slider
        aria-label="Keywords to Meaning"
        min={0}
        max={1}
        step={0.05}
        value={[alpha ?? 0.5]}
        onValueChange={([next]) => onInput(next)}
        // A drag is one edit, not forty: the intermediate values update the
        // draft live and the release records the single history entry, which is
        // the same bargain the text fields strike on blur.
        onValueCommit={onCommit}
      />
      <div className="flex justify-between text-xs text-ink-3">
        <span>Keywords</span>
        <span>
          {alpha === null
            ? 'Knowledge base default'
            : `${Math.round(alpha * 100)}% meaning`}
        </span>
        <span>Meaning</span>
      </div>
    </PanelField>
  );
}
