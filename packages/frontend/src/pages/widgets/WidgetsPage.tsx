/**
 * /widgets — the widget collection. A widget is an embeddable chat
 * entry point onto a crew flow.
 *
 * **This page lists, and nothing else.** It used to be the builder too: the
 * primary swapped the table out for the whole form — modes, accent, greeting,
 * origins, rate limit — at the same URL, so a widget being configured had no
 * link, Back left the section entirely, and a reload discarded the lot. Adding
 * and editing now live at `/widgets/new` and `/widgets/:id`, the shape every
 * other record in here already has.
 */

import { useQuery } from '@tanstack/react-query';
import { MessageCircle, SquarePen } from 'lucide-react';
import { useMemo } from 'react';
import { useNavigate } from 'react-router';

import {
  Badge,
  Button,
  EmptyState,
  LIST_PAGE_FRAME,
  PageHeader,
  RowActionButton,
  RowActions,
  SortableTh,
  Table,
  TableFrame,
  TableSkeleton,
  Td,
  TdTitle,
  Th,
  Tr,
  TdDate,
} from '../../components/ui';
import { listFlows } from '../../lib/api/flows';
import { byKey, byNameThenId, timeValue, type SortValue } from '../../lib/ui/compare';
import { type ListStateSchema, useListState } from '../../lib/ui/list-state';
import { listWidgets, type Widget } from '../../lib/api/widgets';

type SortKey = 'name' | 'mode' | 'updated';

/** Sort only: the page has no search or filters. In the URL like every list. */
const LIST_SCHEMA: ListStateSchema<SortKey, never> = {
  sort: {
    keys: { name: 'asc', mode: 'asc', updated: 'desc' },
    default: { key: 'name', direction: 'asc' },
  },
  filters: {},
};

export function WidgetsPage() {
  const navigate = useNavigate();
  const widgets = useQuery({ queryKey: ['widgets'], queryFn: listWidgets });
  const flows = useQuery({ queryKey: ['flows'], queryFn: () => listFlows() });
  const crewFlows = useMemo(
    () => (flows.data?.items ?? []).filter((flow) => flow.flow_type === 'crew'),
    [flows.data?.items],
  );
  /* A widget with no crew to run on cannot be created, so the primary says so
     up front rather than sending you to a form that can only refuse you. */
  const noCrewFlows = !flows.isLoading && !flows.isError && crewFlows.length === 0;

  return (
    <div className={LIST_PAGE_FRAME}>
      <PageHeader
        sticky
        title="Widgets"
        lede="Embed a crew as a chat widget on your website."
        docs="user-guide/workspace/widget"
        actions={
          <Button onClick={() => navigate('/widgets/new')} disabled={noCrewFlows}>
            New widget
          </Button>
        }
      />

      {widgets.isError ? (
        <p className="mt-6 text-sm text-danger-ink">
          Couldn&apos;t load your widgets — refresh to try again.
        </p>
      ) : widgets.isLoading ? (
        <TableSkeleton className="mt-6" rows={3} columns={5} />
      ) : noCrewFlows ? (
        <EmptyState
          className="mt-6"
          icon={MessageCircle}
          title="You need a crew workflow first"
          detail="A chat widget runs on a crew. Build a crew workflow, then come back to embed it."
          action={
            <Button variant="secondary" onClick={() => navigate('/flows')}>
              Go to workflows
            </Button>
          }
        />
      ) : (widgets.data ?? []).length === 0 ? (
        <EmptyState
          className="mt-6"
          icon={MessageCircle}
          title="No widgets yet"
          detail="Create one to embed a crew as a chat widget on your site."
          action={
            <Button variant="secondary" onClick={() => navigate('/widgets/new')}>
              Create your first widget
            </Button>
          }
        />
      ) : (
        <WidgetTable widgets={widgets.data ?? []} />
      )}
    </div>
  );
}

function originsLabel(widget: Widget): string {
  if (widget.allowed_origins.includes('*')) return 'Any site';
  if (widget.allowed_origins.length === 0) return 'None';
  return `${widget.allowed_origins.length} site${widget.allowed_origins.length === 1 ? '' : 's'}`;
}

function WidgetTable({ widgets }: { widgets: Widget[] }) {
  const navigate = useNavigate();
  const { sort, toggleSort } = useListState('widgets', LIST_SCHEMA);
  const rows = useMemo(() => {
    const accessor = (widget: Widget): SortValue => {
      switch (sort.key) {
        case 'name':
          return widget.name;
        case 'mode':
          return widget.config.mode ?? 'bubble';
        case 'updated':
          return timeValue(widget.updated_at);
      }
    };
    return [...widgets].sort(byKey(accessor, sort.direction, byNameThenId));
  }, [widgets, sort]);
  return (
    <TableFrame className="mt-8">
      <Table>
        <thead>
          <Tr>
            <SortableTh label="Name" sortKey="name" sort={sort} onSort={toggleSort} />
            <SortableTh fit label="Mode" sortKey="mode" sort={sort} onSort={toggleSort} />
            <Th>Embedded on</Th>
            <Th fit>Status</Th>
            <SortableTh fit label="Updated" sortKey="updated" sort={sort} onSort={toggleSort} />
            <Th fit aria-label="Actions" />
          </Tr>
        </thead>
        <tbody>
          {rows.map((widget) => (
            <Tr key={widget.id} interactive onClick={() => navigate(`/widgets/${widget.id}`)}>
              <TdTitle>{widget.name}</TdTitle>
              <Td fit className="text-ink-2">{widget.config.mode ?? 'bubble'}</Td>
              <Td className="text-ink-2">{originsLabel(widget)}</Td>
              <Td fit>
                <Badge tone={widget.is_active ? 'good' : 'neutral'}>
                  {widget.is_active ? 'Active' : 'Paused'}
                </Badge>
              </Td>
              <TdDate iso={widget.updated_at} />
              <RowActions>
                <RowActionButton
                  label={`Edit & embed ${widget.name}`}
                  icon={<SquarePen size={15} aria-hidden />}
                  onClick={() => navigate(`/widgets/${widget.id}`)}
                />
              </RowActions>
            </Tr>
          ))}
        </tbody>
      </Table>
    </TableFrame>
  );
}
