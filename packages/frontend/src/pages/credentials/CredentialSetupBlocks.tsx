/**
 * Credential setup — renders a step's blocks.
 *
 * The vocabulary is closed and comes from the server: a paragraph, a value to
 * copy, a command with declared placeholders, an `https:` link, a download, a
 * notice, a "where to find it" how-to. Nothing here knows which credential type
 * it is showing — that is the point. An AWS role's External ID and a
 * contributed type's console link arrive as the same `value` and `link` blocks.
 */

import { Check, Copy, Download, ExternalLink, HelpCircle } from 'lucide-react';
import { Fragment, useState, type ReactNode } from 'react';

import { Button, Disclosure, Notice } from '../../components/ui';
import type { SetupBlock } from '../../lib/api/credentials';

export function SetupBlocks({ blocks }: { blocks: SetupBlock[] }) {
  if (blocks.length === 0) return null;
  return (
    <div className="flex flex-col gap-4">
      {blocks.map((block, index) => (
        <SetupBlockView key={`${block.kind}-${index}`} block={block} />
      ))}
    </div>
  );
}

function SetupBlockView({ block }: { block: SetupBlock }) {
  switch (block.kind) {
    case 'text':
      return <p className="text-sm text-ink-2">{withCode(block.body)}</p>;
    case 'value':
      return <CopyRow label={block.label} value={block.value} copyable={block.copyable} />;
    case 'command':
      return (
        <div className="flex flex-col gap-1.5">
          <CopyRow label={block.label} value={block.value} placeholders={block.placeholders} multiline />
          <PlaceholderNote placeholders={block.placeholders} note={block.note} />
        </div>
      );
    case 'link':
      return (
        <div>
          <Button
            variant={block.primary ? 'primary' : 'secondary'}
            onClick={() => window.open(block.url, '_blank', 'noopener,noreferrer')}
          >
            <ExternalLink aria-hidden />
            {block.label}
          </Button>
        </div>
      );
    case 'download':
      return (
        <div>
          <Button
            variant="secondary"
            size="sm"
            onClick={() => download(block.filename, block.body, block.media_type)}
          >
            <Download aria-hidden />
            {block.label}
          </Button>
        </div>
      );
    case 'notice':
      return (
        <Notice tone={block.tone} title={block.title}>
          {block.body || undefined}
        </Notice>
      );
    case 'howto':
      return (
        <Disclosure icon={HelpCircle} title={block.title} defaultOpen>
          <div className="flex flex-col gap-4 border-t border-line px-4 py-4">
            {block.items.map((item) => (
              <div key={item.title} className="flex flex-col gap-1.5">
                <span className="text-sm font-semibold text-ink">{item.title}</span>
                <p className="text-sm text-ink-2">{withCode(item.body)}</p>
                {item.command && (
                  <>
                    <CopyRow
                      label={`Command: ${item.title}`}
                      hideLabel
                      value={item.command}
                      placeholders={item.placeholders}
                      multiline
                    />
                    <PlaceholderNote placeholders={item.placeholders} />
                  </>
                )}
              </div>
            ))}
          </div>
        </Disclosure>
      );
  }
}

/** "Replace `<region>` and `<profile>` before running." — so a command is never
 *  copied with a placeholder still in it unnoticed. */
function PlaceholderNote({
  placeholders,
  note,
}: {
  placeholders: string[];
  note?: string | null;
}) {
  if (placeholders.length === 0 && !note) return null;
  return (
    <p className="text-xs text-ink-3">
      {placeholders.length > 0 && (
        <>
          Replace{' '}
          {placeholders.map((name, index) => (
            <Fragment key={name}>
              {index > 0 && (index === placeholders.length - 1 ? ' and ' : ', ')}
              <code className="font-mono text-warn-ink">{name}</code>
            </Fragment>
          ))}{' '}
          before running it.{note ? ' ' : ''}
        </>
      )}
      {note}
    </p>
  );
}

/** A `` `span` `` in server text renders as inline code; nothing else is markup. */
function withCode(text: string): ReactNode {
  return text.split('`').map((part, index) =>
    index % 2 === 1 ? (
      <code key={index} className="rounded-sm bg-surface-2 px-1 font-mono text-xs text-ink">
        {part}
      </code>
    ) : (
      part
    ),
  );
}

function highlight(value: string, placeholders: string[]): ReactNode {
  if (placeholders.length === 0) return value;
  const pattern = new RegExp(`(${placeholders.map(escapeRegExp).join('|')})`, 'g');
  return value.split(pattern).map((part, index) =>
    placeholders.includes(part) ? (
      <mark key={index} className="rounded-sm bg-warn-soft px-0.5 text-warn-ink">
        {part}
      </mark>
    ) : (
      part
    ),
  );
}

const escapeRegExp = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

export function CopyRow({
  label,
  value,
  multiline = false,
  copyable = true,
  hideLabel = false,
  placeholders = [],
}: {
  label: string;
  value: string;
  multiline?: boolean;
  copyable?: boolean;
  hideLabel?: boolean;
  placeholders?: string[];
}) {
  const [copied, setCopied] = useState(false);
  const copy = () => {
    void navigator.clipboard?.writeText(value).then(
      () => {
        setCopied(true);
        setTimeout(() => setCopied(false), 1500);
      },
      () => setCopied(false),
    );
  };
  return (
    <div className="flex flex-col gap-1">
      {!hideLabel && <span className="text-xs font-semibold text-ink-2">{label}</span>}
      <div className="flex items-start gap-2">
        <code
          className={
            multiline
              ? 'min-w-0 flex-1 whitespace-pre-wrap break-all rounded-btn border border-line bg-surface-2 px-2.5 py-1.5 font-mono text-xs text-ink'
              : 'min-w-0 flex-1 truncate rounded-btn border border-line bg-surface-2 px-2.5 py-1.5 font-mono text-xs text-ink'
          }
        >
          {highlight(value, placeholders)}
        </code>
        {copyable && (
          <Button variant="ghost" size="sm" onClick={copy} aria-label={`Copy ${label}`}>
            {copied ? <Check aria-hidden /> : <Copy aria-hidden />}
          </Button>
        )}
      </div>
    </div>
  );
}

function download(name: string, body: string, mediaType: string) {
  const url = URL.createObjectURL(new Blob([body], { type: mediaType }));
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  link.click();
  URL.revokeObjectURL(url);
}
