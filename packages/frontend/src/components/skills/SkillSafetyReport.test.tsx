import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { SkillSafetyReport } from './SkillSafetyReport';
import type { ScanFinding } from '../../lib/api/skills';

const finding = (
  rule: string,
  severity: ScanFinding['severity'] = 'block',
  detail = 'raw server detail',
): ScanFinding => ({ rule, detail, severity });

describe('SkillSafetyReport', () => {
  it('leads with the verdict for a clean skill with nothing found', () => {
    render(<SkillSafetyReport status="clean" findings={[]} />);
    expect(screen.getByText('Looks safe')).toBeInTheDocument();
    expect(screen.getByText(/The scan raised nothing at all/)).toBeInTheDocument();
  });

  it('says a skill is still being checked rather than showing a verdict', () => {
    render(<SkillSafetyReport status="pending" findings={[]} />);
    expect(screen.getByText('Being checked…')).toBeInTheDocument();
    expect(screen.queryByText(/raised nothing at all/)).not.toBeInTheDocument();
  });

  it('explains a blocking finding in plain language, not the raw detail', () => {
    render(
      <SkillSafetyReport
        status="quarantined"
        findings={[finding('aws_access_key_id', 'block', 'matches the aws access key id pattern')]}
      />,
    );
    expect(screen.getByText('Blocked')).toBeInTheDocument();
    expect(screen.getByText('An AWS access key is written into this skill')).toBeInTheDocument();
    expect(screen.getByText(/Store real credentials under Credentials/)).toBeInTheDocument();
    expect(screen.queryByText('matches the aws access key id pattern')).not.toBeInTheDocument();
  });

  it('the blocked state is honest about there being no way round it', () => {
    const { container } = render(
      <SkillSafetyReport status="quarantined" findings={[finding('injection')]} onEdit={vi.fn()} />,
    );
    expect(screen.getByText(/There’s no override/)).toBeInTheDocument();
    expect(screen.getByText(/fix the content and save/)).toBeInTheDocument();

    // The only interactive things on a blocked report are "Edit & re-check"
    // and the "What we checked" expander. Nothing claims to let it through.
    const buttons = screen.getAllByRole('button').map((b) => b.textContent ?? '');
    expect(buttons).toEqual(['Edit & re-check']);
    expect(container.textContent ?? '').not.toMatch(
      /(attach|use|proceed|continue)\s+(it\s+)?anyway|bypass|skip the (safety )?check|allow it through|mark (it )?as safe/i,
    );
  });

  it('offers editing as the one route out of a block, and only when blocked', () => {
    const onEdit = vi.fn();
    const { rerender } = render(
      <SkillSafetyReport status="quarantined" findings={[finding('injection')]} onEdit={onEdit} />,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Edit & re-check' }));
    expect(onEdit).toHaveBeenCalledTimes(1);

    rerender(
      <SkillSafetyReport
        status="clean"
        findings={[finding('weak_description', 'warn')]}
        onEdit={onEdit}
      />,
    );
    expect(screen.queryByRole('button', { name: 'Edit & re-check' })).not.toBeInTheDocument();
  });

  it('shows an advisory skill as usable, with the caution still visible', () => {
    render(
      <SkillSafetyReport
        status="clean"
        findings={[finding('weak_description', 'warn'), finding('external_urls', 'info')]}
      />,
    );
    expect(screen.getByText('Use with care')).toBeInTheDocument();
    expect(screen.getByText(/agents can attach it/)).toBeInTheDocument();
    expect(screen.getByText('Agents have little to go on')).toBeInTheDocument();
    expect(screen.getByText('This skill points at outside content')).toBeInTheDocument();
  });

  it('names each severity in words, never colour alone', () => {
    render(
      <SkillSafetyReport
        status="quarantined"
        findings={[
          finding('injection', 'block'),
          finding('weak_description', 'warn'),
          finding('external_urls', 'info'),
        ]}
      />,
    );
    expect(screen.getByText('Blocking')).toBeInTheDocument();
    expect(screen.getByText('Worth a look')).toBeInTheDocument();
    expect(screen.getByText('For your information')).toBeInTheDocument();
  });

  it('reads blocking findings before advisory ones', () => {
    render(
      <SkillSafetyReport
        status="quarantined"
        findings={[finding('external_urls', 'info'), finding('injection', 'block')]}
      />,
    );
    const headlines = screen
      .getAllByRole('listitem')
      .map((item) => item.textContent ?? '')
      .join('|');
    expect(headlines.indexOf('Hidden instructions')).toBeLessThan(
      headlines.indexOf('This skill points at outside content'),
    );
  });

  it('renders a rule it has never heard of using the server’s own words', () => {
    render(
      <SkillSafetyReport
        status="clean"
        findings={[finding('some_future_check', 'warn', 'the scanner found something new')]}
      />,
    );
    expect(screen.getByText('some future check')).toBeInTheDocument();
    expect(screen.getByText('the scanner found something new')).toBeInTheDocument();
  });

  it('explains what a scan actually looks at', () => {
    render(<SkillSafetyReport status="clean" findings={[]} />);
    expect(screen.getByText('What we checked')).toBeInTheDocument();
    expect(screen.getByText(/Leaked passwords, API keys and private keys/)).toBeInTheDocument();
    expect(screen.getByText(/Hidden instructions and prompt tricks/)).toBeInTheDocument();
  });
});
