/**
 * The price book screen, at `/settings/pricing`.
 *
 * `listModelPricing` has existed in `lib/api/models.ts` for a long time with zero
 * callers: the API was built and the screen never was, so the `listed` rung of
 * `resolve_cost` — the one place an operator's own negotiated rate lives — was
 * reachable only through the rows migration 0005 happened to seed.
 *
 * Two halves, and the order matters. The **unpriced** panel comes first: it is
 * the only part that tells the operator something they did not already know.
 * A rollup can say "6 calls could not be priced"; this says *which
 * models*, so closing the gap is a click rather than an investigation. The
 * book itself comes second, because reading it is rarely the reason anyone
 * opens this page.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';

import {
  Button,
  EmptyState,
  Input,
  Label,
  Notice,
  RowActionButton,
  RowActions,
  Section,
  Table,
  TableFrame,
  TableSkeleton,
  Td,
  Th,
  Timestamp,
  Tr,
} from '../ui';
import { formatTokens } from '../../lib/ui/format';
import {
  createModelPricing,
  deleteModelPricing,
  listModelPricing,
  listUnpricedModels,
  updateModelPricing,
  type ModelPricing,
  type UnpricedModel,
} from '../../lib/api/models';
import { ApiError } from '../../lib/api/api';
import { CircleDollarSign, Trash2 } from 'lucide-react';

/** Show the server's own words when it explained itself — "acme/acme-large is
 *  already priced" is worth more than any fallback. A 500 never is. */
function errorMessage(cause: unknown, fallback: string): string {
  if (cause instanceof ApiError && cause.status !== 500) return cause.message;
  return fallback;
}

const PRICING_KEY = ['model-pricing'];
const UNPRICED_KEY = ['model-pricing', 'unpriced'];

/** What a rate looks like on the page. The server sends `Decimal` as a string;
 *  trailing zeros from `numeric(12,6)` are noise to a reader, so they go —
 *  but the string is never parsed and re-serialised on the way *back*. */
function formatRate(perThousand: string): string {
  const trimmed = perThousand.replace(/(\.\d*?[1-9])0+$/, '$1').replace(/\.0+$/, '');
  return `$${trimmed}`;
}

/** A rate is a price per 1K tokens, not a cost, so `formatUsd`'s rules (which
 *  round to cents and say "free" at zero) are wrong for it. Zero here is a
 *  deliberate "this model is free", which is worth spelling out. */
function rateLabel(perThousand: string): string {
  return Number(perThousand) === 0 ? 'Free' : `${formatRate(perThousand)} / 1K`;
}

export function PricingPanel() {
  /* One prefill, lifted here rather than duplicated: the whole point of the
     unpriced list is that "Add a price" for a row lands you in the form with
     the pair already filled in. */
  const [prefill, setPrefill] = useState<{ provider: string; model: string } | null>(null);

  return (
    <div className="flex flex-col gap-6">
      <UnpricedModelsPanel onAddPrice={setPrefill} />
      <AddPricePanel prefill={prefill} onPrefillUsed={() => setPrefill(null)} />
      <PriceBookPanel />
    </div>
  );
}

