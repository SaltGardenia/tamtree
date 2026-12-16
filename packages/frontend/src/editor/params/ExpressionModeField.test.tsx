import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { useState } from 'react';
import { beforeAll, describe, expect, it, vi } from 'vitest';

import { ExpressionModeField } from './ExpressionModeField';
import { FIELD_DRAG_MIME, fieldDragKey } from '../insertpicker/catalog';
import type { ContractField, StepContract } from '../../lib/api/flows';

beforeAll(() => {
  window.HTMLElement.prototype.scrollIntoView = vi.fn();
  window.HTMLElement.prototype.hasPointerCapture = vi.fn();
  window.HTMLElement.prototype.releasePointerCapture = vi.fn();
});

const MIXED = 'Hello {{ $node("n1").json["x"] }} and {{ $json["y"] }}';

function contractField(name: string, overrides: Partial<ContractField> = {}): ContractField {
  return {
    name,
    path: name,
    expression: `["${name}"]`,
    type: 'string',
    required: false,
    sample: null,
    children: [],
    ...overrides,
  };
}

function stepContract(fields: ContractField[]): StepContract {
  return {
    node_id: 'n1',
    port: 'main',
    provenance: 'observed',
    json_schema: {},
    fields,
    drift: [],
    sources: ['observed'],
    sample_source: 'run',
    run_id: 'run-1',
  };
}

function renderField(props: Partial<Parameters<typeof ExpressionModeField>[0]> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const onChange = vi.fn();
  const result = render(
    <QueryClientProvider client={client}>
      <ExpressionModeField
        ariaLabel="Prompt"
        value={MIXED}
        onChange={onChange}
        fxMode={false}
        onToggleFx={vi.fn()}
        upstreamNames={[]}
        {...props}
      />
    </QueryClientProvider>,
  );
  return { ...result, onChange };
}

