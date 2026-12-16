import { fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it } from 'vitest';

import type { NodeInstance, NodeManifest } from '../../editor/types';
import { CaseStepSettings } from './CaseStepSettings';
import type { CaseForm } from './flow-case-form';

const nodes = [
  { id: 'start', type: 'trigger', params: {} },
  { id: 'greet', type: 'greeter', params: {} },
  { id: 'send', type: 'mailer', params: { to: 'ada@example.com' } },
] as unknown as NodeInstance[];
const manifests = [
  { name: 'trigger', display_name: 'Trigger', params: [] },
  { name: 'greeter', display_name: 'Greeter', params: [{ name: 'greeting', label: 'Greeting' }] },
  { name: 'mailer', display_name: 'Mailer', params: [{ name: 'to', label: 'To' }] },
] as unknown as NodeManifest[];

function Harness() {
  const [rows, setRows] = useState<CaseForm['overrides']>([]);
  return (
    <CaseStepSettings
      rows={rows}
      onChange={setRows}
      nodes={nodes}
      manifests={manifests}
      issues={[]}
      loaded
    />
  );
}

const pick = (step: string) =>
  fireEvent.change(screen.getByLabelText('Keep a step’s settings'), { target: { value: step } });

describe('CaseStepSettings', () => {
  it('opens a card for a step whose settings are all unset, to pick settings from', () => {
    render(<Harness />);
    pick('greet');
    expect(screen.getByTestId('case-step-greet')).toHaveTextContent('keeps nothing yet');
    fireEvent.change(screen.getByLabelText('Keep another setting of greet'), {
      target: { value: 'greeting' },
    });
    expect(screen.getByLabelText('Value of greet.greeting')).toBeInTheDocument();
  });

  it('keeps a step’s current settings when picked', () => {
    render(<Harness />);
    pick('send');
    expect(screen.getByLabelText('Value of send.to')).toHaveValue('ada@example.com');
  });

  it('offers a step with no settings at all, but not to pick', () => {
    render(<Harness />);
    expect(screen.getByRole('option', { name: 'start — no settings' })).toBeDisabled();
  });

  it('closes an empty card on Use the workflow’s settings', () => {
    render(<Harness />);
    pick('greet');
    fireEvent.click(screen.getByRole('button', { name: 'Use the workflow’s settings' }));
    expect(screen.queryByTestId('case-step-greet')).toBeNull();
  });
});
