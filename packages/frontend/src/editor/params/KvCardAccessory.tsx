import { CountChip } from '../../components/ui';
import { KvModeTabs, type KvMode } from './KeyValueEditor';
import type { KeyValueParamSpec } from './key-value-params';
import { kvRowCount, kvRowsLabel } from './key-value-rows';
import type { ParamField } from '../types';

/** "3 fields", "1 header" — the count beside a card title.
 *
 *  `KeyValueEditor`'s own header pluralizes (`plural()`), and a card header
 *  that says "0 field" beside a card whose empty state says "No fields yet" is
 *  the same noun disagreeing with itself two lines apart. Found in the browser;
 *  every unit test in range asserts the rows, not the chip. */
function KvCountChip({ count, noun }: { count: number; noun: string }) {
  return <CountChip count={count} label={`${noun}${count === 1 ? '' : 's'}`} />;
}

/** The mock's one header row for a card that hosts a key/value param: title,
 *  how many, and the view switch. The count comes from the same pure converter
 *  the editor's own rows do (`kvRowsFromValue`), so the number beside the
 *  title cannot disagree with the rows under it. Moved out of `ParamPanel`. */
export function KvCardAccessory({
  field,
  spec,
  value,
  mode,
  onModeChange,
}: {
  field: ParamField;
  spec: KeyValueParamSpec;
  value: unknown;
  mode: KvMode;
  onModeChange: (mode: KvMode) => void;
}) {
  return (
    <span className="flex items-center gap-2">
      <KvCountChip count={kvRowCount(value, spec.shape)} noun={spec.noun} />
      <KvModeTabs
        mode={mode}
        onModeChange={onModeChange}
        rowsLabel={kvRowsLabel(spec.noun, spec.shape)}
        ariaLabel={`${field.label} view`}
      />
    </span>
  );
}
