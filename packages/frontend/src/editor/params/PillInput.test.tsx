import { render } from '@testing-library/react';
import { createRef } from 'react';
import { describe, expect, it, vi } from 'vitest';

import { PillInput, type PillInputHandle } from './PillInput';
import { stepSource, type RefLookup } from './pill-types';

const REF = '{{ $node("n1").json["email_body"] }}';

function textbox(container: HTMLElement): HTMLElement {
  return container.querySelector('[role="textbox"]') as HTMLElement;
}

/** A resolved reference chip's visible label — the field alone, as
 *  `reference-chips.ts` draws it in the code editor. `textContent` on the pill
 *  itself would also pick up the `×` button's glyph, which is chrome, not
 *  label. */
function chipLabel(pill: Element | null | undefined): string | undefined {
  return pill?.querySelector('.truncate')?.textContent ?? undefined;
}

describe('PillInput rendering', () => {
  it('1. renders pills and text from a mixed value', () => {
    const { container } = render(
      <PillInput
        value={`Summarize ${REF} now`}
        onChange={() => {}}
        ariaLabel="Prompt"
        nodeNames={{ n1: 'Manual Trigger' }}
      />,
    );
    const box = textbox(container);
    const pill = box.querySelector('[data-kind="ref"]') as HTMLElement;
    // The field alone, with the step carried as the chip's hue and in its
    // title — the code editor's chip anatomy, on a param field.
    expect(chipLabel(pill)).toBe('email_body');
    expect(pill.getAttribute('title')).toContain('Manual Trigger');
    expect(pill.getAttribute('data-raw')).toBe(REF);
    expect(box.textContent).toBe('Summarize email_body× now');
  });

  it('1b. unknown nodeId renders a warning pill showing the raw id', () => {
    const { container } = render(
      <PillInput value={REF} onChange={() => {}} ariaLabel="Prompt" nodeNames={{}} />,
    );
    const pill = textbox(container).querySelector('[data-kind="ref"]') as HTMLElement;
    // Unknown step keeps the *long* label: a pill that cannot be resolved has
    // to say which step and field it was looking for.
    expect(pill.textContent).toBe('n1 · email_body');
    expect(pill.className).toContain('warn');
    expect(pill.title).toContain('Unknown step');
  });

  it('2. expr segments render as ƒx chips with the full raw in title', () => {
    const raw = '{{ $json["x"] + 1 }}';
    const { container } = render(
      <PillInput value={raw} onChange={() => {}} ariaLabel="Prompt" nodeNames={{}} />,
    );
    const chip = textbox(container).querySelector('[data-kind="expr"]') as HTMLElement;
    expect(chip.textContent).toBe('ƒx $json["x"] + 1');
    expect(chip.title).toContain(raw);
    expect(chip.title).toContain('Double-click to edit');
  });

  it('never sets innerHTML — a field name with markup renders as text', () => {
    const raw = '{{ $node("n1").json["<img src=x onerror=alert(1)>"] }}';
    const { container } = render(
      <PillInput value={raw} onChange={() => {}} ariaLabel="Prompt" nodeNames={{ n1: 'Step' }} />,
    );
    const box = textbox(container);
    expect(box.querySelector('img')).toBeNull();
    expect(box.textContent).toContain('<img src=x onerror=alert(1)>');
  });
});

describe('PillInput controlled sync', () => {
  it('3. external value change rebuilds; identical value does not', () => {
    const { container, rerender } = render(
      <PillInput value="alpha" onChange={() => {}} ariaLabel="Prompt" nodeNames={{}} />,
    );
    const box = textbox(container);
    const firstNode = box.firstChild;
    // identical value → same DOM nodes, no rebuild
    rerender(<PillInput value="alpha" onChange={() => {}} ariaLabel="Prompt" nodeNames={{}} />);
    expect(box.firstChild).toBe(firstNode);
    // different value → rebuilt
    rerender(<PillInput value="beta" onChange={() => {}} ariaLabel="Prompt" nodeNames={{}} />);
    expect(box.firstChild).not.toBe(firstNode);
    expect(box.textContent).toBe('beta');
  });

  it('7. a step rename updates the label without firing onChange', () => {
    const onChange = vi.fn();
    const { container, rerender } = render(
      <PillInput value={REF} onChange={onChange} ariaLabel="Prompt" nodeNames={{ n1: 'Old Name' }} />,
    );
    const box = textbox(container);
    expect(chipLabel(box.querySelector('[data-kind="ref"]'))).toBe('email_body');
    expect(box.querySelector('[data-kind="ref"]')?.getAttribute('title')).toContain('Old Name');
    rerender(
      <PillInput value={REF} onChange={onChange} ariaLabel="Prompt" nodeNames={{ n1: 'New Name' }} />,
    );
    const pill = box.querySelector('[data-kind="ref"]') as HTMLElement;
    expect(pill.getAttribute('title')).toContain('New Name');
    expect(pill.getAttribute('data-raw')).toBe(REF); // raw untouched
    expect(onChange).not.toHaveBeenCalled();
  });
});

