/** Card runs: param rows grouped into bordered cards, with self-framed
 *  controls standing between them. Moved out of `ParamPanel`. */

import { isValidElement, type ReactNode } from 'react';
import { CompactSettingsList } from './CompactSettingsList';
import { FieldRow, SettingFieldRow } from './FieldRow';
import { CrewLeadAgentField } from '../members/CrewLeadFields';
import { NetworkControl } from './NetworkControl';
import { PackagesControl } from './PackagesControl';
import { AppPinRows } from './AppPinRows';
import { AssetPickerRow } from './AssetPickerRow';
import { CredentialSlotRow } from './CredentialSlotRow';
import { AlphaSliderRow } from './AlphaSliderRow';
import { FiltersRow } from './FiltersRow';
import { ModelPickerRow } from './ModelPickerRow';
import { CloudConnectionRow, LambdaFunctionRow } from '../steppanel/CloudFunctionFields';
import {
  RecordColumnRow,
  RecordConditionsRow,
  RecordOrderRow,
  RecordsListRow,
} from '../steppanel/RecordsFields';
import type { ParamField } from '../types';

/** The field types whose control draws its own frame, so `FieldRow` renders
 *  them bare rather than as a card row. */
const SELF_FRAMED_TYPES = new Set(['notice', 'code']);

/** The panel's bespoke params that render as card rows (`PanelField` /
 *  `CompactSettingRow`) and so belong inside a card, not between two. A
 *  function, not a constant: some of these are declared further down. */
const cardRowComponents = (): ReadonlySet<unknown> =>
  new Set<unknown>([
    SettingFieldRow,
    CredentialSlotRow,
    CloudConnectionRow,
    CrewLeadAgentField,
    ModelPickerRow,
    FiltersRow,
    AlphaSliderRow,
    AppPinRows,
    AssetPickerRow,
    LambdaFunctionRow,
    NetworkControl,
    PackagesControl,
    RecordsListRow,
    RecordColumnRow,
    RecordConditionsRow,
    RecordOrderRow,
  ]);

function isCardRow(node: ReactNode): boolean {
  if (!isValidElement<{ field?: ParamField }>(node)) return false;
  if (node.type === FieldRow) return !SELF_FRAMED_TYPES.has(node.props.field!.type);
  return cardRowComponents().has(node.type);
}

/** One card per run of param rows. Every section reads the same way as the
 *  crew lead's Limits: rows in a bordered card, divided by hairlines. A field
 *  that draws its own frame — a key/value editor, a schema builder, a picker
 *  row, the Code pane — ends the run and stands between cards, so no card ever
 *  wraps a second frame. */
export function cardRuns(nodes: ReactNode[]): ReactNode[] {
  const out: ReactNode[] = [];
  let run: ReactNode[] = [];
  const flush = () => {
    if (run.length === 0) return;
    const first = run[0];
    out.push(
      <CompactSettingsList key={`card:${isValidElement(first) ? first.key : out.length}`}>
        {run}
      </CompactSettingsList>,
    );
    run = [];
  };
  for (const node of nodes) {
    if (node === null || node === undefined || node === false) continue;
    if (isCardRow(node)) run.push(node);
    else {
      flush();
      out.push(node);
    }
  }
  flush();
  return out;
}
