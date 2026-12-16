import { fireEvent, render, screen } from '@testing-library/react';
import { useRef } from 'react';
import { describe, expect, it, vi } from 'vitest';

import { CodeEditor, type CodeEditorHandle } from './CodeEditor';
import { FIELD_DRAG_MIME } from '../insertpicker/catalog';

describe('CodeEditor', () => {
  it('renders a CodeMirror editor showing the initial value', () => {
    render(<CodeEditor language="python" value="x = 1" onChange={vi.fn()} />);
    const host = screen.getByTestId('code-editor');
    expect(host.querySelector('.cm-editor')).not.toBeNull();
    expect(host.textContent).toContain('x = 1');
  });

  it('syncs an external value change into the document and reports it via onChange', () => {
    const onChange = vi.fn();
    const { rerender } = render(
      <CodeEditor language="python" value="x = 1" onChange={onChange} />,
    );
    rerender(<CodeEditor language="python" value="x = 2" onChange={onChange} />);
    expect(screen.getByTestId('code-editor').textContent).toContain('x = 2');
    // The doc change flows back through the update listener (the same path a
    // keystroke takes) — the round-trip the ParamPanel relies on.
    expect(onChange).toHaveBeenCalledWith('x = 2');
  });

  it('swaps the language extension without losing the document', () => {
    const { rerender } = render(
      <CodeEditor language="python" value="const a = 1" onChange={vi.fn()} />,
    );
    rerender(<CodeEditor language="javascript" value="const a = 1" onChange={vi.fn()} />);
    expect(screen.getByTestId('code-editor').textContent).toContain('const a = 1');
  });

  it('renders read-only when asked', () => {
    render(<CodeEditor language="python" value="x = 1" onChange={vi.fn()} readOnly />);
    const content = screen.getByTestId('code-editor').querySelector('.cm-content');
    expect(content?.getAttribute('contenteditable')).toBe('false');
  });
});

/** The drop side of drag-and-drop (design spec). */
describe('CodeEditor — field drop', () => {
  const fieldDrag = { types: [FIELD_DRAG_MIME], getData: () => 'trigger::email' };

  it('shows the drop overlay only while a field drag is over it, and only for a field drag', () => {
    render(<CodeEditor language="python" value="" onChange={vi.fn()} />);
    const host = screen.getByTestId('code-editor');
    expect(screen.queryByTestId('code-editor-drop-overlay')).toBeNull();

    fireEvent.dragEnter(host, { dataTransfer: { types: ['text/plain'], getData: () => 'hello' } });
    expect(screen.queryByTestId('code-editor-drop-overlay')).toBeNull();

    fireEvent.dragEnter(host, { dataTransfer: fieldDrag });
    expect(screen.getByTestId('code-editor-drop-overlay')).toBeInTheDocument();

    fireEvent.dragLeave(host, { dataTransfer: fieldDrag, relatedTarget: document.body });
    expect(screen.queryByTestId('code-editor-drop-overlay')).toBeNull();
  });

  it('calls onFieldDrop with the dragged key and a resolved position, and hides the overlay', () => {
    const onFieldDrop = vi.fn();
    render(<CodeEditor language="python" value="x = 1" onChange={vi.fn()} onFieldDrop={onFieldDrop} />);
    const host = screen.getByTestId('code-editor');
    fireEvent.dragEnter(host, { dataTransfer: fieldDrag });
    fireEvent.drop(host, { dataTransfer: fieldDrag, clientX: 10, clientY: 10 });
    expect(onFieldDrop).toHaveBeenCalledTimes(1);
    const args = onFieldDrop.mock.calls[0][0];
    expect(args.key).toBe('trigger::email');
    expect(typeof args.pos).toBe('number');
    expect(screen.queryByTestId('code-editor-drop-overlay')).toBeNull();
  });

  it('a drag with no FIELD_DRAG_MIME payload is left alone — no overlay, no onFieldDrop', () => {
    const onFieldDrop = vi.fn();
    render(<CodeEditor language="python" value="" onChange={vi.fn()} onFieldDrop={onFieldDrop} />);
    const host = screen.getByTestId('code-editor');
    const textDrag = { types: ['text/plain'], getData: () => 'hello' };
    fireEvent.dragEnter(host, { dataTransfer: textDrag });
    fireEvent.drop(host, { dataTransfer: textDrag });
    expect(onFieldDrop).not.toHaveBeenCalled();
    expect(screen.queryByTestId('code-editor-drop-overlay')).toBeNull();
  });

  it('insertAt splices at the given position, not the caret — deterministic, no posAtCoords involved', () => {
    function Harness() {
      const handle = useRef<CodeEditorHandle | null>(null);
      return (
        <>
          <button onClick={() => handle.current?.insertAt(2, 'Y')}>insert</button>
          <CodeEditor language="python" value="abcdef" onChange={() => {}} handleRef={handle} />
        </>
      );
    }
    render(<Harness />);
    fireEvent.click(screen.getByText('insert'));
    expect(screen.getByTestId('code-editor').textContent).toContain('abYcdef');
  });
});

