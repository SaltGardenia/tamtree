/**
 * The Cloud Function step's two pickers that the param registry
 * cannot draw on its own: one Connection list across the connection types the
 * provider accepts, and the Lambda Function field as a searchable list.
 *
 * **One Connection, not one slot per type.** A Lambda step accepts an AWS role
 * or AWS access keys. Two stacked slots read as two things to fill in, and a
 * slot had no way to be emptied, so a step that once had keys kept them, unused,
 * beside the role it actually called with. Choosing here sets the chosen type's
 * slot and clears the others; the step's own preference order
 * (`_StepConnection.bind`, role first) is what this list shows as selected
 * when an older step still has more than one.
 *
 * **The Function field is the list.** It replaced a separate "Your functions"
 * card. It stays free text underneath: a connection may be allowed to *call* a
 * function it is not allowed to list, so the list is a suggestion
 * (`Combobox`'s `allowCustom`), never a vocabulary.
 *
 * **Shapes come from the function.** *Ask the function* sends
 * `{"v": 1, "describe": true}` and writes its answer into `input_schema` and
 * `output_schema`; running the step from the editor does the same for a shape
 * that is still empty. Never on save: the customer's cloud may be unreachable.
 */
import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { Plus } from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router';

import {
  Button,
  Combobox,
  Select,
  SelectContent,
  SelectItem,
  SelectSeparator,
  SelectTrigger,
  SelectValue,
} from '../../components/ui';
import { ConnectionStatus } from '../../components/fields/ConnectionStatus';
import { describeCloudFunction, listCloudFunctions } from '../../lib/api/cloud-functions';
import { listCredentials, listCredentialTypes } from '../../lib/api/credentials';
import { PanelField } from '../params/PanelField';

/** Pages fetched for the list before it stops asking: the provider pages at 50,
 *  and a function past the 500th is still one typed name away. */
const MAX_PAGES = 10;

/** A Select value that is a create path, not a connection. */
const CREATE_PREFIX = '__create:';

export interface CloudConnectionRowProps {
  /** The types this provider accepts, in the order the step prefers them. */
  types: readonly string[];
  /** The order the list shows them in. */
  menuOrder: readonly string[];
  /** The step's bound connections, by type. */
  bound: Record<string, string | null | undefined>;
  onChange: (type: string, credentialId: string | null) => void;
}

