/**
 * The undeclared-write lint, said where the author typed it — with the fix
 * attached.
 *
 * **Why this exists at all.** The lint alone (`variableLint`'s
 * `undeclaredWrite`) chips the node and refuses the save, and then routes the
 * author out of the canvas, into an overflow menu, into Workflow settings, to
 * hand-retype a name they have already typed once — for a variable the step in
 * front of them plainly names. The declaration has to exist (it is a real
 * schema: name, type, starting value; it seeds `$vars` at run start and is
 * what the picker's Variables group reads). Being *authored in Flow settings*
 * was only ever UI convention: `onSaveSettings` is a plain draft edit, no
 * endpoint and no permission of its own, which is the same kind of edit typing
 * into this param already makes. So settings stays where variables are
 * *managed*; it stops being the only place one can be *created*.
 *
 * **Why a click and not auto-declaration on typing.** The click is doing three
 * pieces of work, which is exactly why it is not a keystroke: a typo would
 * otherwise auto-declare cleanly and read empty everywhere downstream (the
 * 3am failure, arrived at by a different road); the type is a real choice and
 * guessing `string` silently mis-types a number or a json variable; and an
 * edited key would orphan the old spec and add a second. `nearestDeclared`
 * turns the first of those into the rename it usually is.
 *
 * **The one thing that must not move.** The sentence is
 * `VARIABLE_LINT_COPY.undeclaredWrite`, byte-for-byte `graph.py`'s. The button
 * is UI *around* the message, never a reason to reword it — the author will
 * meet the server's wording on the next save either way.
 */

import { Plus } from 'lucide-react';
import { useState } from 'react';

import { Button, fieldClass, noticeBox } from '../../components/ui';
import { cn } from '../../lib/ui/utils';
import { VARIABLE_LINT_COPY, VARIABLE_TYPES } from '../flow-lint';
import type { VariableSpec } from '../types';
import {
  declaration,
  isDeclarableName,
  nearestDeclared,
  renameAssignment,
  undeclaredAssignments,
} from './undeclared-variables';

export interface UndeclaredVariablesNoticeProps {
  /** The step's params, as stored — the notice reads `assignments` itself so a
   *  caller cannot hand it a stale copy of the map it is about to rewrite. */
  params: unknown;
  /** The flow's declared variables. `undefined` from a caller with no draft
   *  (the crew inspector, tests) reads as none. */
  declared?: readonly VariableSpec[];
  /** Append a spec to the flow's variables. Absent — no draft to edit — leaves
   *  the sentence and the route to Flow settings, which is what there was. */
  onDeclare?: (spec: VariableSpec) => void;
  /** Rewrite the whole assignments map, for the rename half of the fix. */
  onRename?: (next: Record<string, unknown>) => void;
  /** Open Flow settings, the same callback the picker's empty Variables group
   *  uses. */
  onEditVariables?: () => void;
}

export function UndeclaredVariablesNotice({
  params,
  declared,
  onDeclare,
  onRename,
  onEditVariables,
}: UndeclaredVariablesNoticeProps) {
  /* Per name, because the type belongs to the name and not to the notice: two
     undeclared rows are two independent decisions. */
  const [types, setTypes] = useState<Record<string, VariableSpec['type']>>({});
  const declaredNames = (declared ?? []).map((spec) => spec.name);
  const names = undeclaredAssignments(params, declaredNames);
  if (names.length === 0) return null;

  return (
    <div
      role="alert"
      className={cn(
        // The one answer to "what does a tinted box's edge look like"
        // (`noticeBox`). Six components each spelled their own before it
        // existed and no two agreed; this is not a seventh. Padding and radius
        // stay here, because those are scale decisions and a step panel is not
        // a page.
        noticeBox('warn'),
        'space-y-2.5 rounded-btn border px-2.5 py-2 text-xs text-warn-ink',
      )}
    >
      {names.map((name) => {
        const type = types[name] ?? 'string';
        const suggestion = nearestDeclared(name, declaredNames);
        return (
          <div key={name} className="space-y-1.5">
            <p className="leading-snug">{VARIABLE_LINT_COPY.undeclaredWrite(name, declaredNames)}</p>
            {!isDeclarableName(name) ? (
              /* Nothing can declare this name, so offering a button that would
                 be refused would be worse than saying why. Same sentence the
                 settings dialog uses for the same rule. */
              <p className="leading-snug">
                Letters, numbers and underscores only, not starting with a number — rename this
                row first.
              </p>
            ) : onDeclare ? (
              <div className="flex flex-wrap items-center gap-1.5">
                {/* The type is shown, not guessed silently: it is the half of
                    a declaration the author cannot see anywhere else on this
                    step, and a number declared as a string fails later and
                    elsewhere. The same native control Flow settings uses for
                    the same choice — one question, one shape. */}
                <select
                  aria-label={`Type for ${name}`}
                  className={cn(fieldClass, 'h-7 w-[104px] text-xs')}
                  value={type}
                  onChange={(event) =>
                    setTypes((current) => ({
                      ...current,
                      [name]: event.target.value as VariableSpec['type'],
                    }))
                  }
                >
                  {VARIABLE_TYPES.map((option) => (
                    <option key={option} value={option}>
                      {option}
                    </option>
                  ))}
                </select>
                <Button
                  size="sm"
                  variant="secondary"
                  icon={<Plus size={14} aria-hidden />}
                  onClick={() => onDeclare(declaration(name, type))}
                >
                  {`Declare '${name}'`}
                </Button>
                {suggestion && onRename && (
                  /* A near-miss is a typo far more often than it is a new
                     variable, and declaring the typo is the one outcome that
                     leaves no trace of the mistake. */
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => onRename(renameAssignment(params, name, suggestion))}
                  >
                    {`Rename to '${suggestion}'`}
                  </Button>
                )}
              </div>
            ) : (
              onEditVariables && (
                <button
                  type="button"
                  className="font-semibold underline underline-offset-2"
                  onClick={onEditVariables}
                >
                  Declare one in Flow settings
                </button>
              )
            )}
          </div>
        );
      })}
    </div>
  );
}