/** The failing-line marker (`error-line.ts`) and the handle that goes to it. */
describe('CodeEditor — failing line', () => {
  const CODE = 'a = 1\nb = a["k"]\nc = 3';
  const marked = () =>
    Array.from(screen.getByTestId('code-editor').querySelectorAll('.cm-line.cm-errorLine')).map(
      (line) => line.textContent,
    );

  it('paints the line it is given', () => {
    render(<CodeEditor language="python" value={CODE} onChange={vi.fn()} errorMarker={{ line: 2 }} />);
    expect(marked()).toEqual(['b = a["k"]']);
  });

  it('clears on the first edit — after a change, line 2 may not be the line that broke', () => {
    function Harness() {
      const handle = useRef<CodeEditorHandle | null>(null);
      return (
        <>
          <button onClick={() => handle.current?.insertAt(0, '# ')}>edit</button>
          <CodeEditor
            language="python"
            value={CODE}
            onChange={() => {}}
            handleRef={handle}
            errorMarker={{ line: 2 }}
          />
        </>
      );
    }
    render(<Harness />);
    expect(marked()).toHaveLength(1);
    fireEvent.click(screen.getByText('edit'));
    expect(marked()).toEqual([]);
  });

  it('marks again on a fresh report, even of the same line', () => {
    const { rerender } = render(
      <CodeEditor language="python" value={CODE} onChange={vi.fn()} errorMarker={{ line: 2 }} />,
    );
    rerender(<CodeEditor language="python" value={CODE} onChange={vi.fn()} errorMarker={null} />);
    expect(marked()).toEqual([]);
    rerender(
      <CodeEditor language="python" value={CODE} onChange={vi.fn()} errorMarker={{ line: 2 }} />,
    );
    expect(marked()).toEqual(['b = a["k"]']);
  });

  it('paints nothing for a line the doc does not have', () => {
    render(<CodeEditor language="python" value={CODE} onChange={vi.fn()} errorMarker={{ line: 99 }} />);
    expect(marked()).toEqual([]);
  });

  it('revealLine puts the caret at the start of that line', () => {
    const onCaret = vi.fn();
    function Harness() {
      const handle = useRef<CodeEditorHandle | null>(null);
      return (
        <>
          <button onClick={() => handle.current?.revealLine(3)}>go</button>
          <button onClick={() => handle.current?.revealLine(40)}>past the end</button>
          <CodeEditor
            language="python"
            value={CODE}
            onChange={() => {}}
            onCaret={onCaret}
            handleRef={handle}
          />
        </>
      );
    }
    render(<Harness />);
    fireEvent.click(screen.getByText('go'));
    expect(onCaret).toHaveBeenLastCalledWith({ line: 3, col: 1 });
    onCaret.mockClear();
    fireEvent.click(screen.getByText('past the end'));
    expect(onCaret).not.toHaveBeenCalled();
  });
});
