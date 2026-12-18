/**
 * The widget form, shared by `/widgets/new` and `/widgets/:id`.
 *
 * It is one component rather than two because the two pages differ in exactly
 * one field: the crew a widget runs on is chosen at creation and immutable
 * afterwards (`WidgetUpdate` has no `flow_id`), so `/widgets/new` renders a
 * picker and the detail page renders the answer, read-only, with the sentence
 * saying why. Everything else — name, appearance, origins, rate limit — is the
 * same field on both. A second "create" form would have started identical and
 * drifted by the first thing either side added, which is what the shared
 * `AgentConfigSections` was extracted to stop.
 *
 * The form state is flat and stringy on purpose: `rate_limit_rpm` and
 * `allowed_origins` are a number and a list on the wire but a partially-typed
 * string in a field, and parsing on every keystroke is what makes a number
 * input you cannot clear.
 */

import { Palette, ShieldCheck, SlidersHorizontal, SquarePen } from 'lucide-react';

import {
  ColorInput,
  Disclosure,
  Field,
  Input,
  RadioGroup,
  Section,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  SwitchRow,
  Textarea,
} from '../../components/ui';
import {
  DEFAULT_ACCENT,
  WIDGET_MODES,
  WIDGET_TRANSPARENCY_TIERS,
  parseOrigins,
  type Widget,
  type WidgetDisplayConfig,
  type WidgetUpdate,
} from '../../lib/api/widgets';

/** Scroll targets, so a rail widget can send you to the field it reports on. */
export const WIDGET_ANCHORS = {
  identity: 'widget-identity',
  appearance: 'widget-appearance',
  access: 'widget-access',
} as const;

export interface WidgetFormState {
  name: string;
  flow_id: string;
  is_active: boolean;
  rate_limit_rpm: string;
  allowed_origins: string;
  config: WidgetDisplayConfig;
}

export function toWidgetForm(widget: Widget | null): WidgetFormState {
  return {
    name: widget?.name ?? '',
    flow_id: widget?.flow_id ?? '',
    is_active: widget?.is_active ?? true,
    rate_limit_rpm: widget?.rate_limit_rpm != null ? String(widget.rate_limit_rpm) : '',
    allowed_origins: (widget?.allowed_origins ?? []).join('\n'),
    config: { mode: 'bubble', ...(widget?.config ?? {}) },
  };
}

/** The fields both verbs send. Create adds `flow_id` on top of it. */
export function widgetFormToBody(form: WidgetFormState): Required<WidgetUpdate> {
  return {
    name: form.name.trim(),
    allowed_origins: parseOrigins(form.allowed_origins),
    config: form.config,
    rate_limit_rpm: form.rate_limit_rpm.trim() === '' ? null : Number(form.rate_limit_rpm),
    is_active: form.is_active,
  };
}

/** The one field that can be wrong before the server sees it. A rate limit is
 *  validated rather than clamped: silently rewriting a number someone typed is
 *  how you ship a widget throttled to a value nobody chose. */
export function widgetFormErrors(form: WidgetFormState): {
  name: string | null;
  rate: string | null;
} {
  const rate = form.rate_limit_rpm.trim();
  return {
    name: form.name.trim() === '' ? 'A widget needs a name.' : null,
    rate:
      rate !== '' && !(Number(rate) >= 1 && Number.isInteger(Number(rate)))
        ? 'A whole number of messages, 1 or more.'
        : null,
  };
}

export interface WidgetConfigSectionsProps {
  form: WidgetFormState;
  set: <K extends keyof WidgetFormState>(key: K, value: WidgetFormState[K]) => void;
  /** The workflows the crew field draws on — the crews you may pick from on a
   *  create page, and on a detail page whatever list the *attached* crew's name
   *  can be resolved in (it may no longer be a crew, and it is still its name). */
  crewFlows: { id: string; name: string }[];
  /** The saved record, when there is one. Its presence is what makes the crew
   *  field read-only — not a `variant` prop, because that would let a caller
   *  ask for an editable crew on a record where the API cannot honour it. */
  widget: Widget | null;
  errors: { name: string | null; rate: string | null };
}

