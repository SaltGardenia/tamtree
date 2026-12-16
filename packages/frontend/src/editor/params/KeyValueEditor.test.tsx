import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { KeyValueEditor, type KvAccessorSpec } from './KeyValueEditor';
import type { KvShape } from './key-value-rows';
import { accessorAffix, inputAccessor } from '../steppanel/code-accessors';
import { directReadHint } from '../steppanel/direct-read';

function setup(
  value: unknown = null,
  {
    shape = 'map' as KvShape,
    noun = 'field',
    accessor,
    typedValues,
  }: { shape?: KvShape; noun?: string; accessor?: KvAccessorSpec; typedValues?: boolean } = {},
) {
  const onChange = vi.fn();
  const utils = render(
    <KeyValueEditor
      label="Fields"
      shape={shape}
      noun={noun}
      value={value}
      onChange={onChange}
      accessor={accessor}
      typedValues={typedValues}
      upstreamNames={['Fetch orders']}
      upstreamSteps={[{ id: 'fetch', name: 'Fetch orders' }]}
    />,
  );
  return { ...utils, onChange };
}

/** What `ParamPanel` passes for the Code node's `input_data`, built the same
 *  way — from the speller, never from a literal. */
const INPUT_ACCESSOR: KvAccessorSpec = {
  affix: accessorAffix(inputAccessor),
  spell: inputAccessor,
};

/** Radix menus open on pointerdown in this environment, not click. */
function openRowMenu(index: number) {
  fireEvent.pointerDown(
    screen.getByRole('button', { name: `More actions for field ${index}` }),
    { button: 0, pointerType: 'mouse' },
  );
}

describe('KeyValueEditor rows', () => {
  it('renders a saved map as named rows rather than a JSON blob', () => {
    setup({ email: 'ada@example.com', status: 'new' });
    expect(screen.getByLabelText('Field name 1')).toHaveValue('email');
    expect(screen.getByLabelText('Field name 2')).toHaveValue('status');
    expect(screen.queryByLabelText('Fields as JSON')).not.toBeInTheDocument();
  });

  it('gives every row the data picker a string param gets — the whole point', () => {
    setup({ email: '' });
    expect(screen.getByRole('button', { name: 'Insert data' })).toBeInTheDocument();
  });

  it('adds a row and writes the name into the param value', () => {
    const { onChange } = setup({});
    fireEvent.click(screen.getByRole('button', { name: /add field/i }));
    fireEvent.change(screen.getByLabelText('Field name 1'), { target: { value: 'email' } });
    expect(onChange).toHaveBeenLastCalledWith({ email: '' });
  });

  it('edits a value through the pill control', () => {
    const { onChange } = setup({ email: '' });
    const box = screen.getByRole('textbox', { name: 'Field value 1' });
    box.textContent = 'ada@example.com';
    fireEvent.input(box);
    expect(onChange).toHaveBeenLastCalledWith({ email: 'ada@example.com' });
  });

  it('removes a row from its ⋯ menu', () => {
    const { onChange } = setup({ email: 'a', status: 'new' });
    openRowMenu(1);
    fireEvent.click(screen.getByRole('menuitem', { name: 'Remove' }));
    expect(onChange).toHaveBeenLastCalledWith({ status: 'new' });
  });

  it('reorders rows from the ⋯ menu — a map’s order is what the author reads back', () => {
    const { onChange } = setup({ email: 'a', status: 'new' });
    openRowMenu(2);
    fireEvent.click(screen.getByRole('menuitem', { name: 'Move up' }));
    expect(Object.keys(onChange.mock.lastCall![0] as object)).toEqual(['status', 'email']);
  });

  it('says when two rows share a name instead of silently keeping the last', () => {
    setup({ email: 'a' });
    fireEvent.click(screen.getByRole('button', { name: /add field/i }));
    fireEvent.change(screen.getByLabelText('Field name 2'), { target: { value: 'email' } });
    expect(screen.getAllByText(/share a name/i).length).toBeGreaterThan(0);
  });

  it('renders a structured value as JSON text on that row alone', () => {
    setup({ total: { field: 'amount', op: 'sum' } });
    const box = screen.getByLabelText('Field value 1') as HTMLTextAreaElement;
    expect(box.tagName).toBe('TEXTAREA');
    expect(JSON.parse(box.value)).toEqual({ field: 'amount', op: 'sum' });
  });

  it('keeps the Code node’s input_data as a list of {key, value}', () => {
    const { onChange } = setup([{ key: 'who', value: 'ada' }], { shape: 'rows', noun: 'input' });
    expect(screen.getByLabelText('Input name 1')).toHaveValue('who');
    fireEvent.change(screen.getByLabelText('Input name 1'), { target: { value: 'name' } });
    expect(onChange).toHaveBeenLastCalledWith([{ key: 'name', value: 'ada' }]);
  });

  it('shows the empty hint, not an empty box', () => {
    render(
      <KeyValueEditor
        label="Fields"
        shape="map"
        value={{}}
        onChange={vi.fn()}
        upstreamNames={[]}
        emptyHint="No fields yet — add one to set a value on every item."
      />,
    );
    expect(screen.getByText(/add one to set a value on every item/i)).toBeInTheDocument();
  });
});