function UnpricedModelsPanel({
  onAddPrice,
}: {
  onAddPrice: (pair: { provider: string; model: string }) => void;
}) {
  const unpriced = useQuery({ queryKey: UNPRICED_KEY, queryFn: () => listUnpricedModels(30) });
  const items = unpriced.data?.items ?? [];

  return (
    <Section
      title="Models with no price"
      description="Calls from the last 30 days that spent tokens nothing could put a number on. Their cost is missing from every total until a rate exists."
    >
      <div className="p-5">
        {unpriced.isLoading && <TableSkeleton rows={2} columns={4} />}
        {unpriced.isError && (
          <p className="text-sm text-danger-ink">Couldn’t load the unpriced models.</p>
        )}
        {unpriced.data && items.length === 0 && (
          <EmptyState
            dense
            variant="results"
            icon={CircleDollarSign}
            title="Everything this workspace ran has a price."
            detail="Nothing in the last 30 days went unpriced, so the spend figures are complete."
          />
        )}
        {items.length > 0 && (
          <>
            <Notice tone="warn" title={`${items.length} model${items.length === 1 ? '' : 's'} cannot be priced`}>
              Spend on {items.length === 1 ? 'this model is' : 'these models are'} recorded but not
              counted — totals across Tamtree read low by whatever they cost. Adding a rate prices
              future calls; it does not go back and re-price the ones already recorded.
            </Notice>
            <TableFrame className="mt-4">
              <Table>
                <thead>
                  <Tr>
                    <Th>Model</Th>
                    <Th>Calls</Th>
                    <Th>Tokens</Th>
                    <Th>Last seen</Th>
                    <Th />
                  </Tr>
                </thead>
                <tbody>
                  {items.map((item: UnpricedModel) => (
                    <Tr key={`${item.provider}/${item.model}`}>
                      <Td>
                        <div className="font-medium text-ink">{item.model}</div>
                        <div className="text-sm text-ink-3">{item.provider}</div>
                      </Td>
                      <Td className="tabular-nums">{item.calls}</Td>
                      <Td className="tabular-nums text-ink-2">
                        {formatTokens(item.tokens_in)} in · {formatTokens(item.tokens_out)} out
                      </Td>
                      <Td className="text-ink-2"><Timestamp iso={item.last_seen_at} format="relative" /></Td>
                      <Td className="text-right">
                        <Button
                          variant="secondary"
                          size="sm"
                          onClick={() =>
                            onAddPrice({ provider: item.provider, model: item.model })
                          }
                        >
                          Add a price
                        </Button>
                      </Td>
                    </Tr>
                  ))}
                </tbody>
              </Table>
            </TableFrame>
          </>
        )}
      </div>
    </Section>
  );
}

function AddPricePanel({
  prefill,
  onPrefillUsed,
}: {
  prefill: { provider: string; model: string } | null;
  onPrefillUsed: () => void;
}) {
  const queryClient = useQueryClient();
  const [provider, setProvider] = useState('');
  const [model, setModel] = useState('');
  const [input, setInput] = useState('');
  const [output, setOutput] = useState('');

  /* Render-phase sync rather than an effect: the prefill arrives from a click
     in a sibling panel, and an effect would paint the empty form first. */
  const [lastPrefill, setLastPrefill] = useState<typeof prefill>(null);
  if (prefill && prefill !== lastPrefill) {
    setLastPrefill(prefill);
    setProvider(prefill.provider);
    setModel(prefill.model);
  }

  const add = useMutation({
    mutationFn: () =>
      createModelPricing({
        provider: provider.trim(),
        model: model.trim(),
        input_per_1k: input.trim(),
        output_per_1k: output.trim(),
      }),
    onSuccess: () => {
      setProvider('');
      setModel('');
      setInput('');
      setOutput('');
      onPrefillUsed();
      void queryClient.invalidateQueries({ queryKey: PRICING_KEY });
    },
  });

  const ready = provider.trim() && model.trim() && input.trim() && output.trim();

  return (
    <Section
      title="Add a rate"
      description="What a provider charges per 1,000 tokens. A rate here beats the public price map, and is the only thing that makes a figure exact rather than estimated."
    >
      <div className="p-5">
        <form
          className="flex flex-wrap items-end gap-3"
          onSubmit={(event) => {
            event.preventDefault();
            if (ready) add.mutate();
          }}
        >
          <div className="flex flex-col gap-1.5" style={{ minWidth: 140 }}>
            <Label htmlFor="pricing-provider">Provider</Label>
            <Input
              id="pricing-provider"
              placeholder="anthropic"
              value={provider}
              onChange={(event) => setProvider(event.target.value)}
            />
          </div>
          <div className="flex flex-1 flex-col gap-1.5" style={{ minWidth: 180 }}>
            <Label htmlFor="pricing-model">Model</Label>
            <Input
              id="pricing-model"
              placeholder="claude-sonnet-4.5"
              value={model}
              onChange={(event) => setModel(event.target.value)}
            />
          </div>
          <div className="flex flex-col gap-1.5" style={{ minWidth: 130 }}>
            <Label htmlFor="pricing-input">Input / 1K</Label>
            <Input
              id="pricing-input"
              inputMode="decimal"
              placeholder="0.003"
              value={input}
              onChange={(event) => setInput(event.target.value)}
            />
          </div>
          <div className="flex flex-col gap-1.5" style={{ minWidth: 130 }}>
            <Label htmlFor="pricing-output">Output / 1K</Label>
            <Input
              id="pricing-output"
              inputMode="decimal"
              placeholder="0.015"
              value={output}
              onChange={(event) => setOutput(event.target.value)}
            />
          </div>
          <Button type="submit" disabled={add.isPending || !ready}>
            Add rate
          </Button>
          {add.isError && (
            <p className="w-full text-sm text-danger-ink">
              {errorMessage(add.error, 'Could not add that rate.')}
            </p>
          )}
        </form>
      </div>
    </Section>
  );
}

