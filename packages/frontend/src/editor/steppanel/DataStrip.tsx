/**
 * DataStrip — what this run starts with, on the trigger, as one strip.
 *
 * ## The gap it closes
 *
 * A trigger's panel used to open with an Input card saying "This step starts
 * the flow — it has no input", which is false: a test run starts with whatever
 * payload the author supplied, and supplying it was a separate errand behind
 * the run control's menu. Meanwhile `input_schema` sat in the body asking for a
 * *shape*, one line under where a payload would go, so authors described their
 * payload and watched the run emit `{}`.
 *
 * Four properties carried over from the card this grew out of:
 *
 * - **Data before shape.** You provide a payload; the declared field list is a
 *   by-product and never a place values are typed. It survives here as a **tab
 *   boundary** rather than a vertical one, and the `Fields` tab says so.
 * - **Test data is the Test with selection.** The strip shows the picked
 *   test case's trigger items, or a past run's recorded payload. On the
 *   trigger it is read-only: test cases are managed on the Evals page
 *   (evals-only test data), so the strip links there rather than editing. The
 *   editing sources below stay for a caller that passes `onChange`.
 * - **Never two truths.** There is one stored value; nothing can outrank
 *   anything, so no screen can show a payload a run does not use.
 * - **Every fixture states where it lives.** One chip names the case or run.
 *
 * ## Why a strip and not two cards
 *
 * `TestDataCard` and a "Fields it sends to later steps" card were two adjacent
 * mounts showing **one payload and its derived shape** — the last piece of the
 * original one-payload-three-copies complaint still standing once the trigger
 * card landed. They are now one strip with two tabs.
 *
 * **Collapsed shows names; expanded shows values.** That is the whole answer to
 * "a large payload must not sit open in every side panel". Names are bounded by
 * field count — a 5 MB payload still has about twenty — and names are what an
 * author needs in order to write `$json['email']`. Values are the unbounded
 * half, so they go behind a click *and* a scroll container that caps itself
 * rather than growing the panel.
 *
 * **Open by role, not by taste.** A trigger's payload is not written *against*
 * by the trigger's own fields, so it rests collapsed. An empty one rests
 * **open**, because there the card is not showing data, it is asking for some,
 * and a closed request is a request nobody answers. (`InputCard`, on a
 * non-trigger, stays open for the mirror reason: its fields *are* what you
 * write against.)
 *
 * **The sources menu is in the body, not the header.** The design put `Edit ▾`
 * on the summary row, and `StepCard`'s collapsible shape renders its header
 * inside a `<summary>` — where any click toggles the disclosure, so a menu
 * there would open and close the strip instead of opening itself. The chip
 * (inert) stays in the header; the control moved one row down.
 */

import {
  Check,
  ChevronDown,
  History,
  Pencil,
  Pin,
  Radio,
  RefreshCw,
  Rewind,
  Trash2,
  Type,
  Zap,
} from 'lucide-react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useState, type ReactNode } from 'react';
import { Link } from 'react-router';

import { Button, Input, Menu, MenuContent, MenuItem, MenuTrigger } from '../../components/ui';
import { createFlowCase, flowSuitesKey, updateEvalCase } from '../../lib/api/evals';
import { cn } from '../../lib/ui/utils';
import { SchemaBuilder } from '../params/SchemaBuilder';
import { relativeTime } from '../../lib/ui/format';
import { PollSampleSection } from '../test-data/PollSampleSection';
import { PreviousRunPicker } from '../run/PreviousRunPicker';
import { TestDataForm } from '../test-data/TestDataForm';
import { WebhookCaptureSection } from '../test-data/WebhookCaptureSection';
import type { NodeRunState } from '../run/run';
import {
  oversize,
  parseTestData,
  testDataFieldCount,
  testDataItemsDropped,
  testDataToText,
} from '../test-data/test-data';
import type { PinnedItem, TestDataSource } from '../types';
import { useTestWith } from '../test-data/use-test-with';
import { useTriggerTestData } from '../test-data/use-trigger-test-data';
import { CompactEmpty, StepCard } from './StepCard';
import { flattenItem, sampleText } from './InputCard';
import { TriggerDataTable } from './TriggerDataTable';

