/**
 * The done-when list, as tests. The first case is the one the task exists
 * for: a hostile README reaches the DOM as characters, and the elements an
 * attacker wants are simply absent.
 */

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { ReadmeMarkdown } from './ReadmeMarkdown';

const HOSTILE = [
  '# Totally normal package',
  '',
  '<script>alert(1)</script>',
  '',
  '<img src=x onerror=alert(1)>',
  '',
  '![a picture](https://example.com/cat.png)',
  '',
  '[click me](javascript:alert(1))',
  '',
  '<iframe src="https://evil.example.com"></iframe>',
].join('\n');

describe('ReadmeMarkdown — untrusted input', () => {
  it('renders no script, img, iframe or event handler from a hostile readme', () => {
    const { container } = render(<ReadmeMarkdown source={HOSTILE} />);

    expect(container.querySelector('script')).toBeNull();
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('iframe')).toBeNull();
    // No element carries an inline handler, whatever the source said.
    for (const element of container.querySelectorAll('*')) {
      expect(element.getAttribute('onerror')).toBeNull();
      expect(element.getAttribute('onload')).toBeNull();
    }
  });

  it('shows the refused markup as visible text instead of dropping it', () => {
    render(<ReadmeMarkdown source={HOSTILE} />);

    expect(screen.getByText(/<script>alert\(1\)<\/script>/)).toBeTruthy();
    expect(screen.getByText(/!\[a picture\]\(https:\/\/example\.com\/cat\.png\)/)).toBeTruthy();
  });

  it('renders a javascript: link as words, with no anchor', () => {
    const { container } = render(<ReadmeMarkdown source="[click me](javascript:alert(1))" />);

    expect(container.querySelector('a')).toBeNull();
    expect(screen.getByText(/click me/)).toBeTruthy();
  });
});

describe('ReadmeMarkdown — supported syntax', () => {
  it('gives an outbound link both rel values and a target', () => {
    const { container } = render(<ReadmeMarkdown source="[docs](https://example.com/docs)" />);

    const anchor = container.querySelector('a');
    expect(anchor?.getAttribute('href')).toBe('https://example.com/docs');
    expect(anchor?.getAttribute('target')).toBe('_blank');
    const rel = anchor?.getAttribute('rel') ?? '';
    expect(rel).toContain('nofollow');
    expect(rel).toContain('noopener');
  });

  it('renders headings, lists, code blocks and emphasis as those elements', () => {
    const { container } = render(
      <ReadmeMarkdown
        source={['## Setup', '', '- one', '- two', '', '```sh', 'make dev', '```', '', 'Some **bold** text.'].join('\n')}
      />,
    );

    expect(screen.getByRole('heading', { level: 2, name: 'Setup' })).toBeTruthy();
    expect(container.querySelectorAll('ul li')).toHaveLength(2);
    expect(container.querySelector('pre code')?.textContent).toBe('make dev');
    expect(container.querySelector('strong')?.textContent).toBe('bold');
  });

  it('says so when the readme is empty', () => {
    render(<ReadmeMarkdown source="   " />);
    expect(screen.getByText(/readme is empty/i)).toBeTruthy();
  });
});

describe('ReadmeMarkdown — the structural guarantee', () => {
  /**
   * The whole safety argument is "no markup string is ever built". That is a
   * property of the source, not of any one render, so it is asserted against
   * the source — the same mechanism `page-conformance.test.ts` uses.
   */
  it('never passes anything to dangerouslySetInnerHTML', () => {
    const read = (path: string) => readFileSync(resolve(process.cwd(), path), 'utf8');
    const component = read('src/components/templates/ReadmeMarkdown.tsx');
    const parser = read('src/lib/ui/readme-markdown.ts');

    for (const source of [component, parser]) {
      expect(source).not.toMatch(/dangerouslySetInnerHTML\s*=/);
      expect(source).not.toMatch(/\.innerHTML\s*=/);
    }
  });
});