describe('KeyValueEditor list rows (a sheet row’s cells)', () => {
  it('renders one nameless row per cell, addressed by position', () => {
    setup(['Ada', 'ada@example.com'], { shape: 'list', noun: 'cell' });
    expect(screen.getByRole('textbox', { name: 'Cell 1' })).toHaveTextContent('Ada');
    expect(screen.getByRole('textbox', { name: 'Cell 2' })).toHaveTextContent('ada@example.com');
    // No name to edit: the position is the name.
    expect(screen.queryByLabelText('Cell name 1')).not.toBeInTheDocument();
  });

  it('gives each cell the same data picker every other value control has', () => {
    setup([''], { shape: 'list', noun: 'cell' });
    expect(screen.getByRole('button', { name: 'Insert data' })).toBeInTheDocument();
  });

  it('writes a cell back into the array at its own position', () => {
    const { onChange } = setup(['Ada', ''], { shape: 'list', noun: 'cell' });
    const box = screen.getByRole('textbox', { name: 'Cell 2' });
    box.textContent = 'ada@example.com';
    fireEvent.input(box);
    expect(onChange).toHaveBeenLastCalledWith(['Ada', 'ada@example.com']);
  });

  it('adds an empty cell as a cell — a blank column is a column', () => {
    const { onChange } = setup(['Ada'], { shape: 'list', noun: 'cell' });
    fireEvent.click(screen.getByRole('button', { name: /add cell/i }));
    expect(onChange).toHaveBeenLastCalledWith(['Ada', '']);
  });

  it('reorders cells from the ⋯ menu — which column a value lands in is the whole point', () => {
    const { onChange } = setup(['Ada', 'Lovelace'], { shape: 'list', noun: 'cell' });
    fireEvent.pointerDown(screen.getByRole('button', { name: 'More actions for cell 2' }), {
      button: 0,
      pointerType: 'mouse',
    });
    fireEvent.click(screen.getByRole('menuitem', { name: 'Move up' }));
    expect(onChange).toHaveBeenLastCalledWith(['Lovelace', 'Ada']);
  });

  it('calls the rows view by its own noun — “Rows” beside a sheet param names the wrong thing', () => {
    setup(['Ada'], { shape: 'list', noun: 'cell' });
    expect(screen.getByRole('button', { name: 'Cells' })).toBeInTheDocument();
  });
});

describe('KeyValueEditor JSON view', () => {
  it('edits the same document as the rows, both ways', () => {
    const { onChange } = setup({ email: 'a' });
    fireEvent.click(screen.getByRole('button', { name: 'JSON' }));
    const box = screen.getByLabelText('Fields as JSON') as HTMLTextAreaElement;
    expect(JSON.parse(box.value)).toEqual({ email: 'a' });

    fireEvent.change(box, { target: { value: '{"email": "a", "status": "new"}' } });
    expect(onChange).toHaveBeenLastCalledWith({ email: 'a', status: 'new' });

    fireEvent.click(screen.getByRole('button', { name: 'Fields' }));
    expect(screen.getByLabelText('Field name 2')).toHaveValue('status');
  });

  it('holds the last valid value while the text is mid-edit', () => {
    const { onChange } = setup({ email: 'a' });
    fireEvent.click(screen.getByRole('button', { name: 'JSON' }));
    const box = screen.getByLabelText('Fields as JSON');
    fireEvent.change(box, { target: { value: '{"email": ' } });
    expect(screen.getByText(/not valid json yet/i)).toBeInTheDocument();
    expect(onChange).not.toHaveBeenCalled();
  });
});

describe('KeyValueEditor with a value rows cannot hold', () => {
  it('shows the raw JSON and says why, rather than dropping the expression', () => {
    setup('{{ $json["everything"] }}');
    expect(screen.queryByLabelText('Field name 1')).not.toBeInTheDocument();
    expect(screen.getByLabelText('Fields as JSON')).toHaveValue('{{ $json["everything"] }}');
    expect(screen.getByText(/set as a whole/i)).toBeInTheDocument();
  });
});

describe('KeyValueEditor with an accessor (the row as a wire)', () => {
  it('frames the name in the accessor the row produces, so the card shows the text the code must spell', () => {
    setup({ number1: '' }, { noun: 'input', accessor: INPUT_ACCESSOR });
    // Once as the name column's header, and per row on the name itself.
    expect(screen.getByText('inputs["…"]')).toBeInTheDocument();
    expect(screen.getByLabelText('Input name 1')).toHaveValue('number1');
    expect(screen.getByLabelText('Input name 1')).toHaveAttribute('title', 'inputs["number1"]');
  });

  it('does not draw a frame for a caller with no accessor — a Set field is read back by nobody', () => {
    setup({ email: '' });
    expect(screen.queryByText('inputs["…"]')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^copy inputs/i })).not.toBeInTheDocument();
  });

  it('copies the exact accessor, escaping and all — the frame teaches, the copy is the truth', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    setup({ 'say "hi"': '' }, { noun: 'input', accessor: INPUT_ACCESSOR });
    fireEvent.click(screen.getByRole('button', { name: `Copy ${inputAccessor('say "hi"')}` }));
    expect(writeText).toHaveBeenCalledWith('inputs["say \\"hi\\""]');
  });

  it('offers no copy for a row with no name yet — there is no accessor to hand over', () => {
    setup({}, { noun: 'input', accessor: INPUT_ACCESSOR });
    fireEvent.click(screen.getByRole('button', { name: /add input/i }));
    expect(screen.getByRole('button', { name: 'Copy accessor' })).toBeDisabled();
  });

  it('states the direction into the value control for a screen reader, not only as a glyph', () => {
    setup({ number1: '' }, { noun: 'input', accessor: INPUT_ACCESSOR });
    expect(screen.getByText('value comes from')).toBeInTheDocument();
  });
});