/** The sentence that says how later steps read the test data. Kept as one
 *  string so the empty state, the editor footer, and the collapsed summary
 *  cannot drift apart. */
const PIN_HINT = (
  <>
    Later steps read it with <code className="font-mono">{"{{ $json['field'] }}"}</code>.
  </>
);

/** Where the test data lives: the Test with selection. */
export interface TestDataOrigin {
  kind: 'case' | 'run' | 'none';
  caseName?: string;
  runId?: string;
  /** A change can't edit the source and saves a new test case instead. */
  savesNewCase?: boolean;
  /** Where the picked case is edited — its suite on the Evals page. */
  editHref?: string;
}

/** A trigger card's title and icon say where its data came
 *  from: a run's data is never called test data. */
function dataCard(origin: TestDataOrigin | undefined): { title: string; icon: typeof Pin } {
  if (origin?.kind === 'run') return { title: `From run #${(origin.runId ?? '').slice(-6)}`, icon: History };
  return { title: 'Test data', icon: Pin };
}

/** The chip's words. */
export function originLabel(origin: TestDataOrigin | undefined): string {
  if (!origin || origin.kind === 'none') return 'No data';
  if (origin.kind === 'run') return `Run #${(origin.runId ?? '').slice(-6)}`;
  return `Test case “${origin.caseName ?? '…'}”`;
}

/** The footer's "where it is kept" half. */
function keptLine(origin: TestDataOrigin | undefined): string {
  if (!origin || origin.kind === 'none') return 'no test case picked';
  if (origin.savesNewCase) {
    return origin.kind === 'run'
      ? `recorded by run #${(origin.runId ?? '').slice(-6)} · a change saves a new test case`
      : 'from another flow’s tests · a change saves a new test case';
  }
  return `saved in “${origin.caseName ?? 'this test case'}”`;
}

/** The chip's words for a fixture's provenance, kept for the run panels that
 *  still record one (`settings.test_data_sources`). */
export function sourceLabel(source: TestDataSource | undefined): string {
  if (!source) return 'Entered by hand';
  const when = source.at ? ` · ${relativeTime(source.at)}` : '';
  switch (source.kind) {
    case 'previous_run':
      return `From run #${(source.run_id ?? '').slice(-6)}${when}`;
    case 'captured':
      return `Caught from a real request${when}`;
    case 'last_delivery':
      return `From the last real delivery${when}`;
    default:
      return `Entered by hand${when}`;
  }
}

/** Which way in the author picked. `paste` is hand entry that opens on the JSON
 *  view — the same document, the other door. */
type Editor = 'closed' | 'manual' | 'paste' | 'previous-run' | 'capture' | 'sample';

export interface DataStripProps {
  /** The trigger's fixture — its `pinned_data` entry. */
  items?: PinnedItem[];
  /** The trigger's declared `input_schema`, which turns hand entry into a form. */
  schema?: Record<string, unknown>;
  /** The `input_schema` param itself. Absorbing the "Fields it sends to
   *  later steps" card is what makes this a strip rather than a card: it was a
   *  second mount describing the *same* payload, one below the other, which is
   *  how a shape came to read as a second thing to fill in. Omitted when the
   *  manifest has no such param, and then there is no `Fields` tab at all. */
  schemaField?: SchemaFieldSpec;
  onSchemaChange?: (next: unknown) => void;
  /** Write the test data; `null` clears it. Omitted when the panel is
   *  read-only, and then the card is a display. */
  onChange?: (items: PinnedItem[] | null, source?: TestDataSource) => void;
  /** Where the data lives: a test case or a past run. */
  origin?: TestDataOrigin;
  /** A refusal from the store, shown on the card. */
  saveError?: string | null;
  /** The flow and node, for the sources that ask the server for a payload. */
  flowId?: string;
  nodeId?: string;
  nodeType?: string;
  /** A polling trigger (the shipped one or a declarative one): offers "Fetch a
   *  sample now". */
  canSample?: boolean;
  /** Adopt a caught payload's shape as `input_schema`, the way the capture
   *  section always has — one gesture, both outcomes. */
  onUseFields?: (schema: unknown) => void;
  /** The run this step took part in, for the "used by" line. */
  runId?: string;
  runState?: NodeRunState;
}

