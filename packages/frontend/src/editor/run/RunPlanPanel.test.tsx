import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type { PlanSource, PlanStep } from '../../lib/api/flows';
import { RunPlanPanel } from './RunPlanPanel';
import { planRows } from './run-plan-rows';

const step = (node_id: string, how: PlanStep['how'], available: PlanSource[], extra: Partial<PlanStep> = {}): PlanStep => ({
  node_id,
  node_type: 't',
  name: node_id[0].toUpperCase() + node_id.slice(1),
  how,
  from_run_id: how === 'recorded' ? 'run-01a17d38e8f61d' : null,
  side_effecting: available.includes('send'),
  mode: null,
  options: (['reuse', 'case', 'run', 'send', 'preview', 'stop'] as PlanSource[]).map((source) => ({
    source,
    available: available.includes(source),
    reason: available.includes(source) ? null : `no ${source} here`,
  })),
  ...extra,
});

/* Resumed from Render: Settings (changed) and Voice reused before it, Upload
   after it previews by default. */
const PLAN: PlanStep[] = [
  step('settings', 'recorded', ['reuse', 'run'], {
    default: 'reuse',
    changed: [{ path: 'params.quality', before: 'final', after: 'draft' }],
  }),
  step('voice', 'recorded', ['reuse', 'send', 'preview'], {
    default: 'reuse',
    recorded_cost: { duration_ms: 74000, tokens_in: 0, tokens_out: 0, cost_usd: 0.02 },
  }),
  step('render', 'run', ['send'], { default: 'send' }),
  step('upload', 'run', ['send', 'preview', 'stop'], { default: 'preview' }),
];

const openMenu = (trigger: HTMLElement) => fireEvent.pointerDown(trigger, { button: 0, ctrlKey: false });
const openBefore = () => fireEvent.click(screen.getByTestId('run-plan-before-summary'));

function panel(choices = {}, props: Partial<Parameters<typeof RunPlanPanel>[0]> = {}) {
  const onChoose = vi.fn();
  const onRun = vi.fn();
  const onSelectRow = vi.fn();
  render(
    <RunPlanPanel
      entry="resume"
      rows={planRows(PLAN, 'render', choices)}
      dataFrom="Run #e8f61d"
      startName="Render"
      onChoose={onChoose}
      onRun={onRun}
      onSelectRow={onSelectRow}
      onClose={vi.fn()}
      {...props}
    />,
  );
  return { onChoose, onRun, onSelectRow };
}

describe('RunPlanPanel', () => {
  it('runs, and says what reuse saves', () => {
    const { onRun } = panel();
    expect(screen.getByTestId('run-plan-totals')).toHaveTextContent('saves ~74 s · $0.020');
    expect(screen.getByTestId('run-plan-run')).toHaveTextContent('Resume from Render · 1 send');
    fireEvent.click(screen.getByTestId('run-plan-run'));
    expect(onRun).toHaveBeenCalledOnce();
  });

  it('names what changed, and offers only the possible sources with reasons for the rest', () => {
    const { onChoose } = panel();
    openBefore();
    const rows = screen.getAllByTestId('run-plan-row');
    expect(within(rows[0]).getByTestId('run-plan-changed')).toHaveTextContent('quality: final → draft');
    openMenu(within(rows[3]).getByTestId('run-plan-source'));
    const menu = screen.getByRole('menu');
    expect(within(menu).getByText('no reuse here')).toBeInTheDocument();
    fireEvent.click(within(menu).getByText('Send'));
    expect(onChoose).toHaveBeenCalledWith('upload', 'send');
  });

  it('warns about a stale input only once Reuse is picked, and says why', () => {
    const steps = [
      PLAN[0],
      PLAN[2],
      step('upload', 'recorded', ['reuse', 'send', 'preview'], { default: 'preview', input_changed: ['render'] }),
    ];
    const rows = (choices: Record<string, PlanSource>) => planRows(steps, 'render', choices);
    const { rerender } = render(
      <RunPlanPanel entry="resume" rows={rows({ upload: 'send' })} dataFrom="Run #e8f61d" onChoose={vi.fn()} onRun={vi.fn()} onClose={vi.fn()} />,
    );
    expect(screen.queryByTestId('run-plan-input-changed')).toBeNull();
    openMenu(within(screen.getAllByTestId('run-plan-row')[1]).getByTestId('run-plan-source'));
    expect(screen.getByRole('menu')).toHaveTextContent('Made from the old output of render: render runs again now');
    rerender(
      <RunPlanPanel entry="resume" rows={rows({ upload: 'reuse' })} dataFrom="Run #e8f61d" onChoose={vi.fn()} onRun={vi.fn()} onClose={vi.fn()} />,
    );
    expect(screen.getByTestId('run-plan-input-changed')).toHaveTextContent(
      'Reuses output made from the old output of render: render runs again now, so it may be out of date.',
    );
  });

  it('shows Data from as the editor’s data, not a choice', () => {
    panel();
    const dataFrom = screen.getByTestId('run-plan-data-from');
    expect(dataFrom).toHaveTextContent('↺ Run #e8f61d');
    expect(screen.queryByRole('combobox', { name: 'Data from' })).toBeNull();
  });
});