export function CloudConnectionRow({ types, menuOrder, bound, onChange }: CloudConnectionRowProps) {
  const credentials = useQuery({ queryKey: ['credentials'], queryFn: listCredentials });
  const kinds = useQuery({ queryKey: ['credential-types'], queryFn: listCredentialTypes });
  const kindLabel = (type: string) =>
    kinds.data?.items.find((entry) => entry.type === type)?.display_name ?? type;

  const items = (credentials.data?.items ?? [])
    .filter((entry) => types.includes(entry.type))
    .sort((a, b) => menuOrder.indexOf(a.type) - menuOrder.indexOf(b.type));
  const boundTypes = types.filter((type) => Boolean(bound[type]));
  const usedType = boundTypes[0] ?? null;
  const selectedId = usedType ? (bound[usedType] ?? '') : '';
  const unused = boundTypes.slice(1);
  // A type the server does not list (the Google bot, until an operator sets it
  // up) cannot be created, so it is not offered.
  const known = kinds.data?.items;
  // Until the types load there is no name to offer a create path under; a
  // raw `aws_sigv4` in the list is worse than the item arriving a beat later.
  const creatable = known
    ? menuOrder.filter((type) => known.some((entry) => entry.type === type))
    : [];

  const navigate = useNavigate();
  const selected = items.find((item) => item.id === selectedId);

  const choose = (id: string) => {
    // The create paths are the list's last items, so both stay one pick
    // away without a second line of links under the picker.
    if (id.startsWith(CREATE_PREFIX)) {
      navigate(`/credentials/new?type=${encodeURIComponent(id.slice(CREATE_PREFIX.length))}`);
      return;
    }
    const entry = items.find((item) => item.id === id);
    if (!entry) return;
    onChange(entry.type, id);
    for (const type of types) {
      if (type !== entry.type && bound[type]) onChange(type, null);
    }
  };

  return (
    <PanelField label="Connection">
      <Select value={selectedId || undefined} onValueChange={choose}>
        <SelectTrigger aria-label="Connection">
          <SelectValue placeholder="Choose a connection" />
        </SelectTrigger>
        <SelectContent>
          {items.map((entry) => (
            <SelectItem key={entry.id} value={entry.id}>
              {entry.name} · {kindLabel(entry.type)}
            </SelectItem>
          ))}
          {creatable.length > 0 && items.length > 0 && <SelectSeparator />}
          {creatable.map((type) => (
            <SelectItem
              key={`${CREATE_PREFIX}${type}`}
              value={`${CREATE_PREFIX}${type}`}
            >
              <span className="flex items-center gap-1.5 font-semibold text-brand-ink">
                <Plus className="size-3.5" aria-hidden />
                New {kindLabel(type)}
              </span>
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      {selected && <ConnectionStatus credential={selected} kindLabel={kindLabel(selected.type)} />}
      {!selected && items.length === 0 && (
        <p className="text-sm text-ink-3">Nothing saved for this yet. Create one from the list.</p>
      )}
      {unused.length > 0 && (
        <p className="text-xs leading-snug text-warn-ink">
          This step also has {unused.map(kindLabel).join(' and ')} set, which it does not use.
          Choosing a connection here clears it.
        </p>
      )}
    </PanelField>
  );
}

export interface LambdaFunctionRowProps {
  label: string;
  required?: boolean;
  region: string | null;
  /** The connection the step calls with, or null when none is chosen. */
  credentialId: string | null;
  value: string;
  onChange: (name: string) => void;
}

export function LambdaFunctionRow({
  label,
  required,
  region,
  credentialId,
  value,
  onChange,
}: LambdaFunctionRowProps) {
  const pages = useInfiniteQuery({
    queryKey: ['cloud-functions', credentialId, 'aws_lambda', region],
    queryFn: ({ pageParam }) =>
      listCloudFunctions({
        credentialId: credentialId!,
        provider: 'aws_lambda',
        region,
        cursor: pageParam,
      }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    enabled: Boolean(credentialId),
    // The server already caches a page for 60 s against the provider's
    // control-plane rate limit; the panel need not ask again on every focus.
    staleTime: 60_000,
  });

  // A search box over a list that stops at its first page would say "Nothing
  // matches" about a function that exists, so the rest is fetched behind it.
  const loaded = pages.data?.pages.length ?? 0;
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = pages;
  useEffect(() => {
    if (hasNextPage && !isFetchingNextPage && loaded < MAX_PAGES) void fetchNextPage();
  }, [hasNextPage, isFetchingNextPage, loaded, fetchNextPage]);

  const options = (pages.data?.pages.flatMap((page) => page.options) ?? []).map((option) => ({
    value: option.value,
    label: option.label,
    hint: option.description || undefined,
  }));
  const refusal = pages.data?.pages.find((page) => page.error)?.error ?? null;

  let note: string;
  let warn = false;
  if (!credentialId) {
    note = 'Choose a connection above to list its functions, or type a name.';
  } else if (pages.isPending) {
    note = 'Looking up functions…';
  } else if (pages.isError) {
    note = 'Could not list functions. You can still type a name.';
    warn = true;
  } else if (refusal) {
    note = `${sentence(refusal)} You can still type a name.`;
    warn = true;
  } else if (options.length === 0) {
    note = 'This connection cannot see any functions here. Type a name instead.';
  } else {
    note = 'Pick one this connection can see, or type the name of one it can call.';
  }

  return (
    <PanelField label={label} required={required}>
      <Combobox
        value={value}
        onChange={onChange}
        options={options}
        aria-label={label}
        placeholder="Choose or type a function"
      />
      <p className={warn ? 'text-xs leading-snug text-warn-ink' : 'text-xs leading-snug text-ink-3'}>
        {note}
      </p>
    </PanelField>
  );
}

/** A provider's refusal as the first sentence of the hint: it arrives as a
 *  fragment ("this AWS role connection has no role ARN yet…"). */
function sentence(text: string): string {
  const trimmed = text.trim();
  const capital = trimmed.charAt(0).toUpperCase() + trimmed.slice(1);
  return /[.!?]$/.test(capital) ? capital : `${capital}.`;
}

/** What `useDescribeFunction` needs to know about the step, read fresh on
 *  every render so a late answer is checked against the step showing *now*. */
export interface DescribeTarget {
  instanceId: string | null;
  provider: string;
  credentialId: string | null;
  fn: string;
  region: string | null;
  values: Record<string, unknown>;
}

export type DescribeState =
  | { status: 'idle' }
  | { status: 'asking' }
  | { status: 'done'; filled: string[] }
  | { status: 'error'; message: string };

const SHAPE_PARAMS = ['input_schema', 'output_schema'] as const;

function isEmptyShape(value: unknown): boolean {
  return (
    value == null ||
    value === '' ||
    (typeof value === 'object' && Object.keys(value as object).length === 0)
  );
}

/**
 * Ask the step's function to describe itself. `ask(true)` is the button
 * and replaces both shapes; `ask(false)` is the run from the editor and fills
 * only a shape that is still empty, so a hand-typed one is never clobbered.
 *
 * The answer arrives after a network round trip, and the panel's `onChange`
 * writes to whichever step is selected *then*, so an answer for a step that is
 * no longer showing is dropped rather than written onto the wrong one.
 */
export function useDescribeFunction(
  target: DescribeTarget,
  onChange: (name: string, value: unknown) => void,
): { state: DescribeState; ask: (overwrite: boolean) => void; canAsk: boolean } {
  const [state, setState] = useState<DescribeState>({ status: 'idle' });
  const latest = useRef(target);
  latest.current = target;
  const asked = useRef<string | null>(null);

  useEffect(() => {
    setState({ status: 'idle' });
  }, [target.instanceId]);

  const canAsk =
    Boolean(target.credentialId) && (target.provider !== 'aws_lambda' || Boolean(target.fn));

  const ask = useCallback(
    (overwrite: boolean) => {
      const at = latest.current;
      if (!at.credentialId || !at.instanceId) return;
      if (!overwrite && !SHAPE_PARAMS.some((name) => isEmptyShape(at.values[name]))) return;
      asked.current = at.instanceId;
      if (overwrite) setState({ status: 'asking' });
      describeCloudFunction({
        credentialId: at.credentialId,
        provider: at.provider,
        function: at.fn,
        region: at.region,
      })
        .then((answer) => {
          const now = latest.current;
          if (now.instanceId !== asked.current) return;
          if (answer.error) {
            if (overwrite) setState({ status: 'error', message: answer.error });
            return;
          }
          const filled: string[] = [];
          for (const name of SHAPE_PARAMS) {
            const value = answer[name];
            if (value && (overwrite || isEmptyShape(now.values[name]))) {
              onChange(name, value);
              filled.push(name);
            }
          }
          setState({ status: 'done', filled });
        })
        .catch(() => {
          if (overwrite && latest.current.instanceId === asked.current) {
            setState({ status: 'error', message: 'Could not reach Tamtree to ask the function.' });
          }
        });
    },
    [onChange],
  );

  return { state, ask, canAsk };
}

/** The `input_data` row names a schema expects but Inputs doesn't send. */
export function missingInputs(schema: unknown, rows: unknown): string[] {
  if (!schema || typeof schema !== 'object') return [];
  const properties = (schema as { properties?: unknown }).properties;
  if (!properties || typeof properties !== 'object') return [];
  const required = (schema as { required?: unknown }).required;
  const expected = Array.isArray(required)
    ? required.filter((name): name is string => typeof name === 'string')
    : Object.keys(properties);
  const sent = new Set(
    (Array.isArray(rows) ? rows : [])
      .map((row) => (row && typeof row === 'object' ? (row as { key?: unknown }).key : null))
      .filter((key): key is string => typeof key === 'string'),
  );
  return expected.filter((name) => !sent.has(name));
}

export interface DescribeFunctionRowProps {
  state: DescribeState;
  canAsk: boolean;
  onAsk: () => void;
  /** Names the function expects that Inputs doesn't send. */
  missing: string[];
}

export function DescribeFunctionRow({ state, canAsk, onAsk, missing }: DescribeFunctionRowProps) {
  let note: string;
  let warn = false;
  if (state.status === 'asking') {
    note = 'Asking the function…';
  } else if (state.status === 'error') {
    note = `${sentence(state.message)} The shapes below are unchanged.`;
    warn = true;
  } else if (state.status === 'done') {
    note =
      state.filled.length > 0
        ? 'Filled in from the function’s answer.'
        : 'The function answered, but described nothing new.';
  } else if (!canAsk) {
    note = 'Choose a connection and a function to ask it what it takes and returns.';
  } else {
    note =
      'A function that supports describe answers with the inputs it takes and the items it returns.';
  }
  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex items-center gap-2">
        <Button
          type="button"
          size="sm"
          variant="secondary"
          disabled={!canAsk || state.status === 'asking'}
          onClick={onAsk}
        >
          Ask the function
        </Button>
      </div>
      <p className={warn ? 'text-xs leading-snug text-warn-ink' : 'text-xs leading-snug text-ink-3'}>
        {note}
      </p>
      {missing.length > 0 && (
        <p className="text-xs leading-snug text-warn-ink">
          The function expects {missing.map((name) => `“${name}”`).join(', ')}, which Inputs
          doesn’t send.
        </p>
      )}
    </div>
  );
}