/** A schema param's value read as an object, or undefined when it is blank or
 *  half-typed — the same tolerance `ParamPanel`'s `schemaParam` applies. */
function schemaFor(value: unknown): Record<string, unknown> | undefined {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : undefined;
}

/** The `input_schema` param, as the strip needs it. A narrow shape rather than
 *  the whole `ParamField`: the strip renders one control, and taking the field
 *  type would make it a party to the manifest's evolution for no gain. */
export interface SchemaFieldSpec {
  label: string;
  description?: string | null;
  required?: boolean;
  value: unknown;
}

export function DataStrip({
  items,
  schema,
  schemaField,
  onSchemaChange,
  onChange,
  origin,
  saveError,
  flowId,
  nodeId,
  nodeType,
  canSample: pollable,
  onUseFields,
  runId,
  runState,
}: DataStripProps) {
  const has = (items?.length ?? 0) > 0;
  const [editor, setEditor] = useState<Editor>('closed');
  const [text, setText] = useState('');
  /* A refusal from one of the *data* sources, which do not go through the
     parser and so have nowhere else to say it. Cleared whenever another source
     is opened — an old complaint beside a new payload is a lie. */
  const [refused, setRefused] = useState<string | null>(null);

  /** Save a fixture that came from data rather than from text, unless it is
   *  over the cap. Whole object or nothing: a payload sliced at a byte boundary
   *  is a broken object, not a smaller one. */
  const useItems = (picked: PinnedItem[], recorded: TestDataSource) => {
    const tooBig = oversize(picked);
    if (tooBig) {
      setRefused(tooBig.problem);
      return;
    }
    setRefused(null);
    onChange?.(picked, recorded);
    setEditor('closed');
  };

  const openManual = (mode: 'manual' | 'paste') => {
    setText(testDataToText(items));
    setRefused(null);
    setEditor(mode);
  };

  const parsed = parseTestData(text);
  const save = () => {
    if (!parsed.ok) return;
    onChange?.(
      parsed.items.length > 0 ? parsed.items : null,
      parsed.items.length > 0 ? { kind: 'manual', at: new Date().toISOString() } : undefined,
    );
    setEditor('closed');
  };

  const accessory = has ? (
    <span className="flex items-center gap-1.5 rounded-full bg-surface-2 px-2 py-0.5 text-xs text-ink-2">
      <span className="size-1.5 rounded-full bg-brand" aria-hidden />
      {originLabel(origin)}
    </span>
  ) : (
    <span className="rounded-full bg-surface-2 px-2 py-0.5 text-xs text-ink-3">Not set</span>
  );
  const refusal = refused ?? saveError ?? null;

  /* A manual trigger has no real sender, so "catch a real one" is *omitted*
     rather than shown disabled — a menu item that can never do anything is a
     dead end with a tooltip. */
  const canCapture = nodeType === 'tamtree.webhook_trigger' && Boolean(flowId && nodeId);
  const canSample = Boolean(pollable && flowId && nodeId);

  const sourcesMenu = (label: string) => (
    <Menu>
      <MenuTrigger asChild>
        <Button variant={has ? 'ghost' : 'secondary'} size="sm">
          {label}
          <ChevronDown className="ml-1 size-3.5" aria-hidden />
        </Button>
      </MenuTrigger>
      <MenuContent className="min-w-[240px]">
        <MenuItem icon={<Type className="size-4" />} onSelect={() => openManual('manual')}>
          Enter it by hand
        </MenuItem>
        <MenuItem
          icon={<Rewind className="size-4" />}
          disabled={!flowId || !nodeId}
          onSelect={() => setEditor('previous-run')}
        >
          Use data from a previous run
        </MenuItem>
        {canCapture && (
          <MenuItem icon={<Radio className="size-4" />} onSelect={() => setEditor('capture')}>
            Catch a real one
          </MenuItem>
        )}
        {canSample && (
          <MenuItem icon={<RefreshCw className="size-4" />} onSelect={() => setEditor('sample')}>
            Fetch a sample now
          </MenuItem>
        )}
        <MenuItem icon={<Pencil className="size-4" />} onSelect={() => openManual('paste')}>
          Paste JSON
        </MenuItem>
      </MenuContent>
    </Menu>
  );

  if (editor === 'manual' || editor === 'paste') {
    return (
      <StepCard title="Test data" icon={Pin} accessory={accessory}>
        <TestDataForm
          text={text}
          onChange={setText}
          schema={schema}
          initialView={editor === 'paste' ? 'json' : undefined}
          autoFocus
        />
        {saveError && <p className="text-xs leading-snug text-warn-ink">{saveError}</p>}
        <div className="flex items-center justify-end gap-1.5">
          <Button variant="ghost" size="sm" onClick={() => setEditor('closed')}>
            Cancel
          </Button>
          <Button
            size="sm"
            disabled={!parsed.ok}
            icon={<Check className="size-3.5" aria-hidden />}
            onClick={save}
          >
            Save
          </Button>
        </div>
        <p className="text-xs leading-snug text-ink-3">
          {PIN_HINT} Leave it empty to run with no data.
        </p>
      </StepCard>
    );
  }

  if (editor === 'previous-run' && flowId && nodeId) {
    return (
      <StepCard title="Test data" icon={Pin} accessory={accessory}>
        {refusal && <p className="text-xs leading-snug text-warn-ink">{refusal}</p>}
        <PreviousRunPicker
          flowId={flowId}
          nodeId={nodeId}
          onCancel={() => setEditor('closed')}
          onUse={(picked, run) =>
            /* Straight in as items: `ports.main` is already `list[Item]`, so a
               run that emitted twelve items yields a twelve-item fixture with
               nothing parsed and no boundary to guess. */
            useItems(picked, {
              kind: 'previous_run',
              run_id: run.id,
              at: new Date().toISOString(),
            })
          }
        />
      </StepCard>
    );
  }

  if (editor === 'sample' && flowId && nodeId) {
    return (
      <StepCard title="Test data" icon={Pin} accessory={accessory}>
        {refusal && <p className="text-xs leading-snug text-warn-ink">{refusal}</p>}
        <PollSampleSection
          flowId={flowId}
          nodeId={nodeId}
          onUse={(picked) =>
            useItems(
              picked.map((json) => ({ json })),
              { kind: 'captured', at: new Date().toISOString() },
            )
          }
        />
        <div className="flex items-center justify-end">
          <Button variant="ghost" size="sm" onClick={() => setEditor('closed')}>
            Done
          </Button>
        </div>
      </StepCard>
    );
  }

  if (editor === 'capture' && flowId && nodeId) {
    return (
      <StepCard title="Test data" icon={Pin} accessory={accessory}>
        {refusal && <p className="text-xs leading-snug text-warn-ink">{refusal}</p>}
        <WebhookCaptureSection
          flowId={flowId}
          nodeId={nodeId}
          onUseFields={(next) => onUseFields?.(next)}
          onUsePayload={(payload) =>
            useItems([{ json: payload }], { kind: 'captured', at: new Date().toISOString() })
          }
        />
        <div className="flex items-center justify-end">
          <Button variant="ghost" size="sm" onClick={() => setEditor('closed')}>
            Done
          </Button>
        </div>
      </StepCard>
    );
  }

  /* **Empty rests open**, and that is the one place the collapse rule inverts.
     Collapsed is right when the strip is *showing* something an author can
     glance past; here it is *asking* for something, and a request behind a
     twisty is a request nobody answers. Not collapsible at all rather than
     open-by-default: there is nothing to collapse to — the summary line would
     be the empty state, said twice. */
  /* Read-only (the trigger, evals-only test data): what a test starts with is
     the picked case's data, edited on the Evals page. The Fields tab's schema
     is the workflow's, not test data, so it stays editable here. */
  if (!has && !onChange) {
    return (
      <StepCard title={dataCard(origin).title} icon={dataCard(origin).icon} accessory={accessory}>
        <CompactEmpty icon={Pin}>
          {origin?.kind === 'case'
            ? `“${origin.caseName ?? 'This test case'}” starts with no data. `
            : origin?.kind === 'run'
              ? `Run #${(origin.runId ?? '').slice(-6)} recorded no data for this trigger. `
              : 'With no data picked, a run starts with nothing here. Pick a run or test case in Tests to run on its data. '}
          {PIN_HINT}
        </CompactEmpty>
        <EvalsLink origin={origin} />
        {schemaField && (
          <SchemaBuilder
            label={schemaField.label}
            description={schemaField.description}
            required={schemaField.required}
            value={schemaField.value}
            onChange={(next) => onSchemaChange?.(next)}
          />
        )}
      </StepCard>
    );
  }

  if (!has) {
    return (
      <StepCard title="No test data yet" icon={Pin} accessory={accessory}>
        {refusal && <p className="text-xs leading-snug text-warn-ink">{refusal}</p>}
        {/* Honest about the consequence, not just the absence — and "run with
            no data" is a real choice, said out loud, so the card never reads as
            an unfinished form. */}
        <CompactEmpty icon={Pin}>
          {origin?.kind === 'case'
            ? `“${origin.caseName ?? 'This test case'}” starts with no data. `
            : 'A test starts with no data. '}
          {PIN_HINT} Steps that read{' '}
          <code className="font-mono">{"{{ $json['…'] }}"}</code> will find nothing.
        </CompactEmpty>
        {onChange && (
          <div className="flex items-center gap-2">
            {sourcesMenu('Add sample data')}
            <span className="text-xs text-ink-3">
              or test with no data
            </span>
          </div>
        )}
      </StepCard>
    );
  }

  const fields = flattenItem(items![0]?.json);
  const count = testDataFieldCount(items);

  /* Names, not values — the collapsed half of the strip's rule. Bounded by
     field count rather than payload size, so this line is the same length for a
     5 MB fixture as for a 500-byte one. Six then a count: past that the line
     wraps in a 360px dock and stops being a glance. */
  const NAMES_SHOWN = 6;
  const shownNames = fields.slice(0, NAMES_SHOWN).map((field) => field.path);
  const moreNames = fields.length - shownNames.length;

  return (
    <StepCard
      title={`${dataCard(origin).title} · ${count === 1 ? '1 field' : `${count} fields`}`}
      icon={dataCard(origin).icon}
      accessory={accessory}
      collapsible
      /* Collapsed by role: a trigger's payload is not written *against* by the
         trigger's own fields, so it rests shut. What stays visible is the part
         an author needs at a glance — the names, and where they are kept. */
      defaultOpen={false}
      description={
        shownNames.length > 0 ? (
          <span>
            <span className="font-mono">
              {shownNames.join(' · ')}
              {moreNames > 0 && ` · +${moreNames}`}
            </span>
            <span className="mt-0.5 block text-ink-3">{PIN_HINT}</span>
          </span>
        ) : (
          <>This payload is an object with no fields on it. {PIN_HINT}</>
        )
      }
    >
      <DataStripBody
        items={items!}
        fields={fields}
        count={count}
        schemaField={schemaField}
        onSchemaChange={onSchemaChange}
        onChange={onChange}
        sourcesMenu={sourcesMenu}
        origin={origin}
        runId={runId}
        runState={runState}
      />
    </StepCard>
  );
}

