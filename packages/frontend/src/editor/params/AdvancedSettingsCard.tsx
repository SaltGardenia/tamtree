import type { ParamPanelProps } from './ParamPanel';
import { Settings2 } from 'lucide-react';
import { type ReactNode } from 'react';
import { cn } from '../../lib/ui/utils';
import { CompactSettingsList } from './CompactSettingsList';
import { CONTROL_CLASS } from './controls';
import { PanelField } from './PanelField';
import { StepCard } from '../steppanel/StepCard';
import { NodeSettingsSection } from './NodeSettingsSection';
import type { NodeInstance } from '../types';

/** Advanced, demoted from a tab to a disclosure at the foot of the panel:
 *  the step's advanced fields, its retries and on-error (or, on a crew lead,
 *  where the crew's failures go) and its note. Moved out of `ParamPanel`. */
export function AdvancedSettingsCard({
  isCrewLead,
  fields,
  settings,
  onSettingsChange,
  onEditVariables,
  note,
  onNoteInput,
  onNoteCommit,
  readOnly,
}: {
  isCrewLead: boolean;
  /** The advanced fields, as card rows. */
  fields: ReactNode;
  settings: NodeInstance['settings'];
  onSettingsChange?: ParamPanelProps['onSettingsChange'];
  onEditVariables?: () => void;
  note: NodeInstance['note'];
  onNoteInput?: ParamPanelProps['onNoteInput'];
  onNoteCommit?: ParamPanelProps['onNoteCommit'];
  readOnly?: boolean;
}) {
  return (
    <StepCard
      title={isCrewLead ? 'If the crew fails' : 'Error handling & retries'}
      icon={Settings2}
      description={
        isCrewLead
          ? "A failed crew runs the flow's error workflow, set in Flow settings."
          : 'What happens when this step fails, and how it is annotated.'
      }
      collapsible
    >
      {fields}
      {/* A crew lead is never dispatched as a step, so per-step
          retries and on-error never apply to it; its failures go to
          the flow's error workflow instead. */}
      {isCrewLead
        ? onEditVariables && (
            <button
              type="button"
              className="touch-target self-start rounded-btn border border-line-2 px-2.5 py-1.5 text-sm font-semibold text-ink-2 hover:bg-surface-2"
              onClick={onEditVariables}
            >
              Flow settings
            </button>
          )
        : onSettingsChange && (
            <NodeSettingsSection settings={settings} onChange={onSettingsChange} />
          )}
      {onNoteInput && (
        <CompactSettingsList>
          <PanelField
            label="Note"
            htmlFor="node-note"
            hint="Shown on the tile as a badge — for the next person, not the engine."
          >
            <textarea
              id="node-note"
              rows={3}
              className={cn(CONTROL_CLASS, 'leading-relaxed')}
              placeholder="Why this step exists, what to check before changing it…"
              value={note ?? ''}
              onChange={(event) =>
                onNoteInput(event.target.value === '' ? null : event.target.value)
              }
              onBlur={onNoteCommit}
              disabled={readOnly}
            />
          </PanelField>
        </CompactSettingsList>
      )}
    </StepCard>
  );
}
