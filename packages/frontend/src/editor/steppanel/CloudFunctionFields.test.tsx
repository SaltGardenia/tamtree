import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  CloudConnectionRow,
  type DescribeTarget,
  LambdaFunctionRow,
  missingInputs,
  useDescribeFunction,
} from './CloudFunctionFields';

vi.mock('../../lib/api/cloud-functions', () => ({
  listCloudFunctions: vi.fn(),
  describeCloudFunction: vi.fn(),
}));
vi.mock('../../lib/api/credentials', () => ({
  listCredentials: vi.fn(),
  listCredentialTypes: vi.fn(),
}));

const { describeCloudFunction, listCloudFunctions } = await import('../../lib/api/cloud-functions');
const { listCredentials, listCredentialTypes } = await import('../../lib/api/credentials');

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  vi.mocked(listCloudFunctions).mockReset();
  vi.mocked(listCredentials).mockReset();
  vi.mocked(listCredentialTypes).mockReset();
});

describe('LambdaFunctionRow', () => {
  function row(props: Partial<Parameters<typeof LambdaFunctionRow>[0]> = {}) {
    const onChange = vi.fn();
    wrap(
      <LambdaFunctionRow
        label="Function"
        region="eu-west-1"
        credentialId="cred-1"
        value=""
        onChange={onChange}
        {...props}
      />,
    );
    return { onChange };
  }
  const open = () => fireEvent.click(screen.getByRole('combobox', { name: 'Function' }));

  it('asks for a connection before it can list anything, and still takes a typed name', () => {
    const { onChange } = row({ credentialId: null });
    expect(screen.getByText(/Choose a connection above/)).toBeInTheDocument();
    expect(listCloudFunctions).not.toHaveBeenCalled();
    open();
    fireEvent.change(screen.getByLabelText('Search'), { target: { value: 'tamtree-hidden' } });
    fireEvent.click(screen.getByText('Use “tamtree-hidden”'));
    expect(onChange).toHaveBeenCalledWith('tamtree-hidden');
  });

  it('lists what the connection can reach and sets the Function on a pick', async () => {
    vi.mocked(listCloudFunctions).mockResolvedValue({
      options: [
        { value: 'tamtree-resize', label: 'tamtree-resize', description: 'python3.12 · runs up to 900 s' },
      ],
      next_cursor: null,
      error: null,
    });
    const { onChange } = row();
    expect(await screen.findByText(/Pick one this connection can see/)).toBeInTheDocument();
    open();
    fireEvent.click(screen.getByRole('option', { name: /tamtree-resize/ }));
    expect(onChange).toHaveBeenCalledWith('tamtree-resize');
    expect(listCloudFunctions).toHaveBeenCalledWith({
      credentialId: 'cred-1',
      provider: 'aws_lambda',
      region: 'eu-west-1',
      cursor: null,
    });
  });

  it('shows the function the step already calls', () => {
    row({ credentialId: null, value: 'tamtree-echo' });
    expect(screen.getByRole('combobox', { name: 'Function' })).toHaveTextContent('tamtree-echo');
  });

  it("says why it can't list, and leaves typing a name open", async () => {
    vi.mocked(listCloudFunctions).mockResolvedValue({
      options: [],
      next_cursor: null,
      error: 'AWS refused the call to the function list.',
    });
    row();
    expect(await screen.findByText(/AWS refused the call/)).toHaveTextContent(/still type a name/);
  });

  it('fetches the later pages behind the search box', async () => {
    vi.mocked(listCloudFunctions)
      .mockResolvedValueOnce({
        options: [{ value: 'a', label: 'a', description: '' }],
        next_cursor: 'p2',
        error: null,
      })
      .mockResolvedValueOnce({
        options: [{ value: 'b', label: 'b', description: '' }],
        next_cursor: null,
        error: null,
      });
    row();
    await vi.waitFor(() => expect(listCloudFunctions).toHaveBeenCalledTimes(2));
    open();
    expect(await screen.findByRole('option', { name: 'b' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'a' })).toBeInTheDocument();
  });
});