/**
 * The `Fields` tab's line: how many fields are described, and how many of them
 * the payload beside it actually carries.
 *
 * Moved here from `ParamPanel` with the card it belonged to, and kept
 * rather than replaced by a generic sentence, because **the coverage half is
 * the whole point**: "2 fields · derived from your test data" is a different
 * claim from "2 fields", and it is the one that stops the tab reading as a
 * second place to type values. It is also the only place the two halves of this
 * strip are compared — a shape that describes fields the payload does not have
 * is the drift the two stacked cards existed to surface, and merging them must
 * not lose it.
 */
export function schemaSummary(
  schema: Record<string, unknown> | undefined,
  items: PinnedItem[] | undefined,
): string {
  const properties = schema?.['properties'];
  const declared =
    properties && typeof properties === 'object' && !Array.isArray(properties)
      ? Object.keys(properties as Record<string, unknown>)
      : [];
  if (declared.length === 0) {
    return 'Nothing described yet — later steps can still read whatever arrives.';
  }
  const fixture = items?.[0]?.json ?? {};
  const covered = declared.filter((name) => name in fixture).length;
  const count = `${declared.length} field${declared.length === 1 ? '' : 's'}`;
  if (covered === 0) return `${count} · what later steps can offer before this runs`;
  if (covered === declared.length) return `${count} · every one is in your test data`;
  return `${count} · ${covered} of them in your test data`;
}

