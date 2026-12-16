/**
 * The agent page's right rail: four `RailWidget`s built from the
 * single `GET /api/agents/{id}/insights` call. Every number is a
 * measurement of past runs, never an estimate — no runs in the window renders
 * an empty state, not a fabricated zero.
 *
 * "Tokens per turn" is measured per `usage_ledger` row, which is one execution
 * *segment* (up to 10 turns), not one model call — see `lib/api/agents.ts`
 * before tightening this label further.
 */

import { Activity, Coins, Cpu, Workflow } from 'lucide-react';
import { Link } from 'react-router';

import { AGENT_SECTION_ANCHORS, revealAgentAnchor } from '../../components/attachments/agent-anchors';
import { ModelChip, RailEmpty, RailStat, RailWidget, Skeleton } from '../../components/ui';
import type { Agent, AgentInsights } from '../../lib/api/agents';
import type { ModelProfile } from '../../lib/api/models';

const nf = new Intl.NumberFormat('en-US');

const money = (value: string) => `$${Number(value).toFixed(2)}`;

function formatDuration(ms: number): string {
  return `${(ms / 1000).toFixed(1)}s`;
}

function formatTokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`;
  return nf.format(n);
}

/** The rail's Model widget is read-only; "Change" is the one editable home for
 *  the control, inside the page's Advanced-settings disclosure. */
function changeModel() {
  revealAgentAnchor(document, AGENT_SECTION_ANCHORS.model)?.scrollIntoView({
    block: 'start',
    behavior: 'smooth',
  });
}

export interface AgentInsightsRailProps {
  agent: Agent;
  insights?: AgentInsights;
  isLoading: boolean;
  isError?: boolean;
  /** Looked up by `agent.model_profile_id` for the "Configured"
   *  stat's provider mark — the insights payload itself only carries
   *  provider for models actually *called*, not the one currently set. */
  modelProfiles?: ModelProfile[];
}

export function AgentInsightsRail({
  agent,
  insights,
  isLoading,
  isError,
  modelProfiles,
}: AgentInsightsRailProps) {
  if (isError) {
    return <p className="text-sm text-ink-3">Couldn’t load this agent’s activity.</p>;
  }
  if (isLoading || !insights) {
    return (
      <div className="flex flex-col gap-4">
        <Skeleton className="h-32 rounded" />
        <Skeleton className="h-24 rounded" />
        <Skeleton className="h-32 rounded" />
        <Skeleton className="h-24 rounded" />
      </div>
    );
  }

  const { window_days: days } = insights;
  const configuredProfile = modelProfiles?.find((p) => p.id === agent.model_profile_id);

  return (
    <div className="flex flex-col gap-4">
      <RailWidget icon={Activity} label="Activity" right={`${days} days`}>
        {insights.runs === 0 ? (
          <RailEmpty>No runs in the last {days} days</RailEmpty>
        ) : (
          <>
            <RailStat label="Runs" value={nf.format(insights.runs)} />
            <RailStat
              label="Avg run time"
              value={insights.avg_run_ms == null ? '—' : formatDuration(insights.avg_run_ms)}
            />
            {/* Whole-run spend for runs that referenced this agent, so
                two agents in one crew both report it — the title says so, and
                "Own spend" below is the figure that may be summed. */}
            <RailStat
              label={
                <span title="Average total spend of the runs that used this agent — including any other agent in the same crew. Not this agent's own cost; do not add it up across agents.">
                  Avg / run (whole run)
                </span>
              }
              value={
                insights.avg_cost_per_run_usd == null ? '—' : money(insights.avg_cost_per_run_usd)
              }
            />
            {/* Spend that is in none of the figures above, because no
                price for the model exists. Shown only when there is some —
                a zero here would be noise on every well-priced workspace. */}
            {insights.unpriced_calls > 0 && (
              <RailStat
                label="Not priced"
                value={`${nf.format(insights.unpriced_calls)} ${
                  insights.unpriced_calls === 1 ? 'call' : 'calls'
                }`}
              />
            )}
          </>
        )}
      </RailWidget>

      <RailWidget
        icon={Cpu}
        label="Model"
        right={
          <button type="button" onClick={changeModel} className="text-brand-ink hover:underline">
            Change
          </button>
        }
      >
        <RailStat
          label="Configured"
          value={<ModelChip provider={configuredProfile?.provider} model={agent.model_profile_name} />}
        />
        {insights.models.length === 0 ? (
          <RailEmpty>No model activity in the last {days} days</RailEmpty>
        ) : (
          insights.models.map((m) => (
            <RailStat
              key={`${m.provider}:${m.model}`}
              label={m.model}
              value={`${nf.format(m.calls)} calls`}
            />
          ))
        )}
      </RailWidget>

      <RailWidget icon={Coins} label="Tokens per turn" right={`${days} days`}>
        {insights.runs === 0 ? (
          <RailEmpty>No runs in the last {days} days</RailEmpty>
        ) : (
          <>
            <RailStat
              label="In"
              value={
                insights.avg_tokens_in_per_turn == null
                  ? '—'
                  : formatTokens(insights.avg_tokens_in_per_turn)
              }
            />
            <RailStat
              label="Out"
              value={
                insights.avg_tokens_out_per_turn == null
                  ? '—'
                  : formatTokens(insights.avg_tokens_out_per_turn)
              }
            />
            <RailStat label="Total input" value={formatTokens(insights.total_tokens_in)} />
            <RailStat label="Spend today" value={money(insights.spend_today_usd)} />
            {/* The money keyed to this agent — its own crew-member turns,
                its lead turns where it is the crew root, its agent-step calls.
                This is the one spend figure on the page that may be summed
                across agents. */}
            <RailStat
              label={
                <span title="Spend this agent is responsible for — its own turns, not the whole run's. Safe to add up across agents.">
                  Own spend
                </span>
              }
              value={money(insights.own_cost_usd)}
            />
            {/* And the caveat that keeps a low figure from reading as a
                measured zero: runs whose spend predates per-member metering
                cannot be split, and nothing in the data tells "never ran" from
                "not recorded". Decays on its own as they age out. */}
            {insights.unattributed_runs > 0 && (
              <RailStat
                label={
                  <span title="These runs spent money that could not be tied to any single agent, so it is missing from “Own spend”. Runs recorded before per-member metering, mostly.">
                    Not attributable
                  </span>
                }
                value={`${nf.format(insights.unattributed_runs)} ${
                  insights.unattributed_runs === 1 ? 'run' : 'runs'
                }`}
              />
            )}
          </>
        )}
      </RailWidget>

      <RailWidget
        icon={Workflow}
        label="Used by"
        right={`${insights.used_by.length} workflow${insights.used_by.length === 1 ? '' : 's'}`}
      >
        {insights.used_by.length === 0 ? (
          <RailEmpty>Not used by any workflow yet</RailEmpty>
        ) : (
          <div className="flex flex-col">
            {insights.used_by.map((flow) => (
              <Link
                key={flow.flow_id}
                to={`/flows/${flow.flow_id}/edit`}
                className="flex items-center justify-between gap-2 border-t border-line py-1.5 text-sm text-ink first:border-0 hover:text-brand-ink"
              >
                <span className="min-w-0 truncate">{flow.name}</span>
                <span className="shrink-0 text-ink-3 tabular-nums">{nf.format(flow.runs)}</span>
              </Link>
            ))}
          </div>
        )}
      </RailWidget>
    </div>
  );
}

/**
 * The same rail on `/agents/new`, where the agent does not exist yet.
 *
 * The create page is the detail page's form, so it is the detail page's
 * **layout** too — two columns, same widgets, same order, same labels. What
 * changes is the bodies: nothing has run, so every one of them is its own empty
 * state and not a single fabricated zero. A blank second column reads as
 * a page that failed to load; the widgets you are about to fill read as a page
 * that has not been used yet, which is what is true.
 *
 * It lives beside `AgentInsightsRail` rather than in the page so the two cannot
 * drift: a widget added above is a widget missing here, in the same file.
 */
export function AgentInsightsRailEmpty({
  modelName,
  provider,
}: {
  /** The profile the form currently has selected — the one stat that *is*
   *  knowable before the record exists, and the same "Configured" line the
   *  detail page shows. */
  modelName?: string;
  provider?: string;
}) {
  return (
    <div className="flex flex-col gap-4">
      <RailWidget icon={Activity} label="Activity">
        <RailEmpty>Nothing has run yet</RailEmpty>
      </RailWidget>

      <RailWidget
        icon={Cpu}
        label="Model"
        right={
          <button type="button" onClick={changeModel} className="text-brand-ink hover:underline">
            Change
          </button>
        }
      >
        {modelName ? (
          <RailStat label="Configured" value={<ModelChip provider={provider} model={modelName} />} />
        ) : (
          <RailEmpty>No model profile selected</RailEmpty>
        )}
      </RailWidget>

      <RailWidget icon={Coins} label="Tokens per turn">
        <RailEmpty>Nothing has run yet</RailEmpty>
      </RailWidget>

      <RailWidget icon={Workflow} label="Used by">
        <RailEmpty>Not used by any workflow yet</RailEmpty>
      </RailWidget>

      <RailWidget label="Version history">
        <RailEmpty>Creating this agent writes version 1</RailEmpty>
      </RailWidget>
    </div>
  );
}
