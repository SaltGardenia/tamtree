import type { ReactNode } from 'react';

import { CompactSettingRow } from './CompactSettingsList';

/** A param that needs the panel's width — a picker, a list builder, a text
 *  box — as a stacked row of its section's card: label, hint and error above,
 *  the control under them. The same row `CompactSettingRow` draws for a short
 *  control, so every field in the panel reads one way; the caller (`cardRuns`,
 *  or a `CompactSettingsList` of its own) supplies the card. */
export function PanelField({
  label,
  htmlFor,
  required,
  hint,
  error,
  errorId,
  accessory,
  children,
}: {
  label: string;
  htmlFor?: string;
  required?: boolean;
  hint?: string | null;
  /** What is wrong with the value, said under the hint. `errorId` lets the
   *  control point at it. */
  error?: string | null;
  errorId?: string;
  /** Beside the label, right-aligned: a mode switch or a status chip. */
  accessory?: ReactNode;
  children: ReactNode;
}) {
  return (
    <CompactSettingRow
      label={label}
      htmlFor={htmlFor}
      required={required}
      hint={hint}
      error={error}
      errorId={errorId}
      accessory={accessory}
      stacked
    >
      <div className="flex flex-col gap-1.5">{children}</div>
    </CompactSettingRow>
  );
}
