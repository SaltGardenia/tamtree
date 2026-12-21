import type { RefObject } from 'react';

import { CodeGenSection, type CodeGenController } from '../code/CodeGenSection';
import { codeRunSummary, type CodeRunState } from '../code/CodeRunSection';
import { CodeRunButton } from '../steppanel/CodePane';
import type { FieldControlProps } from './FieldRow';

type CodeFieldProps = Pick<
  FieldControlProps,
  | 'codeOnRun'
  | 'codeOnGenerate'
  | 'codeGenerateSlot'
  | 'codeGenerateOpen'
  | 'codeHeaderAccessory'
  | 'codeLastRun'
  | 'codeOnOpenWorkspace'
  | 'codeData'
  | 'codeCatalog'
  | 'codeOnIndirectInsert'
  | 'codeOnSelectStep'
  | 'codeOnLanguageChange'
  | 'codeErrorMarker'
  | 'codeRevealLineRef'
>;

/** The `code*` props the Code node's `FieldRow` takes: its run, codegen,
 *  workspace and data. Every other node gets none of them. Moved out of
 *  `ParamPanel`'s `renderField` unchanged. */
export function codeFieldProps(
  isCodeNode: boolean,
  {
    codeRun,
    codeGen,
    runButtonRef,
    onOpenWorkspace,
    onLanguageChange,
    ...rest
  }: {
    codeRun: CodeRunState;
    codeGen: CodeGenController;
    runButtonRef: RefObject<HTMLButtonElement | null>;
    onOpenWorkspace: () => void;
    onLanguageChange: NonNullable<FieldControlProps['codeOnLanguageChange']>;
  } & Pick<
    CodeFieldProps,
    | 'codeData'
    | 'codeCatalog'
    | 'codeOnIndirectInsert'
    | 'codeOnSelectStep'
    | 'codeErrorMarker'
    | 'codeRevealLineRef'
  >,
): CodeFieldProps {
  if (!isCodeNode) return {};
  return {
    codeOnRun: codeRun.run,
    codeOnGenerate: codeGen.disabled
      ? undefined
      : () => (codeGen.open ? codeGen.close() : codeGen.start('write')),
    codeGenerateSlot: <CodeGenSection gen={codeGen} />,
    codeGenerateOpen: codeGen.open,
    codeHeaderAccessory: (
      <CodeRunButton
        ref={runButtonRef}
        onRun={codeRun.run}
        running={codeRun.running}
        disabled={codeRun.disabled}
      />
    ),
    codeLastRun: codeRunSummary(codeRun),
    codeOnOpenWorkspace: onOpenWorkspace,
    codeOnLanguageChange: onLanguageChange,
    ...rest,
  };
}
