/**
 * How documents are cut into pieces: the strategy, and for the strategies that
 * size, the piece size and overlap. One set of controls and one set of ranges
 * for the Settings tab's Splitting section and the create wizard's step 5
 * (journey review, 2026-12-13, decided 5b). The wizard used to say "tune it on
 * the Settings tab once it is created", a detour to another page for the one
 * setting most people change first.
 *
 * Values are strings, as typed: a half-typed number is not yet a number, and
 * the caller decides what to save. `splitErrors` says what is out of range.
 */

import {
  CHUNK_STRATEGIES,
  CHUNK_STRATEGY_HINT,
  CHUNK_STRATEGY_LABEL,
  STRATEGIES_WITH_SIZE,
  type ChunkStrategy,
} from '../../lib/knowledge';
import {
  Field,
  Input,
  Label,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '../ui';

export interface SplitValue {
  chunk_strategy: ChunkStrategy;
  chunk_target_tokens: string;
  chunk_overlap_pct: string;
}

/** The server's own defaults, for a knowledge base that does not exist yet. */
export const DEFAULT_SPLIT: SplitValue = {
  chunk_strategy: 'auto',
  chunk_target_tokens: '800',
  chunk_overlap_pct: '15',
};

/** The ranges the endpoint accepts (`knowledge_api`, `ge`/`le`). */
export const PIECE_SIZE_RANGE = [64, 4000] as const;
export const OVERLAP_RANGE = [0, 50] as const;

const inIntRange = (value: string, [low, high]: readonly [number, number]) => {
  const n = Number(value);
  return value.trim() !== '' && Number.isInteger(n) && n >= low && n <= high;
};

/** What is out of range, in words, per field; empty when it can be saved. */
export function splitErrors(value: SplitValue): {
  chunk_target_tokens?: string;
  chunk_overlap_pct?: string;
} {
  return {
    ...(!inIntRange(value.chunk_target_tokens, PIECE_SIZE_RANGE) && {
      chunk_target_tokens: 'Between 64 and 4,000 tokens.',
    }),
    ...(!inIntRange(value.chunk_overlap_pct, OVERLAP_RANGE) && {
      chunk_overlap_pct: 'Between 0 and 50%.',
    }),
  };
}

export function SplitControls({
  idSuffix,
  value,
  onChange,
}: {
  /** Makes the control ids unique on the page: `split-target-{idSuffix}`. */
  idSuffix: string;
  value: SplitValue;
  onChange: (patch: Partial<SplitValue>) => void;
}) {
  const sizes = STRATEGIES_WITH_SIZE.includes(value.chunk_strategy);
  const errors = splitErrors(value);
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-col gap-1.5">
        <Label htmlFor={`split-strategy-${idSuffix}`}>Split by</Label>
        <Select
          value={value.chunk_strategy}
          onValueChange={(next) => onChange({ chunk_strategy: next as ChunkStrategy })}
        >
          <SelectTrigger id={`split-strategy-${idSuffix}`} aria-label="Split by">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {CHUNK_STRATEGIES.map((strategy) => (
              <SelectItem key={strategy} value={strategy}>
                {CHUNK_STRATEGY_LABEL[strategy]}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <p className="text-xs text-ink-3">{CHUNK_STRATEGY_HINT[value.chunk_strategy]}</p>
      </div>
      {sizes && (
        <div className="grid gap-4 sm:grid-cols-2">
          {/* The stored value is `chunk_target_tokens`. It was labelled "Words
              per piece", which was wrong by a third, and its range was said
              nowhere, so an out-of-range value just greyed Save out. */}
          <Field
            htmlFor={`split-target-${idSuffix}`}
            label="Piece size (tokens)"
            hint="64 to 4,000. A token is about three-quarters of a word."
            error={errors.chunk_target_tokens}
          >
            {(field) => (
              <Input
                {...field}
                type="number"
                min={PIECE_SIZE_RANGE[0]}
                max={PIECE_SIZE_RANGE[1]}
                value={value.chunk_target_tokens}
                onChange={(event) => onChange({ chunk_target_tokens: event.target.value })}
              />
            )}
          </Field>
          <Field
            htmlFor={`split-overlap-${idSuffix}`}
            label="Overlap (%)"
            hint="0 to 50. Repeats a little text between neighbouring pieces, so an idea split down the middle is still findable from either side."
            error={errors.chunk_overlap_pct}
          >
            {(field) => (
              <Input
                {...field}
                type="number"
                min={OVERLAP_RANGE[0]}
                max={OVERLAP_RANGE[1]}
                value={value.chunk_overlap_pct}
                onChange={(event) => onChange({ chunk_overlap_pct: event.target.value })}
              />
            )}
          </Field>
        </div>
      )}
    </div>
  );
}
