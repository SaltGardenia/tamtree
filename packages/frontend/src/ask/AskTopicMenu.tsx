/**
 * The topic switcher in Ask's header: the current topic's title, opening a
 * menu with search and the topics grouped by when they were last active.
 * Search is over the loaded list; server-side search and paging come with the
 * topics drawer (see the Ask plan, UX2.1).
 */

import { Check, ChevronDown, MessageSquare, Search } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';

import type { AssistantSession } from '../lib/assistant';
import { daysAgo, formatDayMonth, formatTime } from '../lib/format';
import { cn } from '../lib/utils';

export interface AskTopicMenuProps {
  topics: AssistantSession[];
  current: AssistantSession | null;
  disabled?: boolean;
  onPick: (topic: AssistantSession) => void;
}

type Group = { label: string; items: AssistantSession[] };

/** Today / Yesterday / Previous 7 days / Older, by last activity, in the
 *  account's timezone. */
export function groupTopics(topics: AssistantSession[], now: Date = new Date()): Group[] {
  const groups: Group[] = [
    { label: 'Today', items: [] },
    { label: 'Yesterday', items: [] },
    { label: 'Previous 7 days', items: [] },
    { label: 'Older', items: [] },
  ];
  for (const topic of topics) {
    const days = daysAgo(topic.last_active_at, now);
    const index = days <= 0 ? 0 : days === 1 ? 1 : days <= 7 ? 2 : 3;
    groups[index].items.push(topic);
  }
  return groups.filter((group) => group.items.length > 0);
}

function timeLabel(iso: string): string {
  return daysAgo(iso) <= 0 ? formatTime(iso) : formatDayMonth(iso);
}

export function AskTopicMenu({ topics, current, disabled, onPick }: AskTopicMenuProps) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const rootRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!open) return;
    searchRef.current?.focus();
    const onDown = (event: MouseEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [open]);

  const groups = useMemo(() => {
    const q = query.trim().toLowerCase();
    return groupTopics(q ? topics.filter((topic) => topic.title.toLowerCase().includes(q)) : topics);
  }, [topics, query]);

  const title = current?.title || 'New chat';

  return (
    <div ref={rootRef} className="relative min-w-0 flex-1">
      <button
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={`Topic: ${title}`}
        disabled={disabled}
        onClick={() => setOpen((was) => !was)}
        className="flex max-w-full items-center gap-1.5 rounded-lg px-2 py-1.5 text-left text-[15px] font-semibold text-ink transition hover:bg-hover disabled:opacity-60"
      >
        <span className="truncate">{title}</span>
        <ChevronDown className={cn('size-4 shrink-0 text-ink-3 transition-transform', open && 'rotate-180')} aria-hidden />
      </button>

      {open && (
        <div
          role="menu"
          aria-label="Topics"
          onKeyDown={(event) => {
            if (event.key === 'Escape') {
              event.stopPropagation();
              setOpen(false);
            }
          }}
          className="absolute top-full left-0 z-10 mt-1 flex max-h-[min(420px,70vh)] w-[min(360px,calc(100vw-2rem))] flex-col overflow-hidden rounded-xl border border-line bg-surface shadow-pop animate-[fadeInDown_120ms_ease_forwards]"
        >
          <div className="flex items-center gap-2 border-b border-line px-3 py-2">
            <Search className="size-4 shrink-0 text-ink-3" aria-hidden />
            <input
              ref={searchRef}
              type="search"
              aria-label="Search topics"
              placeholder="Search topics"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              className="min-w-0 flex-1 bg-transparent text-sm text-ink placeholder:text-ink-3 focus:outline-none"
            />
          </div>
          <div className="overflow-y-auto p-1">
            {groups.length === 0 && (
              <p className="px-3 py-6 text-center text-sm text-ink-3">
                {query ? 'No topics match.' : 'No topics yet.'}
              </p>
            )}
            {groups.map((group) => (
              <div key={group.label} className="py-1">
                <p className="px-2.5 pt-1 pb-1 text-xs font-medium text-ink-3">{group.label}</p>
                {group.items.map((topic) => {
                  const selected = topic.id === current?.id;
                  return (
                    <button
                      key={topic.id}
                      type="button"
                      role="menuitem"
                      onClick={() => {
                        setOpen(false);
                        setQuery('');
                        if (!selected) onPick(topic);
                      }}
                      className={cn(
                        'flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-sm hover:bg-hover',
                        selected && 'bg-hover',
                      )}
                    >
                      <MessageSquare className="size-4 shrink-0 text-ink-3" aria-hidden />
                      <span className={cn('min-w-0 flex-1 truncate', topic.status === 'closed' ? 'text-ink-3' : 'text-ink')}>
                        {topic.title}
                      </span>
                      {selected ? (
                        <Check className="size-4 shrink-0 text-brand" aria-hidden />
                      ) : (
                        <span className="shrink-0 text-xs text-ink-3">{timeLabel(topic.last_active_at)}</span>
                      )}
                    </button>
                  );
                })}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
