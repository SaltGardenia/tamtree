import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { SetupBlock } from '../../lib/api/credentials';
import { SetupBlocks } from './CredentialSetupBlocks';

afterEach(() => {
  vi.restoreAllMocks();
});

/* The vocabulary is closed, and these renderers are all a step's guidance can
   ever be — whichever credential type, built in or contributed, sent it. */
describe('SetupBlocks', () => {
  it('renders inline code in text, and nothing else as markup', () => {
    render(<SetupBlocks blocks={[{ kind: 'text', body: 'Open `tamtree-role` <b>now</b>' }]} />);
    expect(screen.getByText('tamtree-role').tagName).toBe('CODE');
    expect(screen.getByText(/<b>now<\/b>/)).toBeInTheDocument();
  });

  it('marks a command’s placeholders and says to replace them', () => {
    const blocks: SetupBlock[] = [
      {
        kind: 'command',
        label: 'CLI command',
        value: 'aws sts get-caller-identity --region <region> --profile <profile>',
        placeholders: ['<region>', '<profile>'],
        note: 'Drop --profile to use your default credentials.',
      },
    ];
    render(<SetupBlocks blocks={blocks} />);
    expect(screen.getByText('<region>', { selector: 'mark' })).toBeInTheDocument();
    expect(screen.getByText('<profile>', { selector: 'mark' })).toBeInTheDocument();
    expect(screen.getByText(/before running it/)).toHaveTextContent(
      'Replace <region> and <profile> before running it. Drop --profile to use your default credentials.',
    );
    expect(screen.getByRole('button', { name: 'Copy CLI command' })).toBeInTheDocument();
  });

  it('opens a link in a new tab, without an opener', () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    render(
      <SetupBlocks
        blocks={[{ kind: 'link', label: 'Launch in AWS', url: 'https://console.aws.amazon.com/', primary: true }]}
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Launch in AWS' }));
    expect(open).toHaveBeenCalledWith('https://console.aws.amazon.com/', '_blank', 'noopener,noreferrer');
  });

  it('lists each way to find a value, open by default', () => {
    render(
      <SetupBlocks
        blocks={[
          {
            kind: 'howto',
            title: 'Where to find the Role ARN',
            items: [
              { title: 'Launched with the button', body: 'Open the stack’s Outputs tab.', placeholders: [] },
              {
                title: 'Deployed with the CLI',
                body: 'This prints it:',
                command: 'aws cloudformation describe-stacks --profile <profile>',
                placeholders: ['<profile>'],
              },
            ],
          },
        ]}
      />,
    );
    expect(screen.getByText('Where to find the Role ARN').closest('details')).toHaveAttribute('open');
    expect(screen.getByText('Launched with the button')).toBeInTheDocument();
    expect(screen.getByText('<profile>', { selector: 'mark' })).toBeInTheDocument();
  });

  it('shows a notice with its tone', () => {
    render(
      <SetupBlocks
        blocks={[{ kind: 'notice', tone: 'warn', title: 'No AWS identity', body: 'Ask your operator.' }]}
      />,
    );
    expect(screen.getByRole('alert')).toHaveTextContent('No AWS identity');
  });
});
