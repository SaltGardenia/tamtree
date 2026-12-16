import { describe, expect, it } from 'vitest';

import { embedSnippet } from './widgets';

const ID = '0198-widget';
const HOST = 'https://app.example.com';

describe('embedSnippet', () => {
  it('builds a script-tag embed pointing at the served bundle', () => {
    const snippet = embedSnippet('script', ID, HOST);
    expect(snippet).toContain('src="https://app.example.com/widget.js"');
    expect(snippet).toContain('data-widget-id="0198-widget"');
    expect(snippet).toContain('data-api-base="https://app.example.com"');
    expect(snippet).toContain('defer');
  });

  it('builds a React loader component', () => {
    const snippet = embedSnippet('react', ID, HOST);
    expect(snippet).toContain("import { useEffect }");
    expect(snippet).toContain("s.src = 'https://app.example.com/widget.js'");
    expect(snippet).toContain("s.dataset.widgetId = '0198-widget'");
  });

  it('builds an iframe embed of the first-party hosted page', () => {
    const snippet = embedSnippet('iframe', ID, HOST);
    expect(snippet).toContain('src="https://app.example.com/widget/0198-widget/embed"');
    expect(snippet).toContain('<iframe');
  });

  it('strips a trailing slash from the host origin', () => {
    expect(embedSnippet('script', ID, 'https://app.example.com/')).toContain(
      'src="https://app.example.com/widget.js"',
    );
  });
});
