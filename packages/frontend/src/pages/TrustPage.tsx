/**
 * /trust — the Trust Centre: one page answering "is my AI okay"
 * for policies and guardrails together, replacing the separate /policies
 * and /guardrails screens (both now redirect here). Proof before config
 * (order per the redesign's decision 0b): setup → summary → recent
 * activity → your rules → activity log → wider protections → change history.
 */

import { Plus } from 'lucide-react';
import { useCallback, useState } from 'react';

import { Button, LIST_PAGE_FRAME, PageHeader } from '../components/ui';
import { ActivityFeed } from '../trust/ActivityFeed';
import { AiSummary } from '../trust/AiSummary';
import { ChangeHistory } from '../trust/ChangeHistory';
import { DriftAlerts } from '../trust/DriftAlerts';
import { JudgeModelBar } from '../trust/JudgeModelBar';
import { RecentActivity } from '../trust/RecentActivity';
import { RuleGroups } from '../trust/RuleGroups';
import { SetupBanner } from '../trust/SetupBanner';
import { UnusableJudgeBanner } from '../trust/UnusableJudgeBanner';
import { WiderProtections } from '../trust/WiderProtections';
import { AddRuleWizard } from '../trust/wizard/AddRuleWizard';
import type { WizardKind } from '../trust/wizard/KindStep';
import { RANGES, type RangeKey } from '../lib/api/trust';

export function TrustPage() {
  const [wizardOpen, setWizardOpen] = useState(false);
  // Undefined for the header button (start at "what kind of rule?"); the
  // Voice & brand footer link already implies "write a rule" so it skips
  // straight past that question.
  const [wizardKind, setWizardKind] = useState<WizardKind | undefined>(undefined);

  const openWizard = useCallback((kind?: WizardKind) => {
    setWizardKind(kind);
    setWizardOpen(true);
  }, []);

  // One shared time window for the whole page. `RecentActivity`'s range
  // switch drives `RuleGroups`'s "stepped in" counts and `ActivityFeed`'s
  // default window too, so the numbers on screen can't disagree about what
  // period they describe. A bucket click on the chart narrows the feed to
  // that exact slice; changing the range clears the narrowing, since the
  // clicked bucket no longer corresponds to anything on screen.
  const [range, setRange] = useState<RangeKey>('7d');
  const activeRange = RANGES.find((r) => r.key === range) ?? RANGES[1];
  const [activeWindow, setActiveWindow] = useState<{ from: string; to: string } | null>(null);

  const handleRangeChange = (next: RangeKey) => {
    setRange(next);
    setActiveWindow(null);
  };

  return (
    <div className={LIST_PAGE_FRAME}>
      {/* The page owns its own `<h1>` and its primary. A hub, not a
          listing — the shell bar keeps its breadcrumb like everywhere else. */}
      <PageHeader
        sticky
        title="Trust"
        lede="The rules that check what your agents do before anyone sees it."
        docs="user-guide/agents-and-ai/personas-and-policies"
        actions={
          <Button onClick={() => openWizard()} icon={<Plus className="h-4 w-4" aria-hidden />}>
            Add a rule
          </Button>
        }
      />

      <AddRuleWizard isOpen={wizardOpen} onClose={() => setWizardOpen(false)} initialKind={wizardKind} />

      {/* One owner for the vertical rhythm.
          It used to be split: the page wrapped four children in `mt-6` while
          `SetupBanner`, `UnusableJudgeBanner`, `JudgeModelBar` and `DriftAlerts`
          each carried their own — so the gap above the summary depended on
          which banners happened to be showing, and a banner that rendered
          `null` left the one below it flush against the hero. A single
          `gap-6` on the stack cannot get that wrong: a hidden child
          contributes no gap, which is the whole behaviour that was being
          hand-simulated. */}
      <div className="mt-6 flex flex-col gap-6">
        <SetupBanner />
        <UnusableJudgeBanner />

        {/* Above the summary — "what changed this week" is why someone
            opens this page, and the panels below describe the steady state. */}
        <DriftAlerts />

        <JudgeModelBar />

        <AiSummary days={activeRange.days} windowLabel={activeRange.label} />

        <RecentActivity range={range} onRangeChange={handleRangeChange} onSelectBucket={setActiveWindow} />

        <RuleGroups onAddRule={() => openWizard('write_rule')} days={activeRange.days} />

        <ActivityFeed
          days={activeRange.days}
          activeWindow={activeWindow}
          onClearWindow={() => setActiveWindow(null)}
        />

        <WiderProtections />

        <ChangeHistory />
      </div>
    </div>
  );
}