describe('PillInput imperative + input constraints', () => {
  it('4. insertRef appends the canonical raw and fires onChange character-exact', () => {
    const onChange = vi.fn();
    const ref = createRef<PillInputHandle>();
    render(
      <PillInput ref={ref} value="Hi " onChange={onChange} ariaLabel="Prompt" nodeNames={{ n1: 'Manual Trigger' }} />,
    );
    ref.current!.insertRef(stepSource('n1'), '["email_body"]');
    expect(onChange).toHaveBeenCalledTimes(1);
    // no automatic surrounding spaces (invariant)
    expect(onChange).toHaveBeenCalledWith('Hi {{ $node("n1").json["email_body"] }}');
  });

  it('replaces a box holding only spaces, so a lone reference keeps its type', () => {
    const onChange = vi.fn();
    const ref = createRef<PillInputHandle>();
    render(
      <PillInput ref={ref} value="  " onChange={onChange} ariaLabel="Prompt" nodeNames={{ n1: 'Manual Trigger' }} />,
    );
    ref.current!.insertRef(stepSource('n1'), '["order_id"]');
    expect(onChange).toHaveBeenCalledWith('{{ $node("n1").json["order_id"] }}');
  });

  it('5. paste strips to plain text (preventDefault + reads text/plain)', () => {
    const { container } = render(
      <PillInput value="" onChange={() => {}} ariaLabel="Prompt" nodeNames={{}} />,
    );
    const box = textbox(container);
    const getData = vi.fn().mockReturnValue('pasted');
    const event = new Event('paste', { bubbles: true, cancelable: true });
    Object.defineProperty(event, 'clipboardData', { value: { getData } });
    box.dispatchEvent(event);
    expect(event.defaultPrevented).toBe(true);
    expect(getData).toHaveBeenCalledWith('text/plain');
  });

  it('6. beforeinput formatBold is prevented; insertText is allowed', () => {
    const { container } = render(
      <PillInput value="" onChange={() => {}} ariaLabel="Prompt" nodeNames={{}} />,
    );
    const box = textbox(container);
    const bold = new InputEvent('beforeinput', { bubbles: true, cancelable: true, inputType: 'formatBold' });
    box.dispatchEvent(bold);
    expect(bold.defaultPrevented).toBe(true);

    const type = new InputEvent('beforeinput', { bubbles: true, cancelable: true, inputType: 'insertText' });
    box.dispatchEvent(type);
    expect(type.defaultPrevented).toBe(false);
  });

  it('6b. single-line blocks Enter/paragraph; multiline allows it', () => {
    const single = render(
      <PillInput value="" onChange={() => {}} ariaLabel="Prompt" nodeNames={{}} />,
    );
    const singleBox = textbox(single.container);
    const p1 = new InputEvent('beforeinput', { bubbles: true, cancelable: true, inputType: 'insertParagraph' });
    singleBox.dispatchEvent(p1);
    expect(p1.defaultPrevented).toBe(true);

    const multi = render(
      <PillInput value="" onChange={() => {}} ariaLabel="Prompt" nodeNames={{}} multiline />,
    );
    const multiBox = textbox(multi.container);
    const p2 = new InputEvent('beforeinput', { bubbles: true, cancelable: true, inputType: 'insertParagraph' });
    multiBox.dispatchEvent(p2);
    expect(p2.defaultPrevented).toBe(false);
  });
});

