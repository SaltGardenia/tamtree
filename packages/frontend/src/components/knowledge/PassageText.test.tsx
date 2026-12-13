import { render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { fieldLabel } from '../../lib/knowledge';
import { PassageText, passageLines } from './PassageText';

describe('PassageText', () => {
  it('draws a markdown heading line as a heading, without its markers', () => {
    const { container } = render(
      <p>
        <PassageText text={'## Carry-over\n\nUp to five days carry over.'} />
      </p>,
    );
    expect(container.textContent).toBe('Carry-over\n\nUp to five days carry over.');
    expect(container.querySelector('span.font-semibold')?.textContent).toBe('Carry-over');
  });

  it('leaves a # that is not a heading alone', () => {
    expect(passageLines('Issue #42 and #hashtag')).toEqual([
      { text: 'Issue #42 and #hashtag', heading: false },
    ]);
    expect(passageLines('#nospace')[0].heading).toBe(false);
  });

  it('still highlights the query, in headings too', () => {
    const { container } = render(<PassageText text={'# Leave policy\nAnnual leave.'} query="leave" />);
    expect([...container.querySelectorAll('mark')].map((mark) => mark.textContent)).toEqual([
      'Leave',
      'leave',
    ]);
  });
});

describe('fieldLabel', () => {
  it('names the stored fields people see in the document drawer', () => {
    expect(fieldLabel('mime_type')).toBe('File type');
    expect(fieldLabel('headings_path')).toBe('Section');
    expect(fieldLabel('crawl_depth')).toBe('Crawl depth');
  });
});
