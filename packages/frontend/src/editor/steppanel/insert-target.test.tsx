/**
 * The two ways a remembered insert target can go stale — both of which would
 * put text into a field the author is not looking at, which is the failure mode
 * the whole design exists to prevent.
 */

import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { InsertTargetProvider, useInsertTarget, useInsertTargetClaim } from './insert-target';
import { stepSource } from '../params/pill-types';

function Field({ label, onInsert }: { label: string; onInsert?: (ref: string) => void }) {
  const claim = useInsertTargetClaim(label, label, (source, expression) =>
    // Source-shaped. These fixtures only ever claim a step, so flattening
    // back to the id keeps the assertions reading as they did.
    onInsert?.(`${source.kind === 'step' ? source.nodeId : source.kind}:${expression}`),
  );
  return <input aria-label={label} onFocus={claim.onFocus} />;
}

/** Prints the current target's name, and offers a way to write to it. */
function Readout() {
  const target = useInsertTarget();
  return (
    <div>
      <span data-testid="target">{target ? target.label : 'none'}</span>
      <button type="button" onClick={() => target?.insert(stepSource('trigger'), 'email')}>
        insert
      </button>
    </div>
  );
}

describe('the insert target', () => {
  it('is empty until a field takes focus', () => {
    render(
      <InsertTargetProvider resetKey="a">
        <Readout />
        <Field label="URL" />
      </InsertTargetProvider>,
    );
    expect(screen.getByTestId('target')).toHaveTextContent('none');
  });

  it('clears when the selected step changes', () => {
    // A target belonging to the previous step's fields would be a live
    // reference into a tree that has unmounted.
    const { rerender } = render(
      <InsertTargetProvider resetKey="step_1">
        <Readout />
        <Field label="URL" />
      </InsertTargetProvider>,
    );
    fireEvent.focus(screen.getByLabelText('URL'));
    expect(screen.getByTestId('target')).toHaveTextContent('URL');

    rerender(
      <InsertTargetProvider resetKey="step_2">
        <Readout />
        <Field label="URL" />
      </InsertTargetProvider>,
    );
    expect(screen.getByTestId('target')).toHaveTextContent('none');
  });

  it('clears when the claiming field unmounts', () => {
    // A `display_options` rule hiding the field, mid-edit. Inserting into a
    // field that is no longer on screen is the same surprise by another route.
    const { rerender } = render(
      <InsertTargetProvider resetKey="a">
        <Readout />
        <Field label="Batch size" />
      </InsertTargetProvider>,
    );
    fireEvent.focus(screen.getByLabelText('Batch size'));
    expect(screen.getByTestId('target')).toHaveTextContent('Batch size');

    rerender(
      <InsertTargetProvider resetKey="a">
        <Readout />
      </InsertTargetProvider>,
    );
    expect(screen.getByTestId('target')).toHaveTextContent('none');
  });

  it('keeps a newer claim when an older field releases after it', () => {
    /* Focus order is `blur(a) → focus(b)` or `focus(b) → blur(a)` depending on
       the browser and control. An unconditional release would let the trailing
       teardown of the *old* field wipe the claim the new one just made. */
    /* Keyed, as `ParamPanel` keys its fields (`${instance.id}:${field.name}`).
       Without keys React reconciles these by *position*, so removing URL turns
       the first field into Body and unmounts the second — and the release that
       fires is Body's, for a field that is still on screen. The keys are what
       make "URL went away" mean what it says. */
    const { rerender } = render(
      <InsertTargetProvider resetKey="a">
        <Readout />
        <Field key="URL" label="URL" />
        <Field key="Body" label="Body" />
      </InsertTargetProvider>,
    );
    fireEvent.focus(screen.getByLabelText('URL'));
    fireEvent.focus(screen.getByLabelText('Body'));
    expect(screen.getByTestId('target')).toHaveTextContent('Body');

    // URL goes away; Body still holds the claim.
    rerender(
      <InsertTargetProvider resetKey="a">
        <Readout />
        <Field key="Body" label="Body" />
      </InsertTargetProvider>,
    );
    expect(screen.getByTestId('target')).toHaveTextContent('Body');
  });

  it('writes through to the field that claimed it', () => {
    const onInsert = vi.fn();
    render(
      <InsertTargetProvider resetKey="a">
        <Readout />
        <Field label="URL" onInsert={onInsert} />
      </InsertTargetProvider>,
    );
    fireEvent.focus(screen.getByLabelText('URL'));
    fireEvent.click(screen.getByRole('button', { name: 'insert' }));
    expect(onInsert).toHaveBeenCalledWith('trigger:email');
  });

  it('is null outside a provider, so the field controls work elsewhere', () => {
    // The same controls render in the crew member inspector and the extension
    // config form, where there is no Input card to serve.
    render(<Field label="URL" />);
    fireEvent.focus(screen.getByLabelText('URL'));
    expect(screen.getByLabelText('URL')).toBeInTheDocument();
  });
});
