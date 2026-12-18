/**
 * The widget rail — what you learn, beside what you change.
 *
 * `WidgetRailEmpty` is the same three widgets in the same order for
 * `/widgets/new`, and it lives here rather than in that page so a widget added
 * to one is a visibly missing widget in the other (skill zone 6b).
 *
 * **The preview is real on both**, which is the honest reading of rather
 * than an exception to it: it is not a measurement of a record that does not
 * exist, it is a rendering of the form in front of you. What is genuinely
 * unknowable before Create — the embed snippet, keyed by an id the server has
 * not issued, and when the thing was last changed — is an empty state on the
 * new page and a fact on the detail page.
 */

import { Clock, Code2, Eye } from 'lucide-react';
import { useState } from 'react';

import {
  Button,
  LogBlock,
  RailEmpty,
  RailStat,
  RailWidget,
  Timestamp,
} from '../../components/ui';
import { cn } from '../../lib/ui/utils';
import {
  DEFAULT_ACCENT,
  embedSnippet,
  parseOrigins,
  widgetHostOrigin,
  type EmbedVariant,
  type Widget,
} from '../../lib/api/widgets';
import { type WidgetFormState } from './WidgetConfigSections';

export function WidgetRail({ form, widget }: { form: WidgetFormState; widget: Widget }) {
  return (
    <>
      <WidgetPreview form={form} />
      <EmbedWidget widget={widget} form={form} />
      <RailWidget icon={Clock} label="History">
        <RailStat label="Created" value={<Timestamp iso={widget.created_at} format="relative" />} />
        <RailStat label="Last changed" value={<Timestamp iso={widget.updated_at} format="relative" />} />
      </RailWidget>
    </>
  );
}

export function WidgetRailEmpty({ form }: { form: WidgetFormState }) {
  return (
    <>
      <WidgetPreview form={form} />
      <RailWidget icon={Code2} label="Embed snippet">
        <RailEmpty>Create the widget to get its snippet</RailEmpty>
      </RailWidget>
      <RailWidget icon={Clock} label="History">
        <RailEmpty>Nothing saved yet</RailEmpty>
      </RailWidget>
    </>
  );
}

/**
 * A lightweight mock of the launcher panel — not the real bundle, just enough
 * to show the accent, title, greeting and placeholder this form controls.
 *
 * It is deliberately not the shipped `@tamtree/widget`: mounting the real one
 * would need a widget id, a session and a crew to answer, none of which exist
 * on `/widgets/new`, and a preview that only works after Create is not a
 * preview. Everything it draws is a field on this page, so it cannot claim
 * anything the form does not already say.
 */
function WidgetPreview({ form }: { form: WidgetFormState }) {
  const accent = form.config.accent?.trim() || DEFAULT_ACCENT;
  const title = form.config.title?.trim() || form.name.trim() || 'Chat';
  const greeting = form.config.greeting?.trim() || 'Hi! How can I help?';
  return (
    <RailWidget
      icon={Eye}
      label="Preview"
      right={form.is_active ? undefined : 'Paused'}
    >
      <div
        className={cn(
          'overflow-hidden rounded-md border border-line',
          !form.is_active && 'opacity-60',
        )}
      >
        {/* `text-white`, not `text-ink-inv`: this text sits on the *customer's*
            accent, which does not follow our theme, and `--ink-inv` flips to
            near-black in dark mode — which would make the header unreadable on
            a colour that did not change. Same reasoning as the brand mark's
            hardcoded white. */}
        <div className="px-4 py-3 text-sm font-semibold text-white" style={{ background: accent }}>
          {title}
        </div>
        <div className="bg-surface-2 px-4 py-5">
          <div className="max-w-[80%] rounded-md bg-surface px-3 py-2 text-sm text-ink">
            {greeting}
          </div>
        </div>
        <div className="flex items-center gap-2 border-t border-line px-3 py-2">
          <div className="flex-1 rounded-full bg-surface-2 px-3 py-1.5 text-sm text-ink-3">
            {form.config.placeholder?.trim() || 'Type a message…'}
          </div>
          <div
            className="flex size-7 items-center justify-center rounded-full text-sm text-white"
            style={{ background: accent }}
            aria-hidden
          >
            →
          </div>
        </div>
      </div>
    </RailWidget>
  );
}

const VARIANTS: { value: EmbedVariant; label: string }[] = [
  { value: 'script', label: 'Script' },
  { value: 'react', label: 'React' },
  { value: 'iframe', label: 'iframe' },
];

function EmbedWidget({ widget, form }: { widget: Widget; form: WidgetFormState }) {
  const [variant, setVariant] = useState<EmbedVariant>('script');
  const [copied, setCopied] = useState(false);
  const origin = widgetHostOrigin();
  const snippet = embedSnippet(variant, widget.id, origin);

  const copy = () => {
    void navigator.clipboard?.writeText(snippet).then(
      () => {
        setCopied(true);
        setTimeout(() => setCopied(false), 1500);
      },
      () => setCopied(false),
    );
  };

  /* Read off the *form* rather than the saved record, so the warning appears
     while you are deleting the origin that makes the iframe work — not one save
     later, on a widget that has already stopped connecting. */
  const origins = parseOrigins(form.allowed_origins);
  const iframeNeedsHost =
    variant === 'iframe' && origins.length > 0 && !origins.includes('*') && !origins.includes(origin);

  return (
    <RailWidget
      icon={Code2}
      label="Embed snippet"
      right={
        <Button variant="ghost" size="sm" onClick={copy}>
          {copied ? 'Copied' : 'Copy'}
        </Button>
      }
    >
      <div className="inline-flex rounded-btn border border-line-2 p-0.5">
        {VARIANTS.map((option) => (
          <button
            key={option.value}
            type="button"
            onClick={() => setVariant(option.value)}
            aria-pressed={variant === option.value}
            className={cn(
              'rounded-sm px-2.5 py-1 text-sm font-medium',
              variant === option.value ? 'bg-brand-soft text-brand-ink' : 'text-ink-3',
            )}
          >
            {option.label}
          </button>
        ))}
      </div>
      <LogBlock className="mt-3">
        <code>{snippet}</code>
      </LogBlock>
      {iframeNeedsHost && (
        <p className="mt-2 text-sm text-ink-3">
          The iframe is served from <code>{origin}</code> — add that origin, or <code>*</code>, to
          Allowed origins so it can connect.
        </p>
      )}
      {!form.is_active && (
        <p className="mt-2 text-sm text-danger-ink">
          This widget is paused — visitors can&apos;t connect until it answers again.
        </p>
      )}
    </RailWidget>
  );
}