describe('typed pills', () => {
  const lookup: RefLookup = (source, expression) => {
    const nodeId = source.kind === 'step' ? source.nodeId : null;
    return nodeId === 'n1' && expression === '["email_body"]'
      ? { known: true, type: 'string', path: 'email_body' }
      : nodeId === 'n1'
        ? { known: false, path: expression }
        : undefined;
  };

  it('shows the field type on the pill', () => {
    const { container } = render(
      <PillInput
        value={REF}
        onChange={() => {}}
        ariaLabel="Prompt"
        nodeNames={{ n1: 'Manual Trigger' }}
        lookup={lookup}
      />,
    );
    expect(container.querySelector('[data-kind="ref"]')?.getAttribute('title')).toContain(
      'email_body · string',
    );
  });

  it('warns on a field the step does not produce, and says so', () => {
    const { container } = render(
      <PillInput
        value={'{{ $node("n1").json["gone"] }}'}
        onChange={() => {}}
        ariaLabel="Prompt"
        nodeNames={{ n1: 'Manual Trigger' }}
        lookup={lookup}
      />,
    );
    const pill = container.querySelector('[data-kind="ref"]') as HTMLElement;
    expect(pill.className).toContain('warn');
    expect(pill.title).toContain("Manual Trigger doesn't produce gone");
  });

  it('stays plain while nothing is known about the step', () => {
    // A pill must not turn red because the contract has not loaded yet.
    const { container } = render(
      <PillInput
        value={'{{ $node("other").json["x"] }}'}
        onChange={() => {}}
        ariaLabel="Prompt"
        nodeNames={{ other: 'Other' }}
        lookup={lookup}
      />,
    );
    const pill = container.querySelector('[data-kind="ref"]') as HTMLElement;
    expect(pill.className).not.toContain('warn');
    expect(chipLabel(pill)).toBe('x');
  });

  it('gains the type when the contract arrives, without an onChange', () => {
    const onChange = vi.fn();
    const props = {
      value: REF,
      onChange,
      ariaLabel: 'Prompt',
      nodeNames: { n1: 'Manual Trigger' },
    };
    const { container, rerender } = render(<PillInput {...props} />);
    expect(chipLabel(container.querySelector('[data-kind="ref"]'))).toBe('email_body');
    rerender(<PillInput {...props} lookup={lookup} />);
    // The type moved into the title with the step name — the chip's label is
    // the field, and its hue is the step.
    expect(chipLabel(container.querySelector('[data-kind="ref"]'))).toBe('email_body');
    expect(container.querySelector('[data-kind="ref"]')?.getAttribute('title')).toContain(
      'email_body · string · Manual Trigger',
    );
    expect(onChange).not.toHaveBeenCalled();
  });

  it('renders a nested path as one pill', () => {
    const { container } = render(
      <PillInput
        value={'{{ $node("n1").json["customer"]["name"] }}'}
        onChange={() => {}}
        ariaLabel="Prompt"
        nodeNames={{ n1: 'Webhook' }}
      />,
    );
    expect(container.querySelectorAll('[data-kind="ref"]')).toHaveLength(1);
    expect(chipLabel(container.querySelector('[data-kind="ref"]'))).toBe('customer.name');
  });
});