/** Rows past this and the strip earns a search box: a contract with sixty
 *  fields is a scroll, not a list, and the data picker draws the same line. */
const SEARCH_ABOVE = 12;

/**
 * The open half: the payload's values, the declared shape, and the sentence
 * that says what a fixture is.
 *
 * **`Data | Fields` is the tab boundary that used to be a vertical one.** Two
 * cards stacked said "here is your payload, and separately here is its shape",
 * and the shape card being *below* the payload is what made it read as a second
 * thing to fill in. Side by side as tabs they read as two views of one payload,
 * which is what they are — and `Data` is the default, because data comes before
 * shape and the whole card exists to make that the easier path.
 */
function DataStripBody({
  items,
  fields,
  count,
  schemaField,
  onSchemaChange,
  onChange,
  sourcesMenu,
  origin,
  runId,
  runState,
}: {
  items: PinnedItem[];
  fields: { path: string; value: unknown }[];
  count: number;
  schemaField?: SchemaFieldSpec;
  onSchemaChange?: (next: unknown) => void;
  onChange?: (items: PinnedItem[] | null, source?: TestDataSource) => void;
  sourcesMenu: (label: string) => ReactNode;
  origin?: TestDataOrigin;
  runId?: string;
  runState?: NodeRunState;
}) {
  const [tab, setTab] = useState<'data' | 'fields'>('data');
  const [query, setQuery] = useState('');
  const needle = query.trim().toLowerCase();
  const shown = needle
    ? fields.filter(
        (field) =>
          field.path.toLowerCase().includes(needle) ||
          sampleText(field.value).toLowerCase().includes(needle),
      )
    : fields;

  return (
    <>
      {schemaField && (
        <div role="tablist" className="flex items-center gap-1">
          {(['data', 'fields'] as const).map((name) => (
            <button
              key={name}
              type="button"
              role="tab"
              aria-selected={tab === name}
              onClick={() => setTab(name)}
              className={cn(
                'touch-target rounded-sm px-2 py-1 text-sm font-semibold',
                tab === name ? 'bg-brand-soft text-brand-ink' : 'text-ink-2 hover:bg-surface-2',
              )}
            >
              {name === 'data' ? 'Data' : 'Fields'}
            </button>
          ))}
        </div>
      )}

      {tab === 'data' ? (
        <>
          {fields.length > SEARCH_ABOVE && (
            <Input
              aria-label="Search this payload"
              placeholder="Search this payload"
              className="touch-target text-sm"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          )}
          {fields.length === 0 ? (
            <CompactEmpty icon={Zap}>This payload is an object with no fields on it.</CompactEmpty>
          ) : shown.length === 0 ? (
            <p className="text-sm text-ink-3">No field matches “{query}”.</p>
          ) : (
            /* **The cap, and why it scrolls inside itself.** A fixture with two
               hundred fields would otherwise push every control below it off
               the panel — the sources menu, the footer sentence, and every
               field of the step being configured. ~180px is about seven rows,
               which is enough to read a payload's shape without the strip
               becoming the panel. */
            <ul className="max-h-[180px] divide-y divide-line overflow-y-auto overflow-x-hidden rounded-btn border border-line">
              {shown.map((field) => (
                <li key={field.path} className="flex min-w-0 items-center gap-2 px-2.5 py-1.5">
                  <code className="min-w-0 shrink-0 truncate font-mono text-xs text-ink">
                    {field.path}
                  </code>
                  <span className="min-w-0 flex-1 truncate text-right font-mono text-xs text-ink-3">
                    {sampleText(field.value)}
                  </span>
                </li>
              ))}
            </ul>
          )}

          {testDataItemsDropped(items) && (
            <p className="text-xs leading-snug text-warn-ink">
              This fixture holds {items.length} items. A test run currently starts with the first
              one.
            </p>
          )}

          {!onChange && <EvalsLink origin={origin} />}
          {onChange && (
            <div className="flex items-center gap-1.5">
              {sourcesMenu('Change')}
              {!origin?.savesNewCase && (
              <Button
                variant="ghost"
                size="sm"
                icon={<Trash2 className="size-3.5" aria-hidden />}
                onClick={() => onChange(null)}
              >
                Clear
              </Button>
              )}
            </div>
          )}
        </>
      ) : (
        schemaField && (
          <>
            {/* Data before shape, said out loud on the side that is not data,
                and with the coverage count that is the only comparison between
                the two tabs. */}
            <p className="text-xs leading-snug text-ink-3">
              {schemaSummary(schemaFor(schemaField.value), items)} Describing a field here does not
              supply it — that is the Data tab.
            </p>
            <SchemaBuilder
              label={schemaField.label}
              description={schemaField.description}
              required={schemaField.required}
              value={schemaField.value}
              onChange={(next) => onSchemaChange?.(next)}
              fixtureValues={items[0]?.json as Record<string, unknown> | undefined}
            />
          </>
        )
      )}

      {/* Lifetime and safety in one sentence — the sentence the old modal
          buried at its foot and the panel never said at all. Outside the tabs,
          because it is true of the fixture and not of either view of it, and so
          it is visible whenever the strip is open. */}
      <p className="text-xs leading-snug text-ink-3">
        {count === 1 ? '1 field' : `${count} fields`} · {keptLine(origin)} · testing only, never a
        live run
        {runId && runState?.status === 'succeeded' && <> · used by run #{runId.slice(-6)}</>}
      </p>
    </>
  );
}

/** "Edit in Evals" for a picked case; the way to manage tests otherwise. */
function EvalsLink({ origin }: { origin?: TestDataOrigin }) {
  if (!origin?.editHref) return null;
  return (
    <p className="text-xs leading-snug text-ink-3">
      {origin.kind === 'case' ? 'Test data is part of the test case. ' : 'Test data lives in test cases. '}
      <Link to={origin.editHref} className="font-medium text-brand-ink hover:underline">
        {origin.kind === 'case' ? 'Edit in Evals' : 'Manage tests in Evals'}
      </Link>
    </p>
  );
}

/**
 * The trigger's data, as `TriggerDataTable`, read
 * through `useTriggerTestData`. Where an edit goes:
 *
 * - a case from this flow's own tests is picked → that case's trigger items,
 *   the same `updateEvalCase` write Pin output → Edit makes (A);
 * - a case from another flow's tests, or a past run → nowhere: read-only;
 * - nothing picked → the trigger's pin (`typedItems`), through `onTypedChange`.
 */
export function TriggerDataStrip({
  typedItems,
  onTypedChange,
  ...props
}: Omit<DataStripProps, 'items' | 'onChange' | 'origin' | 'saveError'> & {
  typedItems?: PinnedItem[];
  onTypedChange?: (items: PinnedItem[] | null) => void;
}) {
  const data = useTriggerTestData(props.flowId, props.nodeId);
  const { chooseCase } = useTestWith();
  const queryClient = useQueryClient();
  const typed = typedItems ?? [];
  const writeCase = useMutation({
    mutationFn: async (items: PinnedItem[] | null) => {
      const testCase = data.testCase;
      if (!testCase) return;
      const fixture = testCase.fixture ?? { v: 1 as const, scope: { kind: 'flow' as const } };
      await updateEvalCase(testCase.suite_id, testCase.id, {
        fixture: {
          ...fixture,
          trigger: {
            ...(fixture.trigger ?? {}),
            items: (items ?? []) as unknown as Array<Record<string, unknown>>,
          },
        },
      });
      await queryClient.invalidateQueries({ queryKey: flowSuitesKey(props.flowId!) });
    },
  });
  const onChange =
    data.kind === 'none'
      ? onTypedChange
      : data.kind === 'case' && data.ownCase && props.flowId && onTypedChange
        ? (items: PinnedItem[] | null) => writeCase.mutate(items)
        : undefined;
  const saveAsCase = useMutation({
    mutationFn: () =>
      createFlowCase(props.flowId!, {
        name: caseNameFor(typed),
        fixture: {
          v: 1,
          scope: { kind: 'flow' },
          trigger: { items: typed as unknown as Array<Record<string, unknown>> },
        },
        source: 'manual',
      }),
    /* Picking the new case is the confirmation: the chip turns into
       "Test case: <name>" and the values show read-only. */
    onSuccess: async (created) => {
      await queryClient.invalidateQueries({ queryKey: flowSuitesKey(props.flowId!) });
      chooseCase(created.id);
    },
  });

  return (
    <TriggerDataTable
      items={data.kind === 'none' ? typed : data.items}
      origin={{
        kind: data.kind,
        caseName: data.caseName,
        runId: data.runId,
        editHref: data.editHref,
        shared: data.kind === 'case' && !data.ownCase,
      }}
      schema={props.schema}
      schemaField={props.schemaField}
      onSchemaChange={props.onSchemaChange}
      onChange={onChange}
      onSaveAsCase={props.flowId ? () => saveAsCase.mutate() : undefined}
      saving={saveAsCase.isPending}
      saveError={errorText(writeCase.error ?? saveAsCase.error)}
    />
  );
}

function errorText(error: unknown): string | null {
  if (!error) return null;
  return error instanceof Error ? error.message : 'Couldn’t save the test case.';
}

/** A new case's name, from the first short text value typed — "group chats"
 *  reads better in Tests than a date. */
function caseNameFor(items: PinnedItem[]): string {
  const first = Object.values(items[0]?.json ?? {}).find(
    (value): value is string => typeof value === 'string' && value.trim() !== '',
  );
  if (!first) return 'Typed values';
  const trimmed = first.trim();
  return trimmed.length > 40 ? `${trimmed.slice(0, 39)}…` : trimmed;
}
