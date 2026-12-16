/**
 * One capability section on the agent page — tools, skills, or knowledge (Task
 * 1.3). Renders **only what is attached**, as rows, with the catalog behind an
 * "+ Add" button: the fix for the old layout (a flat checkbox list of every tool in the
 * workspace) and (what the agent has, buried in what it could have).
 *
 * Removal is local form state and takes effect on Save — the copy says so
 * rather than implying an immediate write.
 */

import { ChevronDown, Plug, Plus, Trash2, type LucideIcon } from 'lucide-react';
import { Fragment, useState } from 'react';

import { Button, IconChip, RowAddButton, RowList, Section } from '../ui';
import { AttachmentRow } from './AttachmentRow';
import { BUILT_IN_ITEM_GROUP, type AttachmentItem } from './attachment-items';
import { cn } from '../../lib/ui/utils';

interface AttachmentItemGroup {
  id: string;
  /** Undefined for the single "everything" bucket — no item carried a
   *  `groupId` (skills, knowledge, policies), so no header row renders and the
   *  section looks exactly as it did before grouping existed. */
  label?: string;
  items: AttachmentItem[];
}

/**
 * Partition attached rows the same way the tool picker's browse mode groups
 * its catalog — one cluster per MCP server, "Built-in" last, alphabetical
 * otherwise — so an attached list of a dozen-plus tools reads as "what's on
 * each server" instead of one flat, unscannable list (issue 8 follow-up).
 * Sections whose items carry no `groupId` (skills, knowledge, policies) fall
 * through to a single ungrouped bucket, unchanged from the pre-grouping render.
 */
function groupAttachmentItems(items: AttachmentItem[]): AttachmentItemGroup[] {
  if (!items.some((item) => item.groupId)) {
    return [{ id: '__ungrouped__', items }];
  }
  const order: string[] = [];
  const buckets = new Map<string, AttachmentItemGroup>();
  for (const item of items) {
    const key = item.groupId ?? '__ungrouped__';
    if (!buckets.has(key)) {
      buckets.set(key, { id: key, label: item.groupLabel ?? 'Other', items: [] });
      order.push(key);
    }
    buckets.get(key)!.items.push(item);
  }
  return order
    .map((key) => buckets.get(key)!)
    .sort((a, b) => {
      if (a.id === BUILT_IN_ITEM_GROUP) return 1;
      if (b.id === BUILT_IN_ITEM_GROUP) return -1;
      return (a.label ?? '').localeCompare(b.label ?? '');
    });
}

export interface AttachmentSectionProps {
  title: string;
  /** Plain-language subtitle for the card head, e.g. "what it's allowed to do". */
  hint?: string;
  anchorId?: string;
  /** Kept every caller on `compact` so nothing moved; flips
   *  the page surface to `page`, which swaps the small header "+ Add" ghost
   *  button for a `RowAddButton` footer row instead. */
  density?: 'page' | 'compact';
  items: AttachmentItem[];
  /** One sentence for the no-attachments state — say what that means, not "none". */
  empty: string;
  /** Label for the add control, e.g. "Add tool". */
  addLabel: string;
  onAdd: () => void;
  onRemove: (id: string) => void;
  /** Leading glyph per row; a function so a row can vary it by item. */
  icon?: (item: AttachmentItem) => React.ReactNode;
  /** The section heading's own leading icon (distinct from `icon`
   *  above, which is per-row) — passed straight through to `Section`. */
  headingIcon?: LucideIcon;
  /** Rendered under the rows — a link out, a caveat, a groundedness note. */
  footnote?: React.ReactNode;
  /** Catalog size for the page-density `RowAddButton`. Omit when it isn't
   *  known in hand — `RowAddButton` never guesses one. */
  available?: number;
  /**
   * Issue 8 follow-up: a group header's own "Add" shortcut — opens the same
   * picker `onAdd` does, pre-expanded to that group, so adding one more tool
   * from a server the agent is already using doesn't mean hunting for it in
   * the full catalog again. Omit for sections with no groups (skills,
   * knowledge, policies never render group headers, so this never shows).
   */
  onAddToGroup?: (groupId: string) => void;
  /**
   * An extra per-row control, e.g. the tools section's autonomy `Switch` —
   * passed straight through to `AttachmentRow`'s `control`. A function so it
   * can vary (or be omitted) per item, matching `icon` above. This file stays
   * generic: it never inspects what the control does, only where it
   * renders. Both `page` and `compact` density share the same `rows` build,
   * so this reaches both surfaces for free.
   */
  rowControl?: (item: AttachmentItem) => React.ReactNode;
}

/**
 * A group's own collapsible row (issue 8 follow-up) — the same height and
 * shape as the item rows it owns: a leading icon, a bold name, a plain-
 * language line under it, on the same `px-4 py-3` rhythm `Row` uses. A
 * chevron marks it as expandable; two icon-only actions (not text links, to
 * match the item row's own icon-only remove control) cover what the picker's
 * own group header doesn't need, because this is the *attached* list, not
 * the catalog: jump straight to adding more from this server, or clear the
 * whole server in one move. Collapsed state is local and resets on remount.
 */
