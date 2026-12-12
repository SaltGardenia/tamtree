import { describe, expect, it } from 'vitest';
import { renderMarkdown } from './markdown';

describe('renderMarkdown — sanitizer (SEC-E4)', () => {
  it('escapes raw HTML so markup never reaches the DOM', () => {
    const html = renderMarkdown('<img src=x onerror=alert(1)> and <script>evil()</script>');
    expect(html).not.toContain('<img');
    expect(html).not.toContain('<script');
    expect(html).toContain('&lt;img');
    expect(html).toContain('&lt;script&gt;');
  });

  it('drops non-http(s)/mailto link protocols, keeping the literal text', () => {
    const html = renderMarkdown('[click](javascript:alert(1))');
    expect(html).not.toContain('href="javascript:');
    expect(html).toContain('[click](javascript:alert(1))');
  });

  it('renders safe links with a hardened rel + target', () => {
    const html = renderMarkdown('see [docs](https://example.com/x)');
    expect(html).toContain('<a href="https://example.com/x"');
    expect(html).toContain('rel="noopener noreferrer nofollow"');
    expect(html).toContain('target="_blank"');
  });

  it('renders bold, italic, and inline code', () => {
    expect(renderMarkdown('a **b** c')).toContain('<strong>b</strong>');
    expect(renderMarkdown('a *b* c')).toContain('<em>b</em>');
    expect(renderMarkdown('use `x = 1`')).toContain('<code>x = 1</code>');
  });

  it('does not format markdown inside inline code', () => {
    const html = renderMarkdown('`**not bold**`');
    expect(html).toContain('<code>**not bold**</code>');
    expect(html).not.toContain('<strong>');
  });

  it('renders fenced code blocks verbatim (escaped, unformatted)', () => {
    const html = renderMarkdown('```\n<b>*x*</b>\n```');
    expect(html).toContain('<pre><code>&lt;b&gt;*x*&lt;/b&gt;</code></pre>');
    expect(html).not.toContain('<em>');
  });

  it('renders unordered and ordered lists', () => {
    expect(renderMarkdown('- one\n- two')).toBe('<ul><li>one</li><li>two</li></ul>');
    expect(renderMarkdown('1. one\n2. two')).toBe('<ol><li>one</li><li>two</li></ol>');
  });

  it('keeps bare numbers in text intact (no code-span collision)', () => {
    expect(renderMarkdown('ready in 5 minutes')).toBe('<p>ready in 5 minutes</p>');
  });

  it('joins wrapped paragraph lines with <br>', () => {
    expect(renderMarkdown('line one\nline two')).toBe('<p>line one<br>line two</p>');
  });
});

describe('renderMarkdown — citation markers (knowledge-plugins E2)', () => {
  const cited = new Map([[1, 'Handbook, p. 4'], [2, '<b>"Policy"</b>']]);

  it('turns a cited [n] into a marker naming its source, which a click opens (5.7)', () => {
    const html = renderMarkdown('Refunds take 5 days [1].', cited);
    expect(html).toContain(
      '<button type="button" class="tt-cite" data-cite="1" title="Handbook, p. 4" aria-label="Source 1: Handbook, p. 4">[1]</button>',
    );
  });

  it('leaves a number the run never cited as literal text', () => {
    expect(renderMarkdown('See [9].', cited)).toContain('See [9].');
    expect(renderMarkdown('See [1].')).toContain('See [1].');
  });

  it('escapes the label, which comes from a document', () => {
    const html = renderMarkdown('Per policy [2].', cited);
    expect(html).not.toContain('<b>');
    expect(html).toContain('title="&lt;b&gt;&quot;Policy&quot;&lt;/b&gt;"');
  });

  it('keeps a markdown link a link', () => {
    const html = renderMarkdown('[1](https://example.com)', cited);
    expect(html).toContain('<a href="https://example.com"');
    expect(html).not.toContain('tt-cite');
  });
});