export function WidgetConfigSections({
  form,
  set,
  crewFlows,
  widget,
  errors,
}: WidgetConfigSectionsProps) {
  const setConfig = (patch: Partial<WidgetDisplayConfig>) =>
    set('config', { ...form.config, ...patch });

  return (
    <>
      <Section
        density="page"
        icon={SquarePen}
        title="Identity"
        description="What this widget is called in here, and which crew answers the visitors who chat with it."
        anchorId={WIDGET_ANCHORS.identity}
      >
        <div className="flex flex-col gap-4 p-5">
          <div className="grid gap-4 sm:grid-cols-2">
            <Field
              htmlFor="widget-name"
              label="Name"
              hint="Only ever shown in Tamtree. Visitors see the header title below."
              error={errors.name}
            >
              {(field) => (
                <Input
                  {...field}
                  placeholder="e.g. Support chat"
                  value={form.name}
                  onChange={(event) => set('name', event.target.value)}
                />
              )}
            </Field>

            <Field
              htmlFor="widget-flow"
              label="Crew workflow"
              hint={
                widget
                  ? 'Fixed once the widget exists — a new crew means a new widget.'
                  : 'The crew that answers. Only crew workflows can drive a widget.'
              }
            >
              {widget ? (
                <Input
                  id="widget-flow"
                  disabled
                  value={
                    crewFlows.find((flow) => flow.id === widget.flow_id)?.name ?? widget.flow_id
                  }
                />
              ) : (
                <Select value={form.flow_id} onValueChange={(value) => set('flow_id', value)}>
                  <SelectTrigger id="widget-flow">
                    <SelectValue placeholder="Choose a crew" />
                  </SelectTrigger>
                  <SelectContent>
                    {crewFlows.map((flow) => (
                      <SelectItem key={flow.id} value={flow.id}>
                        {flow.name}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              )}
            </Field>
          </div>
        </div>
      </Section>

      <Section
        density="page"
        icon={Palette}
        title="Appearance"
        description="How the widget looks on the page you paste it into. Everything here is live the moment you save — the snippet never has to be re-pasted."
        anchorId={WIDGET_ANCHORS.appearance}
      >
        <div className="flex flex-col gap-4 p-5">
          {/* A `RadioGroup`, not a `Select`: each mode needs the sentence that
              says what it does to the host page, and an option list you have to
              open to read is an option list you choose the first item from. */}
          <RadioGroup
            legend="Display mode"
            hint="Changes where the widget sits on the page. It does not change what the crew does."
            value={form.config.mode ?? 'bubble'}
            onChange={(mode) => setConfig({ mode })}
            options={WIDGET_MODES}
          />

          <div className="grid gap-4 sm:grid-cols-2">
            <Field
              htmlFor="widget-accent"
              label="Accent colour"
              hint="The launcher, the header and the send button."
            >
              <ColorInput
                id="widget-accent"
                value={form.config.accent ?? ''}
                fallback={DEFAULT_ACCENT}
                placeholder={DEFAULT_ACCENT}
                onChange={(accent) => setConfig({ accent })}
              />
            </Field>

            <Field
              htmlFor="widget-title"
              label="Header title"
              hint="Shown to visitors. Defaults to the widget's name."
            >
              {(field) => (
                <Input
                  {...field}
                  placeholder={form.name || 'Widget name'}
                  value={form.config.title ?? ''}
                  onChange={(event) => setConfig({ title: event.target.value })}
                />
              )}
            </Field>
          </div>

          <Field
            htmlFor="widget-greeting"
            label="Greeting"
            hint="The first message, written before anyone has said anything. Ask a question rather than announcing yourself."
          >
            {(field) => (
              <Textarea
                {...field}
                rows={2}
                placeholder="Hi! How can I help?"
                value={form.config.greeting ?? ''}
                onChange={(event) => setConfig({ greeting: event.target.value })}
              />
            )}
          </Field>

          <Field
            htmlFor="widget-placeholder"
            label="Composer placeholder"
            hint="The grey text in the empty message box."
          >
            {(field) => (
              <Input
                {...field}
                placeholder="Type a message…"
                value={form.config.placeholder ?? ''}
                onChange={(event) => setConfig({ placeholder: event.target.value })}
              />
            )}
          </Field>

          {/* Gated on the reader — before that,
              this control would have shipped with no effect. */}
          <RadioGroup
            legend="Transparency"
            hint="How much of the crew's working is shown to the visitor. Choice buttons, the approval wait and its cancel are the same at both tiers — tool-approval authority never reaches a visitor either way."
            value={form.config.transparency ?? 'minimal'}
            onChange={(transparency) => setConfig({ transparency })}
            options={WIDGET_TRANSPARENCY_TIERS}
          />
        </div>
      </Section>

      <Section
        density="page"
        icon={ShieldCheck}
        title="Access"
        description="Which sites may embed this widget, and whether it answers at all. Both take effect on save, everywhere the snippet is already pasted."
        anchorId={WIDGET_ANCHORS.access}
      >
        <div className="flex flex-col gap-4 p-5">
          <Field
            htmlFor="widget-origins"
            label="Allowed origins"
            hint="One per line. Only these sites can embed the widget — leave it empty, or use *, to allow any."
          >
            {(field) => (
              <Textarea
                {...field}
                rows={3}
                className="font-mono"
                placeholder={'https://example.com\nhttps://app.example.com'}
                value={form.allowed_origins}
                onChange={(event) => set('allowed_origins', event.target.value)}
              />
            )}
          </Field>

          <SwitchRow
            id="widget-active"
            label="Answer visitors"
            description="Turn this off to pause the widget. The snippet stays on the page and stops connecting."
            checked={form.is_active}
            onCheckedChange={(checked) => set('is_active', checked)}
          />
        </div>
      </Section>

      <Disclosure
        icon={SlidersHorizontal}
        title="Advanced settings"
        description="You usually don't need to touch these."
      >
        <div className="flex flex-col gap-4 p-5">
          <Field
            htmlFor="widget-rate"
            label="Rate limit (messages per visitor, per minute)"
            hint="Left empty, the workspace default applies."
            error={errors.rate}
          >
            {(field) => (
              <Input
                {...field}
                type="number"
                min={1}
                className="max-w-32"
                placeholder="Default"
                value={form.rate_limit_rpm}
                onChange={(event) => set('rate_limit_rpm', event.target.value)}
              />
            )}
          </Field>
        </div>
      </Disclosure>
    </>
  );
}