function AttachmentGroupHeader({
  group,
  collapsed,
  onToggle,
  onAddToGroup,
  onRemoveAll,
  compact,
}: {
  group: AttachmentItemGroup;
  collapsed: boolean;
  onToggle: () => void;
  onAddToGroup?: () => void;
  onRemoveAll: () => void;
  compact?: boolean;
}) {
  const count = group.items.length;
  return (
    <div
      className={cn(
        'flex items-center gap-3 border-b border-line last:border-0',
        compact ? 'py-2.5' : 'px-4 py-3',
      )}
    >
      <button
        type="button"
        aria-expanded={!collapsed}
        onClick={onToggle}
        className="flex min-w-0 flex-1 items-center gap-3 text-left"
      >
        <ChevronDown
          aria-hidden
          className={cn(
            'h-4 w-4 shrink-0 text-ink-3 transition-transform',
            collapsed && '-rotate-90',
          )}
        />
        <IconChip icon={Plug} tone="brand" size={30} />
        <span className="min-w-0 flex-1">
          <span className="block truncate text-base font-medium text-ink">{group.label}</span>
          <span className="block truncate text-sm text-ink-3">
            {count} {count === 1 ? 'tool' : 'tools'} attached
          </span>
        </span>
      </button>
      <div className="flex shrink-0 items-center">
        {onAddToGroup && (
          <button
            type="button"
            onClick={onAddToGroup}
            aria-label={`Add another ${group.label} tool`}
            title="Add another tool from this server"
            className="shrink-0 rounded p-1.5 text-ink-3 hover:bg-neutral-soft hover:text-ink focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand"
          >
            <Plus className="h-4 w-4" />
          </button>
        )}
        <button
          type="button"
          onClick={onRemoveAll}
          aria-label={`Remove all ${group.label} tools`}
          title="Remove all tools from this server"
          className="shrink-0 rounded p-1.5 text-ink-3 hover:bg-danger-soft hover:text-danger-ink focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand"
        >
          <Trash2 className="h-4 w-4" />
        </button>
      </div>
    </div>
  );
}

export function AttachmentSection({
  title,
  hint,
  anchorId,
  density = 'compact',
  items,
  empty,
  addLabel,
  onAdd,
  onRemove,
  icon,
  headingIcon,
  footnote,
  available,
  onAddToGroup,
  rowControl,
}: AttachmentSectionProps) {
  // Expanded-group ids — a group **starts collapsed**: with a dozen-plus
  // tools across several servers, showing every row on first load is the
  // unscannable list this grouping exists to fix. Purely local UI state, not
  // persisted.
  const [expandedGroups, setExpandedGroups] = useState<Set<string>>(new Set());
  const toggleGroup = (groupId: string) =>
    setExpandedGroups((current) => {
      const next = new Set(current);
      if (next.has(groupId)) next.delete(groupId);
      else next.add(groupId);
      return next;
    });
  const removeGroup = (group: AttachmentItemGroup) =>
    group.items.forEach((item) => onRemove(item.id));

  const groups = items.length > 0 ? groupAttachmentItems(items) : [];
  const isPage = density === 'page';

  // One continuous list — group headers are rows in the same flow as the
  // items they own (a shared border rhythm, one bordered box), not separate
  // floating blocks with gaps between them.
  const rows = groups.map((group) => (
    <Fragment key={group.id}>
      {group.label && (
        <AttachmentGroupHeader
          group={group}
          collapsed={!expandedGroups.has(group.id)}
          onToggle={() => toggleGroup(group.id)}
          onAddToGroup={onAddToGroup ? () => onAddToGroup(group.id) : undefined}
          onRemoveAll={() => removeGroup(group)}
          compact={!isPage}
        />
      )}
      {(!group.label || expandedGroups.has(group.id)) &&
        group.items.map((item) => (
          <AttachmentRow
            key={item.id}
            item={item}
            icon={icon?.(item)}
            onRemove={onRemove}
            control={rowControl?.(item)}
            density={isPage ? 'page' : undefined}
          />
        ))}
    </Fragment>
  ));

  if (isPage) {
    return (
      <Section
        title={title}
        icon={headingIcon}
        description={hint}
        count={items.length > 0 ? `· ${items.length} selected` : undefined}
        anchorId={anchorId}
        density="page"
        footnote={footnote}
      >
        {items.length === 0 ? (
          <p className="px-4 py-3 text-sm text-ink-3">{empty}</p>
        ) : (
          <RowList>{rows}</RowList>
        )}
        <RowAddButton label={addLabel} onClick={onAdd} available={available} />
      </Section>
    );
  }

  return (
    <Section title={title} icon={headingIcon} description={hint} anchorId={anchorId} density="compact">
      <div className="-mt-1 mb-2 flex items-center justify-between gap-3">
        <span className="text-sm text-ink-3">
          {items.length === 0 ? 'Nothing attached' : `${items.length} attached`}
        </span>
        <Button variant="ghost" size="sm" onClick={onAdd} icon={<Plus className="h-3.5 w-3.5" />}>
          {addLabel}
        </Button>
      </div>
      {items.length === 0 ? (
        <p className="text-sm text-ink-3">{empty}</p>
      ) : (
        <div className="flex flex-col">{rows}</div>
      )}
      {footnote && <div className="mt-3 text-sm text-ink-3">{footnote}</div>}
    </Section>
  );
}
