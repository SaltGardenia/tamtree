/**
 * /targets — the domains and web addresses this workspace has proved it
 * controls. Steps that probe or scan a host act only on one a verified Target
 * covers, so this page is where that permission is granted.
 *
 * A Target has nothing to configure beyond how it was verified, so it has no
 * detail page: a row opens a side panel with what to put in place, the check,
 * and the two scan settings. Adding one lands in that panel, which is where
 * the next step (the DNS record or the file) is spelled out.
 *
 * Every member sees the list; adding, checking and removing is an admin's
 * (`write:targets`). No stat strip or toolbar: there is no measurement to
 * show, and a workspace has a handful of Targets, not a scroll of them.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Plus, RefreshCw, Trash2, X } from 'lucide-react';
import { useMemo, useState } from 'react';

import {
  Badge,
  Button,
  ConfirmDialog,
  CopyButton,
  EmptyState,
  Field,
  IdentityTile,
  Identifier,
  Input,
  LIST_PAGE_FRAME,
  Label,
  Notice,
  PageHeader,
  RadioGroup,
  RowActionButton,
  RowActions,
  SlidePanel,
  SortableTh,
  SwitchRow,
  Table,
  TableFrame,
  TableSkeleton,
  Td,
  TdDate,
  TdTitle,
  Th,
  Tr,
  useToast,
} from '../../components/ui';
import { byKey, timeValue, type SortState, type SortValue } from '../../lib/ui/compare';
import { formatDate } from '../../lib/ui/format';
import { type ListStateSchema, useListState } from '../../lib/ui/list-state';
import {
  createTarget,
  deleteTarget,
  listTargets,
  type Target,
  type TargetMethod,
  type TargetPacing,
  updateTarget,
  verifyTarget,
} from '../../lib/api/targets';
import { useCan } from '../../lib/session';
import {
  METHOD_LABEL,
  STATE_LABEL,
  STATE_TONE,
  canIncludeSubdomains,
  checkLabel,
  coverage,
  kindOf,
} from '../../lib/targets/targets';

type SortKey = 'name' | 'state' | 'checked';

const STATE_ORDER: Record<Target['state'], number> = { lapsed: 0, pending: 1, verified: 2 };

const LIST_SCHEMA: ListStateSchema<SortKey, never> = {
  sort: {
    keys: { name: 'asc', state: 'asc', checked: 'desc' },
    default: { key: 'name', direction: 'asc' },
  },
  filters: {},
};

const QUERY_KEY = ['targets'];

const METHOD_OPTIONS: { value: TargetMethod; name: string; description: string }[] = [
  { value: 'dns', name: 'DNS record', description: 'Add a TXT record. Can cover subdomains.' },
  { value: 'http', name: 'Web file', description: 'Serve a small file from the site.' },
];

const PACING_OPTIONS: { value: TargetPacing; name: string; description: string }[] = [
  { value: 'gentle', name: 'Gentle', description: 'Few requests, spread out.' },
  { value: 'standard', name: 'Standard', description: 'Faster, for sites that can take it.' },
];

function errorText(cause: unknown): string {
  return cause instanceof Error ? cause.message : 'Something went wrong.';
}

export function TargetsPage() {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const canWrite = useCan('write:targets');
  const targets = useQuery({ queryKey: QUERY_KEY, queryFn: listTargets });
  const { sort, toggleSort } = useListState('targets', LIST_SCHEMA);
  const [adding, setAdding] = useState(false);
  const [openId, setOpenId] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<Target | null>(null);

  const all = targets.data?.items ?? [];
  const open = all.find((target) => target.id === openId) ?? null;

  const rows = useMemo(() => {
    const accessor = (target: Target): SortValue => {
      switch (sort.key) {
        case 'name':
          return target.value;
        case 'state':
          return STATE_ORDER[target.state];
        case 'checked':
          return timeValue(target.last_checked_at);
      }
    };
    const byValueThenId = (a: Target, b: Target) =>
      a.value.localeCompare(b.value) || a.id.localeCompare(b.id);
    return [...all].sort(byKey(accessor, sort.direction, byValueThenId));
  }, [all, sort]);

  const invalidate = () => queryClient.invalidateQueries({ queryKey: QUERY_KEY });

  const check = useMutation({
    mutationFn: (id: string) => verifyTarget(id),
    onSuccess: (target) => {
      void invalidate();
      if (target.state === 'verified' && !target.last_error) {
        toast(`“${target.value}” is verified.`, 'success');
      } else {
        toast(target.last_error ?? 'The check did not pass.', 'error');
      }
    },
    onError: (cause) => toast(errorText(cause), 'error'),
  });

  const change = useMutation({
    mutationFn: ({ id, body }: { id: string; body: Parameters<typeof updateTarget>[1] }) =>
      updateTarget(id, body),
    onSuccess: () => void invalidate(),
    onError: (cause) => toast(errorText(cause), 'error'),
  });

  const remove = useMutation({
    mutationFn: (id: string) => deleteTarget(id),
    onSuccess: () => {
      void invalidate();
      setDeleting(null);
      setOpenId(null);
      toast('Target removed.', 'success');
    },
    onError: () => toast('Could not remove this target.', 'error'),
  });

  const startAdding = () => setAdding((value) => !value);

  return (
    <div className={LIST_PAGE_FRAME}>
      <PageHeader
        sticky
        title="Targets"
        lede="The domains and web addresses this workspace has proved it owns, so scanning steps may check them."
        docs="user-guide/workspace/verified-targets"
        actions={
          canWrite ? (
            <Button
              icon={
                adding ? <X className="h-4 w-4" aria-hidden /> : <Plus className="h-4 w-4" aria-hidden />
              }
              onClick={startAdding}
            >
              {adding ? 'Cancel' : 'Add target'}
            </Button>
          ) : undefined
        }
      />

      {adding && (
        <AddTargetForm
          onAdded={(target) => {
            void invalidate();
            setAdding(false);
            setOpenId(target.id);
          }}
        />
      )}

      {targets.isLoading && <TableSkeleton className="mt-6" columns={5} />}
      {targets.isError && (
        <p className="mt-6 text-sm text-danger-ink">
          Couldn’t load your targets — refresh to try again.
        </p>
      )}

      {targets.data && all.length === 0 && !adding && (
        <EmptyState
          className="mt-6"
          title="No targets yet."
          detail="Add a domain or address you own and prove it, before any step may scan it."
          action={
            canWrite ? (
              <Button className="mt-4" variant="secondary" onClick={() => setAdding(true)}>
                Add your first target
              </Button>
            ) : undefined
          }
        />
      )}

      {all.length > 0 && (
        <TargetsTable
          rows={rows}
          sort={sort}
          onSort={toggleSort}
          canWrite={canWrite}
          checking={check.isPending}
          onOpen={setOpenId}
          onCheck={(id) => check.mutate(id)}
          onRemove={setDeleting}
        />
      )}

      <SlidePanel
        isOpen={open !== null}
        onClose={() => setOpenId(null)}
        title={open?.value ?? ''}
        subtitle={open ? coverage(open) : undefined}
        footer={
          open && canWrite ? (
            <div className="flex w-full items-center justify-between gap-3">
              <Button variant="ghost" onClick={() => setDeleting(open)}>
                Remove target
              </Button>
              <Button
                icon={<RefreshCw className="h-4 w-4" aria-hidden />}
                disabled={check.isPending}
                onClick={() => check.mutate(open.id)}
              >
                {checkLabel(open.state)}
              </Button>
            </div>
          ) : undefined
        }
      >
        {open && (
          <TargetDetails
            target={open}
            canWrite={canWrite}
            onChange={(body) => change.mutate({ id: open.id, body })}
            changing={change.isPending}
          />
        )}
      </SlidePanel>

      <ConfirmDialog
        isOpen={deleting !== null}
        onClose={() => setDeleting(null)}
        onConfirm={() => deleting && remove.mutate(deleting.id)}
        title={deleting ? `Remove “${deleting.value}”?` : 'Remove this target?'}
        description="Steps stop scanning it straight away. Adding it again needs a new verification."
        confirmLabel="Remove target"
        danger
        isConfirming={remove.isPending}
      />
    </div>
  );
}

function TargetDetails({
  target,
  canWrite,
  onChange,
  changing,
}: {
  target: Target;
  canWrite: boolean;
  onChange: (body: { intrusive?: boolean; pacing?: TargetPacing }) => void;
  changing: boolean;
}) {
  const { location, content } = target.instructions;
  return (
    <div className="grid gap-6">
      <div className="flex items-center gap-2">
        <Badge tone={STATE_TONE[target.state]}>{STATE_LABEL[target.state]}</Badge>
        {target.verified_at && target.state === 'verified' && (
          <span className="text-sm text-ink-3">
            since {formatDate(target.verified_at)}
          </span>
        )}
      </div>

      {target.state === 'lapsed' && (
        <Notice tone="error" title="Steps refuse this target until it is verified again.">
          {target.last_error ?? 'The last two checks did not find the token.'} Put it back, then
          verify.
        </Notice>
      )}
      {target.state !== 'lapsed' && target.last_error && (
        <Notice tone="warn" title="The last check did not pass.">
          {target.last_error}
        </Notice>
      )}

      <section className="grid gap-3">
        <Label>{target.method === 'dns' ? 'Add this TXT record' : 'Serve this file'}</Label>
        <p className="text-sm text-ink-2">
          {target.method === 'dns'
            ? 'In your DNS provider, add a TXT record on this name. Keep it in place: Tamtree checks it again every day.'
            : 'Put a plain-text file at this address, with just the token in it. Keep it in place: Tamtree checks it again every day.'}
        </p>
        <InstructionRow
          label={target.method === 'dns' ? 'Name' : 'Address'}
          value={location}
        />
        <InstructionRow label={target.method === 'dns' ? 'Value' : 'Content'} value={content} />
      </section>

      <section className="grid gap-4">
        <Label>Scanning</Label>
        <SwitchRow
          id="target-intrusive"
          label="Allow intrusive scans"
          description="Scans that send attack-like requests or a lot of traffic. Off unless you know the site's owner expects them. Every change is recorded in the audit log."
          checked={target.intrusive}
          disabled={!canWrite || changing}
          onCheckedChange={(intrusive) => onChange({ intrusive })}
        />
        <RadioGroup
          legend="Pace"
          value={target.pacing}
          onChange={(pacing) => canWrite && onChange({ pacing })}
          options={PACING_OPTIONS.map((option) => ({ ...option, disabled: !canWrite || changing }))}
          columns={2}
        />
      </section>
    </div>
  );
}

function InstructionRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-center gap-3 rounded-sm border border-line bg-surface-2 px-3 py-2">
      <span className="w-16 shrink-0 text-sm text-ink-3">{label}</span>
      <Identifier className="min-w-0 flex-1 break-all">{value}</Identifier>
      <CopyButton label={`Copy ${label.toLowerCase()}`} value={value} iconOnly />
    </div>
  );
}

function AddTargetForm({ onAdded }: { onAdded: (target: Target) => void }) {
  const { toast } = useToast();
  const [address, setAddress] = useState('');
  const [method, setMethod] = useState<TargetMethod>('dns');
  const [subdomains, setSubdomains] = useState(false);
  const kind = kindOf(address);
  const subdomainsAllowed = canIncludeSubdomains(kind, method);

  const create = useMutation({
    mutationFn: () =>
      createTarget({
        kind,
        value: address.trim(),
        method,
        include_subdomains: subdomainsAllowed && subdomains,
      }),
    onSuccess: (target) => {
      onAdded(target);
      toast(`Added “${target.value}”. Put the token in place, then verify.`, 'success');
    },
    onError: (cause) => toast(errorText(cause), 'error'),
  });

  return (
    <form
      className="mt-6 rounded border border-line bg-surface p-5"
      onSubmit={(event) => {
        event.preventDefault();
        if (address.trim()) create.mutate();
      }}
    >
      <div className="grid gap-4">
        <Field
          htmlFor="target-address"
          label="Domain or address"
          hint="A domain such as example.com, or a full address such as https://example.com/app."
        >
          {(field) => (
            <Input
              {...field}
              value={address}
              autoComplete="off"
              spellCheck={false}
              onChange={(event) => setAddress(event.target.value)}
            />
          )}
        </Field>
        <RadioGroup
          legend="Prove it with"
          value={method}
          onChange={setMethod}
          options={METHOD_OPTIONS}
          columns={2}
        />
        {subdomainsAllowed && (
          <SwitchRow
            id="target-subdomains"
            label="Include subdomains"
            description="Also cover every name under this domain, such as shop.example.com."
            checked={subdomains}
            onCheckedChange={setSubdomains}
          />
        )}
      </div>
      {create.isError && (
        <p className="mt-3 text-sm text-danger-ink">{errorText(create.error)}</p>
      )}
      <div className="mt-4 flex justify-end">
        <Button type="submit" disabled={!address.trim() || create.isPending}>
          Add target
        </Button>
      </div>
    </form>
  );
}

function TargetsTable({
  rows,
  sort,
  onSort,
  canWrite,
  checking,
  onOpen,
  onCheck,
  onRemove,
}: {
  rows: Target[];
  sort: SortState<SortKey>;
  onSort: (key: SortKey) => void;
  canWrite: boolean;
  checking: boolean;
  onOpen: (id: string) => void;
  onCheck: (id: string) => void;
  onRemove: (target: Target) => void;
}) {
  return (
    <TableFrame className="mt-6" label="Targets">
      <Table>
        <thead>
          <Tr>
            <SortableTh label="Target" sortKey="name" sort={sort} onSort={onSort} />
            <SortableTh fit label="Status" sortKey="state" sort={sort} onSort={onSort} />
            <Th fit>Proved by</Th>
            <SortableTh fit label="Last checked" sortKey="checked" sort={sort} onSort={onSort} />
            <Th fit aria-label="Actions" />
          </Tr>
        </thead>
        <tbody>
          {rows.map((target) => (
            <Tr key={target.id} interactive onClick={() => onOpen(target.id)}>
              <TdTitle tone={target.state === 'lapsed' ? 'danger' : undefined}>
                <span className="flex items-center gap-2.5">
                  <IdentityTile id={target.id} label={target.value} size="sm" />
                  <span className="truncate" title={coverage(target)}>
                    {target.value}
                  </span>
                </span>
              </TdTitle>
              <Td fit>
                <Badge tone={STATE_TONE[target.state]}>{STATE_LABEL[target.state]}</Badge>
              </Td>
              <Td fit className="text-ink-2">{METHOD_LABEL[target.method]}</Td>
              <TdDate iso={target.last_checked_at ?? undefined} />
              <RowActions>
                {canWrite && (
                  <RowActionButton
                    label={`${checkLabel(target.state)} ${target.value}`}
                    icon={<RefreshCw size={15} aria-hidden />}
                    disabled={checking}
                    onClick={() => onCheck(target.id)}
                  />
                )}
                {canWrite && (
                  <RowActionButton
                    danger
                    label={`Remove ${target.value}`}
                    icon={<Trash2 size={15} aria-hidden />}
                    onClick={() => onRemove(target)}
                  />
                )}
              </RowActions>
            </Tr>
          ))}
        </tbody>
      </Table>
    </TableFrame>
  );
}