describe('ExpressionModeField', () => {
  it('1. ƒx mode shows a textarea with the exact stored string', () => {
    renderField({ fxMode: true });
    const box = screen.getByRole('textbox', { name: 'Prompt' }) as HTMLTextAreaElement;
    expect(box.tagName).toBe('TEXTAREA');
    expect(box.value).toBe(MIXED);
  });

  it('2. editing in ƒx mode fires onChange with the raw string, unmodified', () => {
    const { onChange } = renderField({ fxMode: true, value: 'a' });
    const box = screen.getByRole('textbox', { name: 'Prompt' });
    fireEvent.change(box, { target: { value: '  spaced {{ raw }}  ' } });
    expect(onChange).toHaveBeenCalledWith('  spaced {{ raw }}  ');
  });

  it('ƒx mode says a value without {{ }} is plain text, and wraps it in one click', () => {
    const { onChange } = renderField({ fxMode: true, value: '40 + 2' });
    expect(screen.getByText(/so this is sent as plain/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Wrap in {{ }}' }));
    expect(onChange).toHaveBeenCalledWith('{{ 40 + 2 }}');
  });

  it('ƒx mode stays quiet once the value has {{ }}, and says what goes where while empty', () => {
    renderField({ fxMode: true, value: '{{ 40 + 2 }}' });
    expect(screen.queryByText(/so this is sent as plain/)).not.toBeInTheDocument();
    renderField({ fxMode: true, value: '' });
    expect(screen.getByText(/code inside \{\{ \}\}/)).toBeInTheDocument();
  });

  it('ƒx mode tints what is evaluated, and an unclosed {{ in the warning colour', () => {
    renderField({ fxMode: true, value: 'Hello {{ $json.name }} and {{ oops' });
    const marks = within(screen.getByTestId('fx-highlight')).getAllByText(/\{\{/);
    expect(marks.map((mark) => mark.textContent)).toEqual(['{{ $json.name }}', '{{ oops']);
    expect(marks[0]).not.toHaveAttribute('data-unclosed');
    expect(marks[1]).toHaveAttribute('data-unclosed');
  });

  it('a compact row expands to a tall multi-line editor and back', () => {
    renderField({ fxMode: true, compact: true, toolbarPlacement: 'inline-end', value: 'a' });
    const box = () => screen.getByRole('textbox', { name: 'Prompt' }) as HTMLTextAreaElement;
    expect(box().rows).toBe(1);
    fireEvent.click(screen.getByRole('button', { name: 'Expand to edit more' }));
    expect(box().rows).toBe(6);
    fireEvent.click(screen.getByRole('button', { name: 'Collapse to one line' }));
    expect(box().rows).toBe(1);
  });

  it('pill mode renders refs as pills, and $json as the step\u2019s own input', () => {
    const { container } = renderField({ fxMode: false, nodeNames: { n1: 'Trigger' } });
    // The chip's label is the field; the step is its hue and its title.
    const chip = container.querySelector('[data-kind="ref"]');
    expect(chip?.querySelector('.truncate')?.textContent).toBe('x');
    expect(chip?.getAttribute('title')).toContain('Trigger');
    // `$json["y"]` was an ƒx chip; it is the item this step receives, and
    // reads as such. `Input` is the panel's own word for it.
    expect(container.querySelector('[data-kind="json"]')?.textContent).toBe('Input · y');
  });

  it('still draws a real expression as an ƒx chip', () => {
    const { container } = renderField({
      fxMode: false,
      value: '{{ $json["a"] + 1 }}',
      nodeNames: {},
    });
    expect(container.querySelector('[data-kind="expr"]')?.textContent).toBe('ƒx $json["a"] + 1');
  });

  it('4. insert-data in ƒx mode splices the canonical ref at the caret', async () => {
    const { onChange } = renderField({
      fxMode: true,
      value: 'AB',
      upstreamSteps: [{ id: 'n1', name: 'Trigger' }],
      contracts: { n1: stepContract([contractField('greeting', { sample: 'hi' })]) },
    });
    const box = screen.getByRole('textbox', { name: 'Prompt' }) as HTMLTextAreaElement;
    box.focus();
    box.setSelectionRange(1, 1); // caret between A and B
    fireEvent.click(screen.getByRole('button', { name: 'Insert data' }));
    // The picker's row is an `option` holding two buttons — insert, and the
    // star. Reach the insert one by its title rather than by a name substring
    // both of them match.
    fireEvent.click(
      within(screen.getByRole('option', { name: /greeting/ })).getByTitle(/^Insert /),
    );
    expect(onChange).toHaveBeenCalledWith('A{{ $node("n1").json["greeting"] }}B');
  });

  it('insert-data in ƒx mode replaces a box holding only spaces', () => {
    const { onChange } = renderField({
      fxMode: true,
      value: ' ',
      upstreamSteps: [{ id: 'n1', name: 'Trigger' }],
      contracts: { n1: stepContract([contractField('greeting', { sample: 'hi' })]) },
    });
    const box = screen.getByRole('textbox', { name: 'Prompt' }) as HTMLTextAreaElement;
    box.focus();
    box.setSelectionRange(1, 1);
    fireEvent.click(screen.getByRole('button', { name: 'Insert data' }));
    fireEvent.click(
      within(screen.getByRole('option', { name: /greeting/ })).getByTitle(/^Insert /),
    );
    expect(onChange).toHaveBeenCalledWith('{{ $node("n1").json["greeting"] }}');
  });

  it('empty variables offer Flow settings as the picker footer, next to the group not inside it', () => {
    const onEditVariables = vi.fn();
    renderField({
      variables: [],
      onEditVariables,
      upstreamSteps: [{ id: 'n1', name: 'Trigger' }],
      contracts: { n1: stepContract([contractField('greeting')]) },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Insert data' }));
    const vars = screen.getByRole('group', { name: 'Variables' });
    expect(within(vars).getByText('This flow declares no variables yet.')).toBeInTheDocument();
    expect(within(vars).queryByRole('button', { name: 'Declare one in Flow settings' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Declare one in Flow settings' }));
    expect(onEditVariables).toHaveBeenCalled();
  });

  it('inline-end toolbar stays visible when the value already maps upstream data', () => {
    renderField({
      toolbarPlacement: 'inline-end',
      toolbarReveal: 'focus',
      value: '{{ $node("n1").json["x"] }}',
      nodeNames: { n1: 'Trigger' },
    });
    expect(screen.getByRole('button', { name: /edit as expression/i })).toBeVisible();
  });

  it('5. whitespace-only and empty values are untouched by rendering in either mode', () => {
    // fxMode shows the raw whitespace verbatim; pill mode serializes it back unchanged
    const ws = renderField({ fxMode: true, value: '   ' });
    expect((screen.getByRole('textbox', { name: 'Prompt' }) as HTMLTextAreaElement).value).toBe('   ');
    ws.unmount();
    const empty = renderField({ fxMode: true, value: '' });
    expect((screen.getByRole('textbox', { name: 'Prompt' }) as HTMLTextAreaElement).value).toBe('');
    // neither render fired onChange (toggling/rendering never mutates the value)
    expect(ws.onChange).not.toHaveBeenCalled();
    expect(empty.onChange).not.toHaveBeenCalled();
  });
});

function caretAtEnd(box: HTMLElement) {
  box.focus();
  const node = box.firstChild ?? box;
  const offset = node.nodeType === Node.TEXT_NODE ? (node.textContent ?? '').length : box.childNodes.length;
  const range = document.createRange();
  if (node.nodeType === Node.TEXT_NODE) range.setStart(node, offset);
  else range.setStart(box, offset);
  range.collapse(true);
  const sel = document.getSelection();
  sel?.removeAllRanges();
  sel?.addRange(range);
}

function StatefulField(props: Partial<Parameters<typeof ExpressionModeField>[0]> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const [value, setValue] = useState(String(props.value ?? ''));
  return (
    <QueryClientProvider client={client}>
      <ExpressionModeField
        ariaLabel="Prompt"
        fxMode={false}
        onToggleFx={vi.fn()}
        upstreamNames={[]}
        upstreamSteps={[{ id: 'n1', name: 'Trigger' }]}
        contracts={{ n1: stepContract([contractField('greeting')]) }}
        {...props}
        value={value}
        onChange={(next) => {
          setValue(next);
          (props.onChange as ((v: string) => void) | undefined)?.(next);
        }}
      />
    </QueryClientProvider>
  );
}

describe('ExpressionModeField — @ mention', () => {
  function armMention(box: HTMLElement) {
    fireEvent.focus(box);
    caretAtEnd(box);
    fireEvent.keyUp(box);
  }

  it('opens Insert data when @ is the caret at the start of a value', () => {
    render(<StatefulField value="@" />);
    armMention(screen.getByRole('textbox', { name: 'Prompt' }));
    expect(screen.getByRole('dialog', { name: 'Insert data' })).toBeInTheDocument();
  });

  it('does not open Insert data in the middle of an email', () => {
    render(<StatefulField value="ada@" />);
    armMention(screen.getByRole('textbox', { name: 'Prompt' }));
    expect(screen.queryByRole('dialog', { name: 'Insert data' })).toBeNull();
  });

  it('picking a field consumes the @ rather than leaving it in front of the reference', () => {
    const onChange = vi.fn();
    render(<StatefulField value="@" onChange={onChange} />);
    armMention(screen.getByRole('textbox', { name: 'Prompt' }));
    fireEvent.click(within(screen.getByRole('option', { name: /greeting/ })).getByTitle(/^Insert /));
    expect(onChange).toHaveBeenCalledWith('{{ $node("n1").json["greeting"] }}');
  });

  it('the same gesture works in ƒx mode', () => {
    const onChange = vi.fn();
    render(<StatefulField fxMode value="" onChange={onChange} />);
    const box = screen.getByRole('textbox', { name: 'Prompt' }) as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: '@' } });
    box.setSelectionRange(1, 1);
    fireEvent.select(box);
    expect(screen.getByRole('dialog', { name: 'Insert data' })).toBeInTheDocument();
    fireEvent.click(within(screen.getByRole('option', { name: /greeting/ })).getByTitle(/^Insert /));
    expect(onChange).toHaveBeenCalledWith('{{ $node("n1").json["greeting"] }}');
  });
});

/** A field dragged out of the picker, dropped on the value. The
 *  drag source and the key's encoding are the Code arc's; what is new is that
 *  an ordinary expression param is now a target, so every param is, not only
 *  the Set rows the mock draws it on. */
describe('ExpressionModeField — field drop', () => {
  // `greeting`'s catalogue id is its subscript expression, which is what
  // `segmentFor` appends — the same id `FieldRow` puts in the dataTransfer.
  const GREETING = fieldDragKey('n1', '["greeting"]');
  const fieldDrag = (key = GREETING) => ({ types: [FIELD_DRAG_MIME], getData: () => key });
  const textDrag = { types: ['text/plain'], getData: () => 'hello' };

  it('outlines the value only while a field drag is over it', () => {
    render(<StatefulField value="" />);
    const box = screen.getByTestId('expression-value');
    expect(screen.queryByTestId('expression-drop-target')).toBeNull();

    fireEvent.dragEnter(box, { dataTransfer: textDrag });
    expect(screen.queryByTestId('expression-drop-target')).toBeNull();

    fireEvent.dragEnter(box, { dataTransfer: fieldDrag() });
    expect(screen.getByTestId('expression-drop-target')).toBeInTheDocument();

    fireEvent.dragLeave(box, { dataTransfer: fieldDrag(), relatedTarget: document.body });
    expect(screen.queryByTestId('expression-drop-target')).toBeNull();
  });

  it('a drop spells the same reference a tap on that row does', () => {
    const onChange = vi.fn();
    render(<StatefulField value="" onChange={onChange} />);
    const box = screen.getByTestId('expression-value');
    fireEvent.dragEnter(box, { dataTransfer: fieldDrag() });
    fireEvent.drop(box, { dataTransfer: fieldDrag() });
    expect(onChange).toHaveBeenCalledWith('{{ $node("n1").json["greeting"] }}');
    expect(screen.queryByTestId('expression-drop-target')).toBeNull();
  });

  it('in ƒx mode an unfocused value takes the drop at its end, never in front', () => {
    const onChange = vi.fn();
    render(<StatefulField fxMode value="Hi " onChange={onChange} />);
    const box = screen.getByTestId('expression-value');
    fireEvent.drop(box, { dataTransfer: fieldDrag() });
    expect(onChange).toHaveBeenCalledWith('Hi {{ $node("n1").json["greeting"] }}');
  });

  it('a key from a stale catalogue is a no-op, like a click on a row that has gone', () => {
    const onChange = vi.fn();
    render(<StatefulField value="" onChange={onChange} />);
    const box = screen.getByTestId('expression-value');
    fireEvent.drop(box, { dataTransfer: fieldDrag(fieldDragKey('deleted', '["gone"]')) });
    expect(onChange).not.toHaveBeenCalled();
  });

  it('leaves a drag that is not a field alone — no outline, no insert', () => {
    const onChange = vi.fn();
    render(<StatefulField value="" onChange={onChange} />);
    const box = screen.getByTestId('expression-value');
    fireEvent.dragEnter(box, { dataTransfer: textDrag });
    fireEvent.drop(box, { dataTransfer: textDrag });
    expect(onChange).not.toHaveBeenCalled();
    expect(screen.queryByTestId('expression-drop-target')).toBeNull();
  });
});