describe('CloudConnectionRow', () => {
  const TYPES = ['aws_role', 'aws_sigv4'];
  const MENU = ['aws_sigv4', 'aws_role'];

  function setup(bound: Record<string, string>) {
    vi.mocked(listCredentials).mockResolvedValue({
      items: [
        { id: 'role-1', name: 'Prod role', type: 'aws_role' },
        { id: 'keys-1', name: 'Dev keys', type: 'aws_sigv4' },
        { id: 'other', name: 'Slack', type: 'slack_api' },
      ],
    } as never);
    vi.mocked(listCredentialTypes).mockResolvedValue({
      items: [
        { type: 'aws_role', display_name: 'AWS role' },
        { type: 'aws_sigv4', display_name: 'AWS access keys' },
      ],
    } as never);
    const onChange = vi.fn();
    wrap(<CloudConnectionRow types={TYPES} menuOrder={MENU} bound={bound} onChange={onChange} />);
    return { onChange };
  }
  const open = () =>
    fireEvent.keyDown(screen.getByRole('combobox', { name: 'Connection' }), { key: 'ArrowDown' });

  it('lists both kinds in one place, keys first, each named with its kind', async () => {
    setup({});
    open();
    await waitFor(() =>
      expect(screen.getAllByRole('option').map((option) => option.textContent)).toEqual([
        'Dev keys · AWS access keys',
        'Prod role · AWS role',
        // The create paths are the list's last items.
        'New AWS access keys',
        'New AWS role',
      ]),
    );
  });

  it('sets the chosen kind and clears the other', async () => {
    const { onChange } = setup({ aws_sigv4: 'keys-1' });
    open();
    fireEvent.click(await screen.findByRole('option', { name: 'Prod role · AWS role' }));
    expect(onChange).toHaveBeenCalledWith('aws_role', 'role-1');
    expect(onChange).toHaveBeenCalledWith('aws_sigv4', null);
  });

  it('shows the connection the step uses when an older step has both, and says the other is unused', async () => {
    setup({ aws_role: 'role-1', aws_sigv4: 'keys-1' });
    expect(
      await screen.findByText(/also has AWS access keys set, which it does not use/),
    ).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: 'Connection' })).toHaveTextContent('Prod role');
  });

  /* Both create paths stay one pick away, inside the list. */
  it('offers to create either kind from the list', async () => {
    vi.mocked(listCredentials).mockResolvedValue({ items: [] } as never);
    vi.mocked(listCredentialTypes).mockResolvedValue({
      items: [
        { type: 'aws_role', display_name: 'AWS role' },
        { type: 'aws_sigv4', display_name: 'AWS access keys' },
      ],
    } as never);
    function Where() {
      const location = useLocation();
      return <p data-testid="where">{location.pathname + location.search}</p>;
    }
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/flows/f1']}>
          <Routes>
            <Route
              path="/flows/f1"
              element={<CloudConnectionRow types={TYPES} menuOrder={MENU} bound={{}} onChange={vi.fn()} />}
            />
            <Route path="*" element={<Where />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByText(/Nothing saved for this yet/)).toBeInTheDocument();
    open();
    fireEvent.click(await screen.findByRole('option', { name: 'New AWS access keys' }));
    expect(await screen.findByTestId('where')).toHaveTextContent('/credentials/new?type=aws_sigv4');
  });

  it('says the chosen connection’s state under the picker', async () => {
    setup({ aws_role: 'role-1' });
    expect(await screen.findByTestId('connection-status')).toHaveTextContent('AWS role');
  });
});

describe('missingInputs — what the function expects that Inputs does not send', () => {
  const schema = {
    type: 'object',
    properties: { topic: { type: 'string' }, voice: { type: 'string' }, seed: { type: 'integer' } },
    required: ['topic', 'voice'],
  };

  it('names the required inputs with no row', () => {
    expect(missingInputs(schema, [{ key: 'topic', value: 'x' }])).toEqual(['voice']);
  });

  it('reads every property as expected when the schema lists none as required', () => {
    expect(missingInputs({ type: 'object', properties: schema.properties }, [])).toEqual([
      'topic',
      'voice',
      'seed',
    ]);
  });

  it('says nothing about a missing or shapeless schema', () => {
    expect(missingInputs(null, [])).toEqual([]);
    expect(missingInputs({ type: 'string' }, [])).toEqual([]);
    expect(missingInputs(schema, [{ key: 'topic' }, { key: 'voice' }])).toEqual([]);
  });
});

describe('useDescribeFunction', () => {
  const shape = { type: 'object', properties: { video: { type: 'string' } } };
  const target = (over: Partial<DescribeTarget> = {}): DescribeTarget => ({
    instanceId: 'cf_1',
    provider: 'https',
    credentialId: 'cred-1',
    fn: '',
    region: null,
    values: {},
    ...over,
  });

  it('the button replaces both shapes; a run fills only an empty one', async () => {
    vi.mocked(describeCloudFunction).mockResolvedValue({
      input_schema: shape,
      output_schema: shape,
      error: null,
    });
    const onChange = vi.fn();
    const typed = { type: 'object', properties: { mine: { type: 'string' } } };
    const { result } = renderHook(() =>
      useDescribeFunction(target({ values: { output_schema: typed } }), onChange),
    );
    await act(async () => result.current.ask(false));
    expect(onChange.mock.calls).toEqual([['input_schema', shape]]);

    onChange.mockClear();
    await act(async () => result.current.ask(true));
    expect(onChange.mock.calls).toEqual([
      ['input_schema', shape],
      ['output_schema', shape],
    ]);
  });

  it('drops an answer that arrives after another step was selected', async () => {
    let answer: (value: Awaited<ReturnType<typeof describeCloudFunction>>) => void = () => {};
    vi.mocked(describeCloudFunction).mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    const onChange = vi.fn();
    const { result, rerender } = renderHook(
      ({ id }: { id: string }) => useDescribeFunction(target({ instanceId: id }), onChange),
      { initialProps: { id: 'cf_1' } },
    );
    act(() => result.current.ask(true));
    rerender({ id: 'cf_2' });
    await act(async () => answer({ input_schema: shape, output_schema: null, error: null }));
    expect(onChange).not.toHaveBeenCalled();
  });
});