describe('KeyValueEditor resolved values', () => {
  function withResolved(resolved?: Record<string, unknown>) {
    return render(
      <KeyValueEditor
        label="Inputs"
        shape="rows"
        noun="input"
        value={[{ key: 'attempts', value: "{{ $vars['retries'] }}" }]}
        onChange={vi.fn()}
        accessor={INPUT_ACCESSOR}
        resolvedValues={resolved}
        upstreamNames={[]}
      />,
    );
  }

  it('prints what the row actually came out as, under the expression that produced it', () => {
    withResolved({ attempts: 3 });
    expect(screen.getByText('= 3')).toBeInTheDocument();
  });

  it('says nothing at all before a run, rather than "= undefined"', () => {
    withResolved(undefined);
    expect(screen.queryByText(/^= /)).not.toBeInTheDocument();
  });

  it('says nothing for a row the last run did not carry — a row added since', () => {
    withResolved({ somethingElse: 1 });
    expect(screen.queryByText(/^= /)).not.toBeInTheDocument();
  });

  it('distinguishes a resolved null from an unreported row', () => {
    // `unset` is a declared variable with no default: the run really did hand
    // the sandbox `None`, which is a different fact from "no answer".
    withResolved({ attempts: null });
    expect(screen.getByText('= null')).toBeInTheDocument();
  });
});

describe('KeyValueEditor direct-read hint', () => {
  it('names the row that only repeats what items already carries, and offers the accessor', () => {
    render(
      <KeyValueEditor
        label="Inputs"
        shape="rows"
        noun="input"
        value={[{ key: 'number1', value: '{{ $node("webhook_trigger_12").json["number1"] }}' }]}
        onChange={vi.fn()}
        accessor={INPUT_ACCESSOR}
        directRead={(value) =>
          directReadHint(value, { id: 'webhook_trigger_12', name: 'webhook_trigger_12' })
        }
        upstreamNames={[]}
      />,
    );
    expect(screen.getByText(/runs right before this step/i)).toBeInTheDocument();
    // Offered, not applied: the row is still here and the accessor is a chip
    // you copy, not a button that rewrites two surfaces.
    expect(
      screen.getByRole('button', { name: /items\[0\]\["json"\]\["number1"\]/ }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText('Input name 1')).toHaveValue('number1');
  });

  it('stays quiet for a row reaching an earlier step — that row is the only route', () => {
    render(
      <KeyValueEditor
        label="Inputs"
        shape="rows"
        noun="input"
        value={[{ key: 'email', value: '{{ $node("fetch_user").json["email"] }}' }]}
        onChange={vi.fn()}
        accessor={INPUT_ACCESSOR}
        directRead={(value) =>
          directReadHint(value, { id: 'webhook_trigger_12', name: 'webhook_trigger_12' })
        }
        upstreamNames={[]}
      />,
    );
    expect(screen.queryByText(/runs right before this step/i)).not.toBeInTheDocument();
  });
});

describe('KeyValueEditor rows — a plain value that reads as typed', () => {
  it('says a number-looking value goes as text, and sends it typed in one click', () => {
    const { onChange } = setup(
      [{ key: 'threshold', value: '0.8' }],
      { shape: 'rows', noun: 'input', typedValues: true },
    );
    expect(screen.getByText(/Sent as the text/)).toHaveTextContent('Sent as the text "0.8".');
    fireEvent.click(screen.getByRole('button', { name: 'Send as a number' }));
    expect(onChange).toHaveBeenLastCalledWith([{ key: 'threshold', value: 0.8 }]);
  });

  it('names true/false and null in their own words', () => {
    setup({ a: 'true', b: 'null' }, { typedValues: true });
    expect(screen.getByRole('button', { name: 'Send as true/false' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Send as null' })).toBeInTheDocument();
  });

  it('stays silent on ordinary text and on editors whose values are text', () => {
    setup({ email: 'ada@example.com', version: 'v2' }, { typedValues: true });
    expect(screen.queryByText(/Sent as the text/)).not.toBeInTheDocument();
    // An HTTP header is meant to be text: no `typedValues`, no note.
    setup({ 'Content-Length': '12' }, { noun: 'header' });
    expect(screen.queryByText(/Sent as the text/)).not.toBeInTheDocument();
  });
});