/* The two reference forms that are not a step's field. */
describe('$vars and $json pills', () => {
  const varsLookup: RefLookup = (source, expression) =>
    source.kind === 'vars'
      ? expression === 'retries'
        ? { known: true, type: 'number', path: 'retries' }
        : { known: false, path: expression }
      : undefined;

  it('labels a $vars pill with the variable and its type', () => {
    const { container } = render(
      <PillInput
        value="{{ $vars['retries'] }}"
        onChange={() => {}}
        ariaLabel="Prompt"
        nodeNames={{}}
        lookup={varsLookup}
      />,
    );
    expect(container.querySelector('[data-kind="vars"]')?.textContent).toBe('retries · number');
  });

  /* A flow cannot *write* an undeclared name — refuses that at save — so
     a name the flow does not declare is a typo and nothing else could have put
     it there. Warned, never blocked. */
  it('warns on a name the flow does not declare, and says so', () => {
    const { container } = render(
      <PillInput
        value="{{ $vars['typo'] }}"
        onChange={() => {}}
        ariaLabel="Prompt"
        nodeNames={{}}
        lookup={varsLookup}
      />,
    );
    const pill = container.querySelector('[data-kind="vars"]') as HTMLElement;
    expect(pill.className).toContain('warn');
    expect(pill.title).toContain('declares no variable called "typo"');
  });

  it('stays plain while nothing is known about the flow’s variables', () => {
    // A pill must not turn red because the draft has not been threaded in.
    const { container } = render(
      <PillInput value="{{ $vars['retries'] }}" onChange={() => {}} ariaLabel="Prompt" nodeNames={{}} />,
    );
    const pill = container.querySelector('[data-kind="vars"]') as HTMLElement;
    expect(pill.className).not.toContain('warn');
    expect(pill.textContent).toBe('retries');
  });

  it('labels a $json pill as the step’s Input', () => {
    const { container } = render(
      <PillInput
        value={'{{ $json["body"]["status"] }}'}
        onChange={() => {}}
        ariaLabel="Prompt"
        nodeNames={{}}
      />,
    );
    expect(container.querySelector('[data-kind="json"]')?.textContent).toBe('Input · body.status');
  });

  it('double-click unwraps a pill to its stored expression; blur re-pills it', () => {
    const { container } = render(
      <PillInput value={REF} onChange={() => {}} ariaLabel="Prompt" nodeNames={{ n1: 'Manual Trigger' }} />,
    );
    const box = textbox(container);
    const pill = box.querySelector('[data-kind="ref"]') as HTMLElement;
    expect(pill).not.toBeNull();
    pill.dispatchEvent(new MouseEvent('dblclick', { bubbles: true }));
    expect(box.querySelector('[data-kind="ref"]')).toBeNull();
    expect(box.textContent).toBe(REF);
    box.dispatchEvent(new FocusEvent('blur', { bubbles: true }));
    expect(chipLabel(box.querySelector('[data-kind="ref"]'))).toBe('email_body');
  });

  it('inserts each source in its own written form', () => {
    for (const [source, expression, expected] of [
      [{ kind: 'vars' } as const, 'retries', "{{ $vars['retries'] }}"],
      [{ kind: 'trigger-payload' } as const, '["email"]', '{{ $json["email"] }}'],
      [stepSource('n1'), '["email"]', '{{ $node("n1").json["email"] }}'],
    ] as const) {
      const onChange = vi.fn();
      const ref = createRef<PillInputHandle>();
      render(
        <PillInput ref={ref} value="" onChange={onChange} ariaLabel="Prompt" nodeNames={{}} />,
      );
      ref.current!.insertRef(source, expression);
      expect(onChange).toHaveBeenCalledWith(expected);
    }
  });
});

describe('PillInput @ mention', () => {
  function caretAtEnd(box: HTMLElement) {
    box.focus();
    const node = box.firstChild ?? box;
    const offset =
      node.nodeType === Node.TEXT_NODE ? (node.textContent ?? '').length : box.childNodes.length;
    const range = document.createRange();
    if (node.nodeType === Node.TEXT_NODE) range.setStart(node, offset);
    else range.setStart(box, offset);
    range.collapse(true);
    document.getSelection()?.removeAllRanges();
    document.getSelection()?.addRange(range);
  }

  it('reports a mention when @ is the caret, and insertRaw consumes it', () => {
    const onChange = vi.fn();
    const onMentionChange = vi.fn();
    const ref = createRef<PillInputHandle>();
    const { container } = render(
      <PillInput
        ref={ref}
        value="@"
        onChange={onChange}
        onMentionChange={onMentionChange}
        ariaLabel="Prompt"
        nodeNames={{ n1: 'Trigger' }}
      />,
    );
    const box = textbox(container);
    caretAtEnd(box);
    box.dispatchEvent(new KeyboardEvent('keyup', { bubbles: true }));
    expect(onMentionChange).toHaveBeenCalledWith(true);
    ref.current!.insertRaw('{{ $node("n1").json["email"] }}');
    expect(onChange).toHaveBeenCalledWith('{{ $node("n1").json["email"] }}');
  });

  it('does not report a mention inside an email', () => {
    const onMentionChange = vi.fn();
    const { container } = render(
      <PillInput
        value="ada@"
        onChange={() => {}}
        onMentionChange={onMentionChange}
        ariaLabel="Prompt"
        nodeNames={{}}
      />,
    );
    const box = textbox(container);
    caretAtEnd(box);
    box.dispatchEvent(new KeyboardEvent('keyup', { bubbles: true }));
    expect(onMentionChange).not.toHaveBeenCalledWith(true);
  });
});