function PriceBookPanel() {
  const book = useQuery({ queryKey: PRICING_KEY, queryFn: listModelPricing });
  const items = book.data?.items ?? [];

  return (
    <Section
      title="Price book"
      description="Every rate Tamtree prices with, shared across the whole deployment. Your own rates make a figure exact; public ones are refreshed automatically and keep it an estimate."
      count={items.length}
    >
      <div className="p-5">
        {book.isLoading && <TableSkeleton rows={4} columns={5} />}
        {book.isError && <p className="text-sm text-danger-ink">Couldn’t load the price book.</p>}
        {items.length > 0 && (
          <TableFrame>
            <Table>
              <thead>
                <Tr>
                  <Th>Model</Th>
                  <Th>Input</Th>
                  <Th>Output</Th>
                  <Th>Rate</Th>
                  <Th />
                </Tr>
              </thead>
              <tbody>
                {items.map((row) => (
                  <PriceRow key={row.id} row={row} />
                ))}
              </tbody>
            </Table>
          </TableFrame>
        )}
      </div>
    </Section>
  );
}

function PriceRow({ row }: { row: ModelPricing }) {
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [input, setInput] = useState(row.input_per_1k);
  const [output, setOutput] = useState(row.output_per_1k);
  const invalidate = () => void queryClient.invalidateQueries({ queryKey: PRICING_KEY });

  const save = useMutation({
    mutationFn: () =>
      updateModelPricing(row.id, { input_per_1k: input.trim(), output_per_1k: output.trim() }),
    onSuccess: () => {
      setEditing(false);
      invalidate();
    },
  });
  const remove = useMutation({
    mutationFn: () => deleteModelPricing(row.id),
    onSuccess: invalidate,
  });

  if (editing) {
    return (
      <Tr>
        <Td>
          <div className="font-medium text-ink">{row.model}</div>
          <div className="text-sm text-ink-3">{row.provider}</div>
        </Td>
        <Td>
          <Input
            aria-label={`Input rate for ${row.model}`}
            inputMode="decimal"
            value={input}
            onChange={(event) => setInput(event.target.value)}
          />
        </Td>
        <Td>
          <Input
            aria-label={`Output rate for ${row.model}`}
            inputMode="decimal"
            value={output}
            onChange={(event) => setOutput(event.target.value)}
          />
        </Td>
        <Td colSpan={2}>
          <div className="flex items-center gap-2">
            <Button size="sm" disabled={save.isPending} onClick={() => save.mutate()}>
              Save
            </Button>
            <Button
              size="sm"
              variant="ghost"
              onClick={() => {
                setInput(row.input_per_1k);
                setOutput(row.output_per_1k);
                setEditing(false);
              }}
            >
              Cancel
            </Button>
            {save.isError && (
              <span className="text-sm text-danger-ink">
                {errorMessage(save.error, 'Could not save that rate.')}
              </span>
            )}
          </div>
        </Td>
      </Tr>
    );
  }

  return (
    <Tr>
      <Td>
        <div className="font-medium text-ink">{row.model}</div>
        <div className="text-sm text-ink-3">{row.provider}</div>
      </Td>
      <Td className="tabular-nums">{rateLabel(row.input_per_1k)}</Td>
      <Td className="tabular-nums">{rateLabel(row.output_per_1k)}</Td>
      <Td className="text-ink-2">
        {row.source === 'catalog' ? (
          <span title="A public list price, refreshed automatically. Spend priced with it is reported as an estimate; edit it to make it yours.">
            Public rate
          </span>
        ) : (
          <span title="Your own rate. Automatic refreshes leave it alone, and spend priced with it is reported as exact.">
            Yours
          </span>
        )}
        <span className="ml-1 text-ink-3">· <Timestamp iso={row.updated_at} format="relative" /></span>
      </Td>
      <RowActions>
        <Button size="sm" variant="ghost" onClick={() => setEditing(true)}>
          Edit
        </Button>
        <RowActionButton
          danger
          label={`Remove the rate for ${row.model}`}
          icon={<Trash2 size={15} aria-hidden />}
          loading={remove.isPending}
          disabled={remove.isPending}
          onClick={() => remove.mutate()}
        />
      </RowActions>
    </Tr>
  );
}
