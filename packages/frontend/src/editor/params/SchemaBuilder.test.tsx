import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { SchemaBuilder } from './SchemaBuilder';

function setup(value: unknown = null) {
  const onChange = vi.fn();
  const utils = render(
    <SchemaBuilder label="Fields this trigger sends" value={value} onChange={onChange} />,
  );
  return { ...utils, onChange };
}

const CUSTOMER = {
  type: 'object',
  properties: { email: { type: 'string', examples: ['ada@example.com'] } },
  required: ['email'],
};

/** Radix menus open on pointerdown in this test environment, not click — see
 *  `filter-chip.test.tsx` / `RunsPage.test.tsx` for the same pattern. */
function openMenu(triggerName: string) {
  fireEvent.pointerDown(screen.getByRole('button', { name: triggerName }), {
    button: 0,
    pointerType: 'mouse',
  });
}

function chooseType(fieldLabel: string, typeLabel: string) {
  openMenu(`Type of ${fieldLabel}`);
  fireEvent.click(screen.getByRole('menuitem', { name: new RegExp(`^${typeLabel}`) }));
}

function toggleAlwaysSent(fieldLabel: string) {
  openMenu(`More actions for ${fieldLabel}`);
  fireEvent.click(screen.getByRole('menuitemcheckbox', { name: 'Always sent' }));
}

function removeField(fieldLabel: string) {
  openMenu(`More actions for ${fieldLabel}`);
  fireEvent.click(screen.getByRole('menuitem', { name: 'Remove' }));
}

function duplicateField(fieldLabel: string) {
  openMenu(`More actions for ${fieldLabel}`);
  fireEvent.click(screen.getByRole('menuitem', { name: 'Duplicate' }));
}

function addNestedField(fieldLabel: string) {
  openMenu(`More actions for ${fieldLabel}`);
  fireEvent.click(screen.getByRole('menuitem', { name: 'Add nested field' }));
}

describe('SchemaBuilder field cards', () => {
  it('renders a saved schema as typed rows, not JSON', () => {
    setup(CUSTOMER);
    expect(screen.getByLabelText('Field name email')).toHaveValue('email');
    /* The type is named by a `Tooltip`, not a native `title` — same reason
       this file already gives for the run affordance: a `title=` does not
       exist on a tablet, and cannot be styled or reviewed. */
    fireEvent.focus(screen.getByRole('button', { name: 'Type of email' }));
    expect(screen.getByRole('tooltip')).toHaveTextContent('Text');
    expect(screen.getByLabelText('Example for email')).toHaveValue('ada@example.com');
    // Required renders as a tag at rest, not a checkbox under the thumb.
    expect(screen.getByText('always')).toBeInTheDocument();
  });

  it('hides the "always" tag for a field that isn’t marked always sent', () => {
    setup({ type: 'object', properties: { nickname: { type: 'string' } } });
    expect(screen.queryByText('always')).not.toBeInTheDocument();
  });

  it('saves a schema built from rows', () => {
    const { onChange } = setup(null);
    fireEvent.click(screen.getByRole('button', { name: '+ Add field' }));
    fireEvent.change(screen.getByLabelText(/^Field name/), { target: { value: 'topic' } });

    expect(onChange).toHaveBeenLastCalledWith({
      type: 'object',
      properties: { topic: { type: 'string' } },
    });
  });

  it('carries the type, the example and the always-sent tick into the schema', () => {
    const { onChange } = setup(null);
    fireEvent.click(screen.getByRole('button', { name: '+ Add field' }));
    fireEvent.change(screen.getByLabelText(/^Field name/), { target: { value: 'seats' } });
    chooseType('seats', 'Whole number');
    fireEvent.change(screen.getByLabelText('Example for seats'), { target: { value: '3' } });
    toggleAlwaysSent('seats');

    expect(onChange).toHaveBeenLastCalledWith({
      type: 'object',
      properties: { seats: { type: 'integer', examples: [3] } },
      required: ['seats'],
    });
  });

  it('opens the type picker showing every type\'s human label and its JSON name', () => {
    setup({ type: 'object', properties: { ok: { type: 'string' } } });
    openMenu('Type of ok');
    const list = screen.getByRole('menu');
    expect(within(list).getByText('Whole number')).toBeInTheDocument();
    expect(within(list).getByText('integer')).toBeInTheDocument();
    expect(within(list).getByText('Group')).toBeInTheDocument();
    expect(within(list).getByText('object')).toBeInTheDocument();
  });

  it('removes a field from its ⋯ menu', () => {
    const { onChange } = setup(CUSTOMER);
    removeField('email');
    expect(onChange).toHaveBeenLastCalledWith(undefined);
  });

  it('duplicates a field, naming the copy so it doesn’t collide', () => {
    setup(CUSTOMER);
    duplicateField('email');
    const names = screen.getAllByLabelText(/^Field name/).map((el) => (el as HTMLInputElement).value);
    expect(names).toEqual(['email', 'email copy']);
  });

  it('keeps the JSON view as a synced escape hatch', () => {
    const { onChange } = setup(CUSTOMER);

    fireEvent.click(screen.getByRole('button', { name: 'JSON' }));
    const box = screen.getByLabelText('Schema as JSON');
    expect(box).toHaveValue(JSON.stringify(CUSTOMER, null, 2));

    fireEvent.change(box, {
      target: { value: '{"type":"object","properties":{"ticket":{"type":"string"}}}' },
    });
    expect(onChange).toHaveBeenLastCalledWith({
      type: 'object',
      properties: { ticket: { type: 'string' } },
    });
  });

  it('names a duplicate rather than saving two fields under one key', () => {
    setup(CUSTOMER);
    fireEvent.click(screen.getByRole('button', { name: '+ Add field' }));
    fireEvent.change(screen.getAllByLabelText(/^Field name/)[1], { target: { value: 'email' } });
    // Both rows are flagged — the clash is between them, not on one of them.
    expect(screen.getAllByText('Two fields can’t share a name.')).toHaveLength(2);
  });
});

