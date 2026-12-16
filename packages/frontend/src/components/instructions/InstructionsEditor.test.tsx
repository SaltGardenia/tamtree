/** The behaviour the editor promises: the raw toggle never touches the string, a
 *  lossy string opens raw with a way out, and every edit reaches the parent as
 *  markdown rather than HTML. */

import { fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';

import { InstructionsEditor } from './InstructionsEditor';

/** Mounted the way the agent form mounts it — the parent owns the string, so a
 *  test can assert on what the parent ends up holding. */
function Harness({ initial, onChange }: { initial: string; onChange?: (md: string) => void }) {
  const [value, setValue] = useState(initial);
  return (
    <>
      <InstructionsEditor
        value={value}
        onChange={(md) => {
          setValue(md);
          onChange?.(md);
        }}
      />
      <output data-testid="stored">{value}</output>
    </>
  );
}

const stored = () => screen.getByTestId('stored').textContent;
const toggle = () => screen.getByRole('button', { name: 'Raw markdown' });
/** Both editors carry the same accessible name, so this finds whichever shows. */
const field = () => screen.getByRole('textbox', { name: 'Instructions' });

describe('InstructionsEditor', () => {
  it('exposes exactly one labelled textbox, whichever editor is showing', () => {
    render(<Harness initial="plain" />);
    expect(field().tagName).toBe('DIV'); // the WYSIWYG, named and role'd
    expect(field()).toHaveAttribute('aria-multiline', 'true');

    fireEvent.click(toggle());
    expect(field().tagName).toBe('TEXTAREA');
  });

  it('opens in the visual editor for markdown it round-trips', () => {
    render(<Harness initial={'## Refunds\n\n- check the order\n- then refund'} />);
    expect(toggle()).toHaveAttribute('aria-pressed', 'false');
    expect(screen.getByRole('button', { name: 'Bold' })).toBeTruthy();
    // Parsed, not shown as source.
    expect(screen.getByRole('heading', { name: 'Refunds' })).toBeTruthy();
    expect(document.querySelector('.tiptap-instructions')?.textContent).not.toContain('##');
  });

  it('renders the placeholder only while empty', () => {
    render(<Harness initial="" />);
    expect(screen.getByText(/Describe the job in plain words/)).toBeTruthy();
  });

  it('opens raw with a notice when the visual editor would change the text', () => {
    render(<Harness initial={'This is _italic_.'} />);
    expect(toggle()).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByText(/formatting the visual editor would change/)).toBeTruthy();
    // Shown as-is, and — the invariant — not rewritten on the way in.
    expect(field()).toHaveValue('This is _italic_.');
    expect(stored()).toBe('This is _italic_.');
    expect(screen.queryByRole('button', { name: 'Bold' })).toBeNull();
  });

  it('converts only when asked, as an edit the parent sees', () => {
    const onChange = vi.fn();
    render(<Harness initial={'This is _italic_.'} onChange={onChange} />);
    expect(onChange).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Convert' }));
    expect(onChange).toHaveBeenCalledWith('This is *italic*.');
    expect(stored()).toBe('This is *italic*.');
    // Converted text is lossless, so the notice goes and the WYSIWYG opens.
    expect(screen.queryByText(/formatting the visual editor would change/)).toBeNull();
    expect(toggle()).toHaveAttribute('aria-pressed', 'false');
  });

  it('toggling to raw and back preserves the string exactly', () => {
    const source = '## Refunds\n\n- check the order\n- then refund';
    const onChange = vi.fn();
    render(<Harness initial={source} onChange={onChange} />);

    fireEvent.click(toggle());
    expect(field()).toHaveValue(source);
    fireEvent.click(toggle());

    expect(stored()).toBe(source);
    expect(onChange).not.toHaveBeenCalled();
  });

  it('edits in raw mode go straight to the parent', () => {
    render(<Harness initial={'This is _italic_.'} />);
    fireEvent.change(field(), { target: { value: 'This is _italic_ still.' } });
    expect(stored()).toBe('This is _italic_ still.');
  });

  it('clears the notice once the raw text no longer needs it — but stays put', () => {
    render(<Harness initial={'This is _italic_.'} />);
    const notice = /formatting the visual editor would change/;
    expect(screen.getByText(notice)).toBeTruthy();

    fireEvent.change(field(), { target: { value: 'This is plain now.' } });
    expect(screen.queryByText(notice)).toBeNull();
    // Fixing the text does not yank the user out of the editor they are in.
    expect(toggle()).toHaveAttribute('aria-pressed', 'true');

    fireEvent.change(field(), { target: { value: 'Back to _italic_.' } });
    expect(screen.getByText(notice)).toBeTruthy();
  });

  it('emits markdown, not html, when the visual editor is edited', () => {
    const onChange = vi.fn();
    render(<Harness initial="plain" onChange={onChange} />);

    fireEvent.click(screen.getByRole('button', { name: 'Bulleted list' }));

    expect(onChange).toHaveBeenCalled();
    const emitted = onChange.mock.calls.at(-1)![0] as string;
    expect(emitted).toBe('- plain');
    expect(emitted).not.toContain('<');
  });

  it('reflects the cursor in the toolbar', () => {
    render(<Harness initial={'## Refunds'} />);
    expect(screen.getByRole('button', { name: 'Heading' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    expect(screen.getByRole('button', { name: 'Bold' })).toHaveAttribute(
      'aria-pressed',
      'false',
    );
  });

  it('takes an outside change — a reload or Discard — without an echo', () => {
    function Outside() {
      const [value, setValue] = useState('first');
      return (
        <>
          <InstructionsEditor value={value} onChange={setValue} />
          <button type="button" onClick={() => setValue('## second')}>
            discard
          </button>
          <output data-testid="stored">{value}</output>
        </>
      );
    }
    render(<Outside />);
    fireEvent.click(screen.getByRole('button', { name: 'discard' }));

    expect(screen.getByRole('heading', { name: 'second' })).toBeTruthy();
    expect(stored()).toBe('## second');
  });

  it('shows a two-position WYSIWYG/Markdown switch that reflects and flips raw', () => {
    render(<Harness initial="plain" />);
    expect(screen.getByText('WYSIWYG')).toBeTruthy();
    expect(screen.getByText('Markdown')).toBeTruthy();
    expect(toggle()).toHaveAttribute('aria-pressed', 'false');

    fireEvent.click(toggle());
    expect(toggle()).toHaveAttribute('aria-pressed', 'true');

    fireEvent.click(toggle());
    expect(toggle()).toHaveAttribute('aria-pressed', 'false');
  });

  it('switching preserves the document, not just the toggle state', () => {
    const source = '## Refunds\n\n- check the order\n- then refund';
    render(<Harness initial={source} />);

    fireEvent.click(toggle());
    expect(field()).toHaveValue(source);
    fireEvent.click(toggle());
    expect(stored()).toBe(source);
  });

  it('offers only the agreed subset — no images, tables or link dialog', () => {
    render(<Harness initial="plain" />);
    const labels = screen
      .getAllByRole('button')
      .map((b) => b.getAttribute('aria-label'))
      .filter(Boolean);
    expect(labels).toEqual([
      'Raw markdown', // The switch — an explicit aria-label now, not just text content
      'Bold',
      'Italic',
      'Heading',
      'Subheading',
      'Bulleted list',
      'Numbered list',
      'Quote',
      'Code',
      'Code block',
      'Divider',
    ]);
  });
});