describe('RunPlanPanel blocks a start that needs an earlier step', () => {
  const missing = [PLAN[0], step('voice', 'run', ['send', 'preview'], { default: null }), PLAN[2], PLAN[3]];

  it('holds the run, says why, and offers that step instead', () => {
    const onStartChange = vi.fn();
    render(
      <RunPlanPanel
        entry="continue"
        rows={planRows(missing, 'render', {})}
        dataFrom="Run #e8f61d"
        startName="Render"
        gate={{ node_id: 'render', reason: 'no_saved_output', step: 'voice' }}
        onStartChange={onStartChange}
        onChoose={vi.fn()}
        onRun={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    expect(screen.getByTestId('run-plan-run')).toBeDisabled();
    expect(screen.getByTestId('run-plan-blocked')).toHaveTextContent(
      'Can’t run from Render yet. voice has no saved output in Run #e8f61d.',
    );
    // The blocking step's row is shown, fixed: nothing before the start is a choice.
    const voice = screen.getAllByTestId('run-plan-source')[1];
    expect(voice).toBeDisabled();
    expect(voice).toHaveTextContent(/^No saved outputbefore$/);
    expect(screen.getByTestId('run-plan-no-output')).toHaveTextContent('Start at it to run it');
    expect(screen.queryByText(/Choose one/)).toBeNull();
    fireEvent.click(screen.getByTestId('run-plan-start-instead'));
    expect(onStartChange).toHaveBeenCalledWith('voice');
  });

  it('offers no start instead when there is no data to start on', () => {
    panel({}, { gate: { node_id: 'render', reason: 'no_data', step: 'voice' }, dataFrom: 'No data', onStartChange: vi.fn() });
    expect(screen.getByTestId('run-plan-blocked')).toHaveTextContent('Pick a run or test case in Data from');
    expect(screen.queryByTestId('run-plan-start-instead')).toBeNull();
  });

  it('folds the steps before the start into one line that opens on a click', () => {
    panel();
    expect(screen.getByTestId('run-plan-before-summary')).toHaveTextContent('2 reused from run #e8f61d');
    expect(screen.getAllByTestId('run-plan-row')).toHaveLength(2);
    openBefore();
    expect(screen.getAllByTestId('run-plan-row')).toHaveLength(4);
  });

  it('names the run a start continues on', () => {
    panel();
    expect(screen.getByRole('heading')).toHaveTextContent('Resume from Render with Run #e8f61d');
  });
});

describe('RunPlanPanel says it is a plan', () => {
  it('names the stage, what the button does, and the column of choices', () => {
    panel();
    expect(screen.getByTestId('run-plan-stage')).toHaveTextContent('Run plan · not started');
    expect(screen.getByRole('heading')).toHaveTextContent('Resume from Render');
    expect(screen.getByTestId('run-plan-column')).toHaveTextContent('This run will…');
    expect(screen.getByTestId('run-plan-totals')).toHaveTextContent(/^Plan:1 will run/);
  });

  it('says nothing about sending when no step could send', () => {
    const plan = [step('code_1', 'run', ['run'], { default: 'run' }), step('code_2', 'run', ['run'], { default: 'run' })];
    panel({}, { rows: planRows(plan, 'code_1', {}) });
    expect(screen.getByTestId('run-plan-totals')).not.toHaveTextContent('live send');
  });

  it('draws a choice as a select, and marks the start point’s as fixed', () => {
    panel();
    const [render, upload] = screen.getAllByTestId('run-plan-source');
    expect(upload).toHaveClass('bg-surface');
    expect(upload).not.toHaveClass('bg-brand-soft');
    expect(upload).toBeEnabled();
    expect(render).toBeDisabled();
    expect(render).toHaveTextContent(/Sendstart$/);
  });

  it('offers no choice before the start', () => {
    panel({ settings: 'run' });
    openBefore();
    const settings = screen.getAllByTestId('run-plan-source')[0];
    expect(settings).toBeDisabled();
    expect(settings).toHaveTextContent(/Reuse run #e8f61dbefore$/);
  });

  it('draws each group as its own card, numbered in run order', () => {
    panel();
    const groups = screen.getAllByRole('group');
    expect(groups.map((group) => group.getAttribute('aria-label'))).toEqual(['Before the start', 'Start', 'After the start']);
    expect(groups[0]).toHaveTextContent(/^1Before the start2 steps/);
    expect(groups[1]).toHaveTextContent(/^2Startruns first/);
  });

  it('moves the stage on as the run goes and pauses', () => {
    panel({}, { phase: 'progress', outcomes: { settings: 'reused', voice: 'reused', render: 'running' }, runStatus: 'running' });
    expect(screen.getByTestId('run-plan-stage')).toHaveTextContent('Running · 2 of 4');
    expect(screen.getByTestId('run-plan-column')).toHaveTextContent('Status');
  });

  it('says a run waiting for approval is paused', () => {
    panel({}, { phase: 'progress', runStatus: 'awaiting_human' });
    expect(screen.getByTestId('run-plan-stage')).toHaveTextContent('Paused · waiting for approval');
  });

  it('ends on Result, with Back to the step kept for the plan', () => {
    panel({}, { phase: 'result', runStatus: 'succeeded', onBack: vi.fn(), backLabel: 'Voice’s settings' });
    expect(screen.getByTestId('run-plan-stage')).toHaveTextContent('Result');
    expect(screen.queryByTestId('run-plan-back')).toBeNull();
  });
});

describe('RunPlanPanel phases', () => {
  it('shows each row’s live status and Stop run while the run goes', () => {
    const onStop = vi.fn();
    panel(
      {},
      {
        phase: 'progress',
        outcomes: { settings: 'reused', voice: 'reused', render: 'running', upload: 'pending' },
        runStatus: 'running',
        onStop,
      },
    );
    expect(screen.queryByTestId('run-plan-source')).not.toBeInTheDocument();
    const outcomes = screen.getAllByTestId('run-plan-outcome').map((chip) => chip.textContent);
    expect(outcomes).toEqual(['Running…', 'Pending']);
    expect(screen.getByTestId('run-plan-progress')).toHaveTextContent('Running · render · 2 of 4 steps');
    fireEvent.click(screen.getByTestId('run-plan-stop'));
    expect(onStop).toHaveBeenCalledOnce();
  });

  it('ends on the result: Back to plan, Run again, and Resume from a failed row', () => {
    const onBackToPlan = vi.fn();
    const onRunAgain = vi.fn();
    const onResumeFrom = vi.fn();
    panel(
      {},
      {
        phase: 'result',
        outcomes: { settings: 'reused', voice: 'reused', render: 'failed', upload: 'not_reached' },
        errors: { render: 'ffmpeg exited 1' },
        runStatus: 'failed',
        onBackToPlan,
        onRunAgain,
        onResumeFrom,
      },
    );
    expect(screen.getByTestId('run-plan-result')).toHaveTextContent('Failed · 2 reused · 1 failed');
    const failed = screen.getAllByTestId('run-plan-row')[0];
    expect(failed).toHaveTextContent('ffmpeg exited 1');
    fireEvent.click(within(failed).getByTestId('run-plan-resume-row'));
    expect(onResumeFrom).toHaveBeenCalledWith('render');
    fireEvent.click(screen.getByTestId('run-plan-replan'));
    fireEvent.click(screen.getByTestId('run-plan-again'));
    expect(onBackToPlan).toHaveBeenCalledOnce();
    expect(onRunAgain).toHaveBeenCalledOnce();
  });

  it('says where the reused outputs came from, and saves the run as a test case', () => {
    const onSaveAsCase = vi.fn();
    panel(
      {},
      {
        phase: 'result',
        outcomes: { settings: 'reused', voice: 'reused', render: 'sent', upload: 'previewed' },
        runStatus: 'succeeded',
        reusedFrom: 'run #e8f61d',
        onSaveAsCase,
      },
    );
    expect(screen.getByTestId('run-plan-result')).toHaveTextContent('Finished · 1 sent · 1 previewed · 2 reused from run #e8f61d');
    fireEvent.click(screen.getByTestId('run-plan-save-case'));
    expect(onSaveAsCase).toHaveBeenCalledOnce();
  });

  it('offers no save before the run has a result', () => {
    panel({}, { phase: 'progress', outcomes: { voice: 'reused' } });
    expect(screen.queryByTestId('run-plan-save-case')).toBeNull();
  });
});

describe('RunPlanPanel Send all / Safe defaults', () => {
  /* The header's edit of all the picks, applied to the picks it was given. */
  const applied = (onChooseAll: ReturnType<typeof vi.fn>, picks = {}) => onChooseAll.mock.calls[0][0](picks);
  const presets = () => screen.getByTestId('run-plan-presets');
  const openPresets = () => {
    // Radix Select drives itself with pointer capture + scrollIntoView, neither
    // of which jsdom implements — stub them so the dropdown can open.
    Element.prototype.hasPointerCapture = () => false;
    Element.prototype.releasePointerCapture = () => {};
    Element.prototype.scrollIntoView = () => {};
    fireEvent.pointerDown(presets(), { button: 0, pointerType: 'mouse' });
  };

  it('sends every row from the start on that can, leaving the start’s own default', async () => {
    const onChooseAll = vi.fn();
    panel({}, { onChooseAll });
    expect(presets()).toHaveTextContent('Safe defaults');
    openPresets();
    fireEvent.click(await screen.findByRole('option', { name: /Send all/ }));
    expect(applied(onChooseAll, { voice: 'run' })).toEqual({ voice: 'run', upload: 'send' });
  });

  it('clears the picks from the start on back to the defaults', async () => {
    const onChooseAll = vi.fn();
    panel({ upload: 'send' }, { onChooseAll });
    expect(screen.getByTestId('run-plan-run')).toHaveTextContent('Resume from Render · 2 send');
    expect(presets()).toHaveTextContent('Send all');
    openPresets();
    fireEvent.click(await screen.findByRole('option', { name: /Safe defaults/ }));
    expect(applied(onChooseAll, { upload: 'send' })).toEqual({});
  });

  it('names a mix of picks as the author’s own', () => {
    panel({ upload: 'preview', voice: 'send' }, { onChooseAll: vi.fn(), rows: planRows(PLAN, 'voice', { upload: 'preview' }) });
    expect(presets()).toHaveTextContent('Your picks');
  });

  it('offers no Send all when nothing from the start on can send', async () => {
    panel({}, { onChooseAll: vi.fn(), rows: planRows([PLAN[0]], 'settings', {}) });
    openPresets();
    expect(await screen.findByRole('option', { name: /Safe defaults/ })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: /Send all/ })).not.toBeInTheDocument();
  });

  it('offers neither without a way to apply them, nor once the run starts', () => {
    panel();
    expect(screen.queryByTestId('run-plan-presets')).not.toBeInTheDocument();
    cleanup();
    panel({}, { onChooseAll: vi.fn(), phase: 'progress' });
    expect(screen.queryByTestId('run-plan-presets')).not.toBeInTheDocument();
  });
});