describe('collapsed groups', () => {
  const NESTED = {
    type: 'object',
    properties: {
      config: {
        type: 'object',
        properties: {
          model: { type: 'string', examples: ['claude-sonnet'] },
          max_tokens: { type: 'integer', examples: [2000] },
        },
      },
    },
  };

  it('collapses a group loaded from a schema, showing a field summary instead of its children', () => {
    setup(NESTED);
    expect(screen.queryByLabelText('Field name config › model')).not.toBeInTheDocument();
    expect(screen.getByText('2 fields · model, max_tokens')).toBeInTheDocument();
  });

  it('expands on tapping the chevron, and the summary gives way to the children', () => {
    setup(NESTED);
    fireEvent.click(screen.getByRole('button', { name: 'Expand config' }));
    expect(screen.getByLabelText('Field name config › model')).toBeInTheDocument();
    expect(screen.queryByText('2 fields · model, max_tokens')).not.toBeInTheDocument();
  });

  it('starts a freshly added nested field expanded — adding it is why you added it', () => {
    setup({ type: 'object', properties: { customer: { type: 'object' } } });
    addNestedField('customer');
    expect(screen.getByLabelText(/^Field name customer ›/)).toBeInTheDocument();
  });

  it('nests an object field, adding it through the ⋯ menu', () => {
    const { onChange } = setup({ type: 'object', properties: { customer: { type: 'object' } } });
    addNestedField('customer');
    fireEvent.change(screen.getByLabelText(/^Field name customer ›/), {
      target: { value: 'name' },
    });

    expect(onChange).toHaveBeenLastCalledWith({
      type: 'object',
      properties: { customer: { type: 'object', properties: { name: { type: 'string' } } } },
    });
  });

  it('describes the fields of each item of an array', () => {
    const { onChange } = setup({ type: 'object', properties: { lines: { type: 'array' } } });
    addNestedField('lines');
    fireEvent.change(screen.getByLabelText(/^Field name lines ›/), { target: { value: 'sku' } });

    expect(onChange).toHaveBeenLastCalledWith({
      type: 'object',
      properties: {
        lines: { type: 'array', items: { type: 'object', properties: { sku: { type: 'string' } } } },
      },
    });
  });

  it('offers the array-flavoured add-field label once expanded', () => {
    setup({ type: 'object', properties: { lines: { type: 'array' } } });
    fireEvent.click(screen.getByRole('button', { name: 'Expand lines' }));
    expect(screen.getByRole('button', { name: '+ Add field to each item' })).toBeInTheDocument();
  });

  it('names the object-flavoured add-field button after the field', () => {
    setup({ type: 'object', properties: { config: { type: 'object' } } });
    fireEvent.click(screen.getByRole('button', { name: 'Expand config' }));
    expect(screen.getByRole('button', { name: '+ Add field inside config' })).toBeInTheDocument();
  });

  it('caps indentation at depth 2 and shows a breadcrumb past it', () => {
    // a → b → c → d: d lands at depth 3, past the cap, so its card carries a
    // breadcrumb instead of a fourth level of indent.
    setup({
      type: 'object',
      properties: {
        a: {
          type: 'object',
          properties: {
            b: {
              type: 'object',
              properties: {
                c: { type: 'object', properties: { d: { type: 'string' } } },
              },
            },
          },
        },
      },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Expand a' }));
    fireEvent.click(screen.getByRole('button', { name: 'Expand a › b' }));
    fireEvent.click(screen.getByRole('button', { name: 'Expand a › b › c' }));
    expect(screen.getByText('a › b › c ›')).toBeInTheDocument();
  });
});

describe('generate from sample', () => {
  // Zero rows: the paste box is the empty state itself, no toggle to
  // click first.
  function paste(text: string) {
    fireEvent.change(screen.getByLabelText('Sample payload'), { target: { value: text } });
  }

  it('turns a pasted payload into reviewable rows', () => {
    const { onChange } = setup(null);
    paste('{"email": "ada@example.com", "nickname": null, "seats": 3}');
    fireEvent.click(screen.getByRole('button', { name: 'Use these fields' }));

    // The null survives as an untyped field, and nothing is marked required.
    expect(onChange).toHaveBeenLastCalledWith({
      type: 'object',
      properties: {
        email: { type: 'string', examples: ['ada@example.com'] },
        nickname: {},
        seats: { type: 'integer', examples: [3] },
      },
    });
    expect(screen.queryByText('always')).not.toBeInTheDocument();
  });

  it('will not import something that is not a payload', () => {
    setup(null);
    paste('"just a string"');
    expect(screen.getByRole('button', { name: 'Use these fields' })).toBeDisabled();
    expect(screen.getByText(/Paste one JSON object/)).toBeInTheDocument();
  });

  it('says so while the sample is half-pasted rather than silently refusing', () => {
    setup(null);
    paste('{"email":');
    expect(screen.getByText('This isn’t valid JSON yet.')).toBeInTheDocument();
  });

  it('takes the first element of a pasted list of items', () => {
    const { onChange } = setup(null);
    paste('[{"id": 1}, {"id": 2}]');
    fireEvent.click(screen.getByRole('button', { name: 'Use these fields' }));
    expect(onChange).toHaveBeenLastCalledWith({
      type: 'object',
      properties: { id: { type: 'integer', examples: [1] } },
    });
  });
});

describe('sample import review', () => {
  // Generate-from-sample used to call `commit(generated)` straight away,
  // silently replacing every row already on the schema. With existing rows in
  // place, a parsed sample now stops at a review step instead.
  function pasteOverExisting(text: string) {
    fireEvent.click(screen.getByRole('button', { name: 'Generate from sample' }));
    fireEvent.change(screen.getByLabelText('Sample payload'), { target: { value: text } });
    fireEvent.click(screen.getByRole('button', { name: 'Use these fields' }));
  }

  it('does not touch existing rows until Replace or Merge is chosen', () => {
    const { onChange } = setup(CUSTOMER);
    pasteOverExisting('{"email": "new@example.com", "seats": 3}');

    expect(onChange).not.toHaveBeenCalled();
    expect(screen.getByLabelText('Field name email')).toHaveValue('email');
    expect(screen.getByRole('button', { name: 'Replace all 1' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Add the 1 new one' })).toBeInTheDocument();
  });

  it('Replace swaps every row for the sample', () => {
    const { onChange } = setup(CUSTOMER);
    pasteOverExisting('{"ticket": "T-1"}');
    fireEvent.click(screen.getByRole('button', { name: 'Replace all 1' }));

    expect(onChange).toHaveBeenLastCalledWith({
      type: 'object',
      properties: { ticket: { type: 'string', examples: ['T-1'] } },
    });
    expect(screen.queryByLabelText('Field name email')).not.toBeInTheDocument();
  });

  it('Merge keeps the existing row exactly and appends only the new one', () => {
    const { onChange } = setup(CUSTOMER);
    pasteOverExisting('{"email": "ignored@example.com", "seats": 3}');
    fireEvent.click(screen.getByRole('button', { name: 'Add the 1 new one' }));

    expect(onChange).toHaveBeenLastCalledWith({
      type: 'object',
      properties: {
        email: { type: 'string', examples: ['ada@example.com'] },
        seats: { type: 'integer', examples: [3] },
      },
      required: ['email'],
    });
  });

  it('disables Merge when the sample has nothing new to add', () => {
    setup(CUSTOMER);
    pasteOverExisting('{"email": "ignored@example.com"}');
    expect(screen.getByRole('button', { name: 'No new fields to add' })).toBeDisabled();
  });
});

describe('external edits', () => {
  it('resyncs when the value changes underneath the panel', () => {
    const { rerender } = setup(CUSTOMER);
    rerender(
      <SchemaBuilder
        label="Fields this trigger sends"
        value={{ type: 'object', properties: { ticket: { type: 'string' } } }}
        onChange={vi.fn()}
      />,
    );
    expect(screen.getByLabelText('Field name ticket')).toBeInTheDocument();
    expect(screen.queryByLabelText('Field name email')).not.toBeInTheDocument();
  });

  it('counts nested fields too, so a long schema is legible at a glance', () => {
    setup({
      type: 'object',
      properties: {
        a: { type: 'string' },
        b: { type: 'object', properties: { c: { type: 'string' } } },
      },
    });
    expect(screen.getByText('3')).toBeInTheDocument();
    expect(screen.getByText('fields · 1 group')).toBeInTheDocument();
  });
});

describe('reorder without drag', () => {
  it('moves a field up, and the schema keeps that order', () => {
    const { onChange } = setup({
      type: 'object',
      properties: { a: { type: 'string' }, b: { type: 'string' } },
    });
    openMenu('More actions for b');
    fireEvent.click(screen.getByRole('menuitem', { name: 'Move up' }));

    const names = screen.getAllByLabelText(/^Field name/).map((el) => (el as HTMLInputElement).value);
    expect(names).toEqual(['b', 'a']);
    expect(onChange).toHaveBeenLastCalledWith({
      type: 'object',
      properties: { b: { type: 'string' }, a: { type: 'string' } },
    });
  });

  it('disables Move up on the first row', () => {
    setup({
      type: 'object',
      properties: { a: { type: 'string' }, b: { type: 'string' } },
    });
    openMenu('More actions for a');
    expect(screen.getByRole('menuitem', { name: 'Move up' })).toHaveAttribute(
      'aria-disabled',
      'true',
    );
  });

  it('disables Move down on the last row', () => {
    setup({
      type: 'object',
      properties: { a: { type: 'string' }, b: { type: 'string' } },
    });
    openMenu('More actions for b');
    expect(screen.getByRole('menuitem', { name: 'Move down' })).toHaveAttribute(
      'aria-disabled',
      'true',
    );
  });
});

describe('header count and JSON status', () => {
  it('shows fields and groups beside the label instead of a trailing count', () => {
    setup({
      type: 'object',
      properties: {
        a: { type: 'string' },
        b: { type: 'object', properties: { c: { type: 'string' } } },
      },
    });
    expect(screen.getByText('3')).toBeInTheDocument();
    expect(screen.getByText('fields · 1 group')).toBeInTheDocument();
  });

  it('says nothing is described when there are no fields', () => {
    setup(null);
    expect(screen.queryByText(/^\d+ fields?/)).not.toBeInTheDocument();
  });

  it('reports the JSON view as valid, with a byte and field count', () => {
    setup(CUSTOMER);
    fireEvent.click(screen.getByRole('button', { name: 'JSON' }));
    expect(screen.getByText(/^Valid · \d+ bytes · 1 field$/)).toBeInTheDocument();
  });

  it('reports a parse problem instead of the valid status', () => {
    setup(CUSTOMER);
    fireEvent.click(screen.getByRole('button', { name: 'JSON' }));
    fireEvent.change(screen.getByLabelText('Schema as JSON'), { target: { value: '{not json' } });
    expect(
      screen.getByText('Not valid JSON yet — the fields view still has your last saved schema.'),
    ).toBeInTheDocument();
  });
});

describe('field descriptions', () => {
  it('adds a description through the ⋯ menu and saves it on the field', () => {
    const { onChange } = setup(CUSTOMER);
    openMenu('More actions for email');
    fireEvent.click(screen.getByRole('menuitem', { name: 'Add description' }));

    const description = screen.getByLabelText('Description for email');
    expect(description).toBeInTheDocument();
    fireEvent.change(description, { target: { value: 'The customer’s login address' } });

    expect(onChange).toHaveBeenLastCalledWith({
      type: 'object',
      properties: {
        email: {
          type: 'string',
          description: 'The customer’s login address',
          examples: ['ada@example.com'],
        },
      },
      required: ['email'],
    });
  });

  it('shows a saved description without needing the menu', () => {
    setup({
      type: 'object',
      properties: { email: { type: 'string', description: 'Login address' } },
    });
    expect(screen.getByLabelText('Description for email')).toHaveValue('Login address');
  });

  it('removes a description through the ⋯ menu', () => {
    const { onChange } = setup({
      type: 'object',
      properties: { email: { type: 'string', description: 'Login address' } },
    });
    openMenu('More actions for email');
    fireEvent.click(screen.getByRole('menuitem', { name: 'Remove description' }));

    expect(screen.queryByLabelText('Description for email')).not.toBeInTheDocument();
    expect(onChange).toHaveBeenLastCalledWith({
      type: 'object',
      properties: { email: { type: 'string' } },
    });
  });
});
