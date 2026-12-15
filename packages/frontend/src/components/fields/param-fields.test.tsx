import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { JsonControl, SelectControl } from './param-fields';
import type { ParamField } from '../../editor/types';

function renderSelect(field: ParamField, value: unknown, onChange = vi.fn()) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <SelectControl field={field} value={value} onChange={onChange} />
    </QueryClientProvider>,
  );
}

const FIELD: ParamField = { name: 'body', label: 'Body', type: 'json', default: {} };

function renderControl(value: unknown, onChange = vi.fn()) {
  const utils = render(<JsonControl field={FIELD} value={value} onChange={onChange} />);
  const textarea = () => utils.container.querySelector('textarea') as HTMLTextAreaElement;
  return { ...utils, onChange, textarea };
}

describe('SelectControl empty option values', () => {
  it('shows the default label instead of the placeholder when value is empty', () => {
    const field: ParamField = {
      name: 'model_tier',
      label: 'Model tier',
      type: 'options',
      options: [
        { value: '', label: 'Default' },
        { value: 'fast', label: 'Fast' },
      ],
    };
    renderSelect(field, '');
    expect(screen.getByRole('combobox', { name: 'Model tier' })).toHaveTextContent('Default');
  });
});

describe('JsonControl', () => {
  it('resyncs from a value-prop change while unfocused', () => {
    const { rerender, textarea } = renderControl({ a: 1 });
    expect(textarea().value).toBe(JSON.stringify({ a: 1 }, null, 2));

    rerender(<JsonControl field={FIELD} value={{ b: 2 }} onChange={vi.fn()} />);
    expect(textarea().value).toBe(JSON.stringify({ b: 2 }, null, 2));
  });

  it('does not clobber an in-progress edit when the value prop changes underneath it', () => {
    const { rerender, textarea } = renderControl({ a: 1 });
    fireEvent.focus(textarea());
    fireEvent.change(textarea(), { target: { value: '{"a": 1, "mid-edit"' } });

    // A Save round-trip (or undo, or a Composer edit) rewrites the prop while
    // the textarea is still focused — the user's in-progress text must survive.
    rerender(<JsonControl field={FIELD} value={{ a: 1, committed: true }} onChange={vi.fn()} />);
    expect(textarea().value).toBe('{"a": 1, "mid-edit"');
  });

  it('commits on a keystroke that parses as valid JSON, without waiting for blur', () => {
    const { onChange, textarea } = renderControl({});
    fireEvent.focus(textarea());
    fireEvent.change(textarea(), { target: { value: '{"a":1}' } });
    expect(onChange).toHaveBeenCalledWith({ a: 1 });
  });

  it('does not commit invalid JSON while typing, and shows the hint', () => {
    const { onChange, textarea } = renderControl({});
    fireEvent.focus(textarea());
    fireEvent.change(textarea(), { target: { value: '{"a":' } });
    expect(onChange).not.toHaveBeenCalled();
    expect(screen.getByText(/not valid json yet/i)).toBeInTheDocument();
  });

  it('falls back to committing the raw string on blur when still invalid', () => {
    const { onChange, textarea } = renderControl({});
    fireEvent.focus(textarea());
    fireEvent.change(textarea(), { target: { value: '{{ steps.lookup.body }}' } });
    expect(onChange).not.toHaveBeenCalled();
    fireEvent.blur(textarea());
    expect(onChange).toHaveBeenCalledWith('{{ steps.lookup.body }}');
  });

  it('shows no hint for a stored expression value that is not JSON, while unfocused', () => {
    renderControl('{{ steps.lookup.body }}');
    expect(screen.queryByText(/not valid json yet/i)).not.toBeInTheDocument();
  });
});
